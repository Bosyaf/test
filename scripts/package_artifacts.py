#!/usr/bin/env python3
"""Verify the stock kernel identity and package KernelSU-Next + SUSFS artifacts."""

import argparse
import glob
import os
import re
import shutil
import subprocess
import zipfile


EXPECTED_RELEASE = "6.1.157-android14-11-g2b8d37d00a12-mi"
EXPECTED_CLANG = "clang version 17.0.2"
EXPECTED_TOOLCHAIN_BASE = "based on r487747c"


ANYKERNEL_SH = """### AnyKernel3 Ramdisk Mod Script
## osm0sis @ xda-developers

### AnyKernel setup
properties() { '
kernel.string=__KERNEL_STRING__
do.devicecheck=0
do.modules=0
do.systemless=1
do.cleanup=1
do.cleanuponabort=0
device.name1=aurora
device.name2=
device.name3=
device.name4=
device.name5=
supported.versions=14 - 17
supported.patchlevels=
supported.vendorpatchlevels=
'; } # end properties

### AnyKernel install
BLOCK=boot;
IS_SLOT_DEVICE=1;
RAMDISK_COMPRESSION=auto;
PATCH_VBMETA_FLAG=auto;

. tools/ak3-core.sh;

split_boot;
flash_boot;
## end boot install
"""


