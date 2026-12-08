#!/usr/bin/env python3
"""Prepare the ZIP's existing Android common source for KernelSU-Next + SUSFS."""

import argparse
import os
import re
import subprocess

# Values read from the friend's supplied stock boot.img kernel banner.
STOCK_LOCALVERSION = "-android14-11-g2b8d37d00a12-mi"
STOCK_UTS_VERSION = "#1 SMP PREEMPT Tue Sep  8 07:22:56 UTC 2026"
STOCK_COMPILE_BY = "build-user"
STOCK_COMPILE_HOST = "build-host"


def run(cmd, cwd=None, check=True, capture=False):
    print("+", " ".join(cmd))
    return subprocess.run(
        cmd, cwd=cwd, check=check, text=True, capture_output=capture
    )


def require_path(path, description):
    if not os.path.exists(path):
        raise FileNotFoundError(f"{description} not found: {path}")


def lock_stock_uts(common_dir):
    """Keep the stock release suffix/timestamp used by the supplied boot image."""
    setlocal = os.path.join(common_dir, "scripts", "setlocalversion")
    script = f'''#!/bin/sh
if [ "$1" = "--save-scmversion" ]; then
    printf '%s\\n' "{STOCK_LOCALVERSION}" > .scmversion
    exit 0
fi
printf '%s\\n' "{STOCK_LOCALVERSION}"
'''
    with open(setlocal, "w", encoding="utf-8", newline="\n") as f:
        f.write(script)
    os.chmod(setlocal, 0o755)
    with open(os.path.join(common_dir, ".scmversion"), "w", encoding="utf-8") as f:
        f.write(STOCK_LOCALVERSION + "\n")

    mkcompile = os.path.join(common_dir, "scripts", "mkcompile_h")
    with open(mkcompile, encoding="utf-8") as f:
        data = f.read()
    block = f'\nLINUX_COMPILE_BY="{STOCK_COMPILE_BY}"\nLINUX_COMPILE_HOST="{STOCK_COMPILE_HOST}"\n'
    if "LINUX_COMPILE_BY=\"" not in data or "cat <<EOF" not in data:
        data = data.replace("cat <<EOF", block + "cat <<EOF", 1)
    else:
        data = re.sub(r'^LINUX_COMPILE_BY=.*$', f'LINUX_COMPILE_BY="{STOCK_COMPILE_BY}"', data, flags=re.M)
        data = re.sub(r'^LINUX_COMPILE_HOST=.*$', f'LINUX_COMPILE_HOST="{STOCK_COMPILE_HOST}"', data, flags=re.M)
    with open(mkcompile, "w", encoding="utf-8", newline="\n") as f:
        f.write(data)

    init_mk = os.path.join(common_dir, "init", "Makefile")
    with open(init_mk, encoding="utf-8") as f:
        data = f.read()
    # Replace only the UTS_VERSION filechk recipe; retain the source tree's build system.
    pattern = r'filechk_uts_version\s*=.*?(?=\n\S|\Z)'
    replacement = (
        'filechk_uts_version = \\\n'
        '\tprintf \'%s\\n\' \'$(pound)define UTS_VERSION "'
        + STOCK_UTS_VERSION.replace("#", "$(pound)", 1)
        + '"\''
    )
    updated, count = re.subn(pattern, replacement, data, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("Could not locate init/Makefile filechk_uts_version")
    with open(init_mk, "w", encoding="utf-8", newline="\n") as f:
        f.write(updated)
    print(f"Pinned localversion {STOCK_LOCALVERSION} and UTS_VERSION {STOCK_UTS_VERSION}")


def configure_kernel(common_dir):
    # The ZIP builds //common:kernel_aarch64_dist from this GKI defconfig.
    defconfig = os.path.join(common_dir, "arch", "arm64", "configs", "gki_defconfig")
    require_path(defconfig, "GKI defconfig")
    with open(defconfig, encoding="utf-8") as f:
        cfg = f.read()

    # Keep the original source defconfig settings. Do not inject a separate
    # user-provided KSU/SUSFS config list. KernelSU-Next's own Kconfig supplies
    # the supported KSU/SUSFS defaults; explicit entries for those default-y
    # symbols are removed by savedefconfig and break Kleaf's strict comparison.
    # The Bazel diff identified these two source config entries as required.
    required = {
        "CONFIG_OVERLAY_FS": "CONFIG_OVERLAY_FS=y",
        "CONFIG_TMPFS_POSIX_ACL": "CONFIG_TMPFS_POSIX_ACL=y",
    }
    managed_prefixes = (
        "CONFIG_KSU",  # Do not inject custom KSU/SUSFS config lines.
        "CONFIG_OVERLAY_FS",
        "CONFIG_TMPFS_POSIX_ACL",
        "CONFIG_TMPFS_XATTR",
    )
    lines = [
        line for line in cfg.splitlines()
        if not any(
            line.startswith(key + "=") or line == f"# {key} is not set"
            for key in managed_prefixes
        )
    ]
    lines += ["", "# Kleaf canonical config additions", *required.values()]
    with open(defconfig, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    # Ensure the expected integration is present before Kleaf starts.
    ksu_link = os.path.join(common_dir, "drivers", "kernelsu")
    require_path(ksu_link, "KernelSU-Next drivers/kernelsu integration")
    ksu_kconfig = os.path.join(ksu_link, "Kconfig")
    require_path(ksu_kconfig, "KernelSU-Next Kconfig")
    with open(ksu_kconfig, encoding="utf-8") as f:
        ksu_cfg = f.read()
    if "config KSU_SUSFS" not in ksu_cfg:
        raise RuntimeError("KernelSU-Next Kconfig does not define CONFIG_KSU_SUSFS")
    drivers_kconfig = os.path.join(common_dir, "drivers", "Kconfig")
    with open(drivers_kconfig, encoding="utf-8") as f:
        drivers_cfg = f.read()
    if 'source "drivers/kernelsu/Kconfig"' not in drivers_cfg:
        raise RuntimeError("drivers/Kconfig does not source drivers/kernelsu/Kconfig")
    require_path(os.path.join(common_dir, "fs", "susfs.c"), "SUSFS fs/susfs.c")
    require_path(os.path.join(common_dir, "include", "linux", "susfs.h"), "SUSFS susfs.h")


def commit_changes(common_dir):
    # The checked-out source is kept intact; only the integration changes are committed locally.
    run(["git", "add", "-A", "--", ".", ":!KernelSU-Next", ":!susfs4ksu"], cwd=common_dir)
    result = run(["git", "diff", "--cached", "--quiet"], cwd=common_dir, check=False)
    if result.returncode == 0:
        print("No integration changes to commit.")
        return run(["git", "rev-parse", "--short=12", "HEAD"], cwd=common_dir, capture=True).stdout.strip()
    run(["git", "-c", "user.name=kernel-builder", "-c", "user.email=actions@users.noreply.github.com", "commit", "-m", "Add KernelSU-Next and SUSFS integration"], cwd=common_dir)
    return run(["git", "rev-parse", "--short=12", "HEAD"], cwd=common_dir, capture=True).stdout.strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    workspace = os.path.abspath(args.workspace)
    common = os.path.join(workspace, "common")
    require_path(os.path.join(common, "Makefile"), "common kernel source")
    require_path(os.path.join(common, "KernelSU-Next"), "cloned KernelSU-Next repository")
    require_path(os.path.join(common, "susfs4ksu"), "cloned SUSFS repository")

    lock_stock_uts(common)
    configure_kernel(common)
    sha = commit_changes(common)
    env_file = os.environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as f:
            f.write(f"KERNEL_COMMIT_SHA={sha}\n")
    print(f"Kernel source prepared. Local integration commit: {sha}")


if __name__ == "__main__":
    main()
    