def run(cmd, cwd=None, env=None):
    print(f"+ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=cwd, env=env, check=True)


def verify_image(image_path: str, symvers_path: str, expected_release: str) -> None:
    if not os.path.isfile(image_path):
        raise FileNotFoundError(f"Missing Image at {image_path}")
    with open(image_path, "rb") as f:
        data = f.read()
    size_mb = len(data) / (1024 * 1024)
    print(f"Image size: {len(data)} bytes ({size_mb:.2f} MiB)")

    m = re.search(rb"Linux version ([^\x00\n]+)", data)
    if not m:
        raise RuntimeError("Missing Linux version banner in Image")
    banner = m.group(1).decode("utf-8", "replace")
    print("Kernel banner:", banner)
    if not banner.startswith(expected_release + " "):
        raise RuntimeError(f"UTS_RELEASE mismatch: expected {expected_release}, got {banner}")
    if EXPECTED_CLANG.encode() not in data or EXPECTED_TOOLCHAIN_BASE.encode() not in data:
        raise RuntimeError("Image banner does not contain the expected stock Clang 17.0.2 / r487747c toolchain identity")
    if b"KernelSU" not in data:
        raise RuntimeError("KernelSU marker not found in Image")
    if b"susfs" not in data.lower():
        raise RuntimeError("SUSFS marker not found in Image")
    print("Verified expected UTS_RELEASE, Clang 17.0.2 / r487747c, KernelSU and SUSFS markers.")

    if os.path.isfile(symvers_path):
        with open(symvers_path, "r", encoding="utf-8") as sf:
            for line in sf:
                if "\tmodule_layout\t" in line:
                    print("vmlinux.symvers module_layout:", line.strip())


def collect_dotconfig(ws: str, out_dir: str) -> None:
    candidates = glob.glob(
        os.path.join(ws, "bazel-bin", "common", "kernel_aarch64_config", "**", ".config"),
        recursive=True,
    )
    if not candidates:
        candidates = glob.glob(
            os.path.join(ws, "out", "**", ".config"),
            recursive=True,
        )
    if candidates:
        dst = os.path.join(out_dir, "kernel_aarch64.config")
        shutil.copy2(candidates[0], dst)
        print(f"Copied .config from {candidates[0]} -> {dst}")
        with open(dst, "r", encoding="utf-8") as f:
            txt = f.read()
        for key in (
            "CONFIG_ARM64_4K_PAGES",
            "CONFIG_LTO_NONE",
            "CONFIG_LTO_CLANG_THIN",
            "CONFIG_CFI_CLANG",
            "CONFIG_TRIM_UNUSED_KSYMS",
            "CONFIG_MODVERSIONS",
            # Original source's supported KSU/SUSFS integration symbols.
            # KSU_SUSFS options default to y in Bosyaf/Ksu-next Kconfig;
            # unsupported SukiSU-only symbols (KPM, FEATURE_ADBROOT,
            # PRIORITY_UID_FILTER) are intentionally not required here.
            "CONFIG_KSU",
            "CONFIG_KSU_SUSFS",
            "CONFIG_KSU_SUSFS_SUS_PATH",
            "CONFIG_KSU_SUSFS_SUS_MOUNT",
            "CONFIG_KSU_SUSFS_SUS_KSTAT",
            "CONFIG_KSU_SUSFS_SPOOF_UNAME",
            "CONFIG_KSU_SUSFS_ENABLE_LOG",
            "CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS",
            "CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG",
            "CONFIG_KSU_SUSFS_OPEN_REDIRECT",
            "CONFIG_KSU_SUSFS_SUS_MAP",
            "CONFIG_OVERLAY_FS",
            "CONFIG_TMPFS_POSIX_ACL",
        ):
            for line in txt.splitlines():
                if line.startswith(f"{key}=") or line == f"# {key} is not set":
                    print(" ", line)
    else:
        print("Warning: .config not found in bazel-bin/ or out/")


def build_susfs_module(ws: str, out_dir: str) -> None:
    susfs_dir = os.path.join(ws, "common", "susfs4ksu")
    tool_script = os.path.join(susfs_dir, "build_ksu_susfs_tool.sh")
    module_script = os.path.join(susfs_dir, "build_ksu_module.sh")
    module_dir = os.path.join(susfs_dir, "ksu_module_susfs")
    for path in (tool_script, module_script, module_dir):
        if not os.path.exists(path):
            raise FileNotFoundError(f"Required SUSFS build component missing: {path}")

    ndk_candidates = glob.glob(os.path.join(ws, "prebuilts", "ndk-*", "**", "ndk-build"), recursive=True)
    ndk_build = next((p for p in ndk_candidates if os.path.isfile(p) and os.access(p, os.X_OK)), None)
    if not ndk_build:
        ndk_build = shutil.which("ndk-build")
    env = os.environ.copy()
    if ndk_build:
        env["PATH"] = os.path.dirname(ndk_build) + os.pathsep + env.get("PATH", "")
        run(["bash", "build_ksu_susfs_tool.sh"], cwd=susfs_dir, env=env)
    else:
        print("Warning: ndk-build not found; retaining Bosyaf/Susfs prebuilt ksu_susfs_arm64.")
        prebuilt = os.path.join(module_dir, "tools", "ksu_susfs_arm64")
        if not os.path.isfile(prebuilt):
            raise FileNotFoundError("No ndk-build and no prebuilt ksu_susfs_arm64 binary")
    run(["bash", "build_ksu_module.sh"], cwd=susfs_dir, env=env)

    module_zip = os.path.join(susfs_dir, "ksu_module_susfs.zip")
    if not os.path.isfile(module_zip):
        raise FileNotFoundError(f"SUSFS module script did not create {module_zip}")
    shutil.copy2(module_zip, os.path.join(out_dir, "ksu_module_susfs.zip"))
    tool_bin = os.path.join(module_dir, "tools", "ksu_susfs_arm64")
    if os.path.isfile(tool_bin):
        shutil.copy2(tool_bin, os.path.join(out_dir, "ksu_susfs_arm64"))
    print("Built SUSFS userspace tool and module using Bosyaf/Susfs scripts.")


def package_anykernel3(ws: str, image_path: str, out_dir: str, kernel_string: str) -> None:
    ak3_src = os.path.join(ws, "upstream", "AnyKernel3")
    ak3_stage = os.path.join(out_dir, "ak3_stage")
    if os.path.exists(ak3_stage):
        shutil.rmtree(ak3_stage)
    shutil.copytree(ak3_src, ak3_stage, ignore=shutil.ignore_patterns(".git", ".github", "ramdisk", "patch", "modules"))

    with open(os.path.join(ak3_stage, "anykernel.sh"), "w", encoding="utf-8", newline="\n") as f:
        f.write(ANYKERNEL_SH.replace("__KERNEL_STRING__", kernel_string))

    shutil.copy2(image_path, os.path.join(ak3_stage, "Image"))
    ak3_zip = os.path.join(out_dir, "AnyKernel3-aurora-6.1.157-KernelSU-Next-SUSFS.zip")
    with zipfile.ZipFile(ak3_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(ak3_stage):
            for fn in sorted(files):
                full = os.path.join(root, fn)
                arc = os.path.relpath(full, ak3_stage)
                zf.write(full, arc)
    shutil.rmtree(ak3_stage)
    print(f"Created {ak3_zip}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--dist-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--kernel-string", default="aurora 6.1.157 KernelSU-Next + SUSFS")
    parser.add_argument("--expected-release", default=EXPECTED_RELEASE)
    args = parser.parse_args()

    ws = os.path.abspath(args.workspace)
    dist_dir = os.path.abspath(args.dist_dir)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    image_path = os.path.join(dist_dir, "Image")
    symvers_path = os.path.join(dist_dir, "vmlinux.symvers")
    verify_image(image_path, symvers_path, args.expected_release)

    for artifact in ("Image", "vmlinux.symvers", "System.map", "modules.builtin", "modules.builtin.modinfo", "boot-img.tar.gz"):
        src = os.path.join(dist_dir, artifact)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(out_dir, artifact))

    collect_dotconfig(ws, out_dir)
    package_anykernel3(ws, image_path, out_dir, args.kernel_string)
    build_susfs_module(ws, out_dir)


if __name__ == "__main__":
    main()


