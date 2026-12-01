#!/usr/bin/env python3
"""Disposable VFIO QEMU/KVM VM runner for testing nvidia_rs.ko on a real physical GPU.

Passes one or more IOMMU-isolated GPUs into a lightweight QEMU/KVM VM running
the exact running host kernel plus 9p mounts of /usr and the repo, loads
kernel-open/nvidia_rs.ko (or the stock nvidia.ko) inside the VM, runs a CUDA
workload, and powers the VM off.

The runner is architecture-agnostic. Nothing about the original test host is
hardcoded: the guest kernel is the running one, its kernel-module paths are
resolved with modinfo, the GPUs' PCI BDFs come from the caller, and the PTX
target for the workload is detected from the GPU's compute capability. The
original host was a 5.15-era machine with a single Tesla V100 at 0000:b3:00.0;
the T620 is a Proxmox host on kernel 7.0 with ten Maxwell and Pascal cards.

If nvidia_rs.ko oopses, deadlocks, or panics inside the VM, only the disposable VM exits (~3s);
the host kernel stays 100% untainted and never needs a reboot.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "target/vm-vfio"
FS = OUT / "root"
VMLINUZ = ROOT / "target/vm/vmlinuz"
INITRAMFS = OUT / "initramfs.cpio.gz"
LOG_OUT = ROOT / "reports/vfio-guest-serial.log"
REPORT_OUT = ROOT / "reports/vfio-guest-result.json"

# Kernel modules the guest needs for its 9p mounts, in load order.
#
# Their paths move between kernel trees, fscache was removed in Linux 6.1, and
# several of them are built into the kernel rather than built as modules, so
# they are resolved with modinfo against the running kernel rather than being
# hardcoded to one tree's layout.
GUEST_MODULES = ("netfs", "fscache", "9pnet", "9pnet_virtio", "9p")


def sudo_prefix() -> str:
    """Privilege-escalation prefix for host commands.

    On a Proxmox host this script normally runs as root and needs no sudo at
    all; on the original build host it ran as an ordinary user and needed
    passwordless sudo. Dropping sudo when it is not needed also keeps a
    password prompt out of a scripted run.
    """
    return "" if os.geteuid() == 0 else "sudo -n "


def resolve_guest_modules(kver: str) -> list[tuple[str, Path]]:
    """Resolve the guest's 9p kernel modules for the running kernel.

    A module that is built in, or that no longer exists in this kernel, is
    skipped with a note rather than treated as a fatal error: the guest
    simply does not need it.
    """
    resolved: list[tuple[str, Path]] = []
    for name in GUEST_MODULES:
        probe = subprocess.run(
            ["modinfo", "-k", kver, "-n", name], capture_output=True, text=True
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            print(f"note: guest module {name} is built in or absent for {kver}; skipping")
            continue
        path = Path(probe.stdout.strip().splitlines()[0])
        if not path.exists():
            print(f"note: guest module {name} resolved to {path}, which does not exist; skipping")
            continue
        resolved.append((name, path))
    return resolved


def detect_sm_target(bdf: str) -> str | None:
    """Ask the repository's CUDA selector which PTX target this GPU needs.

    Returns None when the selector cannot answer, which leaves the caller to
    require an explicit --sm-target rather than guessing one.
    """
    selector = ROOT / "tools" / "cuda_sm_selector.py"
    if not selector.exists():
        return None
    probe = subprocess.run(
        [sys.executable, str(selector), "--bdf", bdf],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        return None
    return probe.stdout.strip() or None


def sh(cmd: str, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, shell=True, text=True, capture_output=True, check=check, timeout=timeout)


def ensure_vfio_bound(bdf: str) -> None:
    iommu_dir = Path(f"/sys/bus/pci/devices/{bdf}/iommu_group/devices")
    if not iommu_dir.exists():
        raise RuntimeError(f"{bdf} has no IOMMU group (is intel_iommu=on active?)")
    members = sorted(p.name for p in iommu_dir.iterdir())
    if members != [bdf]:
        raise RuntimeError(f"{bdf} IOMMU group is not isolated: {members}")

    drv_link = Path(f"/sys/bus/pci/devices/{bdf}/driver")
    if drv_link.exists():
        drv = drv_link.resolve().name
        if drv == "vfio-pci":
            return
        sh(f"echo {bdf} | {sudo_prefix()}tee /sys/bus/pci/drivers/{drv}/unbind >/dev/null")

    sh(f"echo vfio-pci | {sudo_prefix()}tee /sys/bus/pci/devices/{bdf}/driver_override >/dev/null")
    sh(f"echo {bdf} | {sudo_prefix()}tee /sys/bus/pci/drivers/vfio-pci/bind >/dev/null")


def build_initramfs(guest_cmd: str, extra_modparams: str, driver: str, out_dir: Path, initramfs_path: Path) -> None:
    fs = out_dir / "root"
    if fs.exists():
        shutil.rmtree(fs)
    for d in ("bin", "dev", "etc", "proc", "sys", "tmp", "usr", "repo", "run", "kmods"):
        (fs / d).mkdir(parents=True, exist_ok=True)
    for link_name, target in (("lib", "usr/lib"), ("lib64", "usr/lib64"), ("sbin", "usr/sbin")):
        (fs / link_name).symlink_to(target)

    shutil.copy2("/usr/bin/busybox", fs / "bin/busybox")
    shutil.copy2("/etc/ld.so.cache", fs / "etc/ld.so.cache")

    kver = os.uname().release
    guest_modules = resolve_guest_modules(kver)
    if not guest_modules:
        raise RuntimeError(
            f"none of the 9p guest modules ({', '.join(GUEST_MODULES)}) could be "
            f"resolved for kernel {kver}; the guest cannot mount /usr and the repo"
        )
    for name, src in guest_modules:
        shutil.copy2(src, fs / "kmods" / f"{name}.ko")

    if not VMLINUZ.exists():
        VMLINUZ.parent.mkdir(parents=True, exist_ok=True)
        sh(f"{sudo_prefix()}cat /boot/vmlinuz-{kver} > {VMLINUZ}")

    if driver == "stock":
        load_block = f"""
STOCK_DIR="/usr/lib/modules/{kver}/updates/dkms"
[ -f "$STOCK_DIR/nvidia.ko" ] || STOCK_DIR="/repo/target/stock-580-kmods"
# drm.ko is built into many modern kernels; load it only when it is a module.
if [ -f /usr/lib/modules/{kver}/kernel/drivers/gpu/drm/drm.ko ]; then
    insmod /usr/lib/modules/{kver}/kernel/drivers/gpu/drm/drm.ko
fi
insmod "$STOCK_DIR/nvidia.ko" {extra_modparams} && \\
insmod "$STOCK_DIR/nvidia-uvm.ko" && \\
echo "NV_RS_VFIO_INSMOD_OK $GPU_BDFS stock" || {{ echo "NV_RS_VFIO_INSMOD_FAIL $GPU_BDFS stock"; dmesg | tail -n 40; poweroff -f; }}
mknod -m 666 /dev/nvidiactl c 195 255 2>/dev/null || true
i=0
while [ "$i" -lt "$GPU_COUNT" ]; do
    mknod -m 666 "/dev/nvidia$i" c 195 "$i" 2>/dev/null || true
    i=$((i + 1))
done
UVM_MAJ=$(awk '$2=="nvidia-uvm"{{print $1}}' /proc/devices)
[ -n "$UVM_MAJ" ] && mknod -m 666 /dev/nvidia-uvm c "$UVM_MAJ" 0 2>/dev/null || true
"""
        unload_block = """
rmmod nvidia_uvm 2>/dev/null || true
if rmmod nvidia; then echo "NV_RS_VFIO_RMMOD_OK"; else echo "NV_RS_VFIO_RMMOD_FAIL"; fi
"""
    else:
        load_block = f"""
if insmod /repo/kernel-open/nvidia_rs.ko pci_target="$GPU_BDFS" runtime_engines=1 {extra_modparams}; then
    echo "NV_RS_VFIO_INSMOD_OK $GPU_BDFS"
else
    echo "NV_RS_VFIO_INSMOD_FAIL $GPU_BDFS"
    dmesg | tail -n 40
    poweroff -f
fi

# Expose standalone /dev/nvidia* character device nodes + /proc/driver/nvidia/params + /sys/module/nvidia*/initstate
touch /dev/nvidiactl /dev/nvidia-uvm
mount --bind /dev/nvidia-rs-rmapi-ctl /dev/nvidiactl
mount --bind /dev/nvidia-rs-uvm /dev/nvidia-uvm
ln -sf ../nvidiactl /dev/char/195:255
i=0
while [ "$i" -lt "$GPU_COUNT" ]; do
    if [ -e "/dev/nvidia-rs-rmapi-gpu$i" ]; then
        touch "/dev/nvidia$i"
        mount --bind "/dev/nvidia-rs-rmapi-gpu$i" "/dev/nvidia$i"
        ln -sf "../nvidia$i" "/dev/char/195:$i"
    fi
    i=$((i + 1))
done

mkdir -p /tmp/proc_driver/nvidia/gpus
for bdf in $GPU_BDF_LIST; do
    mkdir -p "/tmp/proc_driver/nvidia/gpus/$bdf"
done
printf 'ModifyDeviceFiles: 0\\nDeviceFileUID: 0\\nDeviceFileGID: 0\\nDeviceFileMode: 438\\n' > /tmp/proc_driver/nvidia/params
mount --bind /tmp/proc_driver /proc/driver

mkdir -p /tmp/sys_module/nvidia /tmp/sys_module/nvidia_uvm
echo live > /tmp/sys_module/nvidia/initstate
echo live > /tmp/sys_module/nvidia_uvm/initstate
mount --bind /tmp/sys_module /sys/module
"""
        unload_block = """
for bdf in $GPU_BDF_LIST; do
    echo "$bdf" > /sys/bus/pci/drivers/nvidia_rs/unbind 2>/dev/null || true
done
if rmmod nvidia_rs; then
    echo "NV_RS_VFIO_RMMOD_OK"
else
    echo "NV_RS_VFIO_RMMOD_FAIL"
fi
"""

    insmod_lines = "\n".join(f"insmod /kmods/{name}.ko" for name, _ in guest_modules)
    init_script = f"""#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /dev/pts /dev/shm /dev/char /tmp
mount -t devpts devpts /dev/pts
mount -t tmpfs -o mode=1777 tmpfs /dev/shm
mount -t tmpfs tmpfs /tmp

echo "NV_RS_VFIO_BOOT_OK"
{insmod_lines}

mount -t 9p -o trans=virtio,version=9p2000.L,ro,msize=1048576 hostusr /usr
mount -t 9p -o trans=virtio,version=9p2000.L,msize=1048576 repo /repo
export PATH="/bin:/usr/bin:/usr/sbin"
export LD_LIBRARY_PATH="/usr/lib/x86_64-linux-gnu:/usr/local/cuda/lib64"

echo "NV_RS_VFIO_PCI_DEVICES:"
ls -la /sys/bus/pci/devices/
GPU_BDF=""
GPU_BDFS=""
GPU_BDF_LIST=""
GPU_COUNT=0
for p in /sys/bus/pci/devices/*; do
    v=$(cat "$p/vendor" 2>/dev/null || true)
    d=$(cat "$p/device" 2>/dev/null || true)
    if [ "$v" = "0x10de" ]; then
        bdf=$(basename "$p")
        if [ -z "$GPU_BDF" ]; then
            GPU_BDF="$bdf"
            GPU_BDFS="$bdf"
        else
            GPU_BDFS="$GPU_BDFS,$bdf"
        fi
        GPU_BDF_LIST="$GPU_BDF_LIST $bdf"
        GPU_COUNT=$((GPU_COUNT + 1))
        echo "NV_RS_VFIO_FOUND_GPU $bdf vendor=$v device=$d index=$((GPU_COUNT - 1))"
    fi
done

if [ "$GPU_COUNT" -eq 0 ]; then
    echo "NV_RS_VFIO_ERROR no_nvidia_gpu_found"
    poweroff -f
fi
{load_block}
echo "NV_RS_VFIO_RUN_START"
{guest_cmd}
RC=$?
echo "NV_RS_VFIO_RUN_END rc=$RC"
{unload_block}
dmesg | grep -E 'nvidia_rs|NVRM|4752001a|BUG|Oops' | tail -n 80
sync
poweroff -f
"""
    init_path = fs / "init"
    init_path.write_text(init_script)
    init_path.chmod(0o755)
    sh(f"(cd {fs} && find . -print0 | cpio --null -o -H newc 2>/dev/null | gzip -n -1 > {initramfs_path})")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run nvidia_rs.ko or stock nvidia.ko on one or more VFIO-passed GPUs inside a disposable QEMU/KVM VM")
    ap.add_argument(
        "--bdf",
        action="append",
        default=None,
        required=True,
        help="Host PCI BDF to pass through (may be repeated). Required: no GPU is assumed.",
    )
    ap.add_argument("--driver", choices=("rust", "stock"), default="rust", help="Driver to load inside the VM")
    ap.add_argument("--timeout", type=int, default=90, help="QEMU wall-clock timeout in seconds")
    ap.add_argument("--modparams", default="", help="Extra kernel module parameters")
    ap.add_argument(
        "--sm-target",
        default=None,
        help="PTX target for the guest workload (default: detected from the first BDF via tools/cuda_sm_selector.py)",
    )
    ap.add_argument(
        "--cmd",
        default=None,
        help=(
            "Command to execute inside the guest VM ($GPU_BDF is the first GPU BDF, "
            "$GPU_BDFS is comma-separated). Default: the arch-parameterized parity "
            "suite against native_hello.<sm>.cubin for the detected --sm-target."
        ),
    )
    args = ap.parse_args()
    bdfs = args.bdf

    sm_target = args.sm_target or detect_sm_target(bdfs[0])
    if sm_target is None and args.cmd is None:
        print(
            f"ABORT: could not detect the PTX target for {bdfs[0]}; "
            "pass --sm-target or --cmd explicitly"
        )
        return 1
    if args.cmd is None:
        # The repository's cubins are named native_hello.sm70.cubin, without the
        # underscore the PTX target itself uses.
        sm_slug = sm_target.replace("sm_", "sm")
        args.cmd = (
            "/repo/target/vm-module/cuda-parity-arch "
            f"/repo/target/hardware-hello/native_hello.{sm_slug}.cubin "
            f'"$GPU_BDF" {sm_target}'
        )

    taint = int(Path("/proc/sys/kernel/tainted").read_text().strip())
    if taint & 128:
        print(f"ABORT: host kernel has oops taint bit set ({taint})")
        return 1

    tag = "-".join(b.replace(":", "_").replace(".", "_") for b in bdfs) + f"-{args.driver}"
    out_dir = OUT / tag
    out_dir.mkdir(parents=True, exist_ok=True)
    initramfs_path = out_dir / "initramfs.cpio.gz"
    log_out = ROOT / f"reports/vfio-guest-{tag}.log"
    report_out = ROOT / f"reports/vfio-guest-{tag}.json"

    for bdf in bdfs:
        ensure_vfio_bound(bdf)
    build_initramfs(args.cmd, args.modparams, args.driver, out_dir, initramfs_path)

    hole64_gb = max(64, 64 * len(bdfs))
    ram_mb = max(4096, 2048 * len(bdfs))
    qemu_cmd = [
        *sudo_prefix().split(),
        "qemu-system-x86_64",
        "-machine", "q35,accel=kvm",
        "-cpu", "host,host-phys-bits=on",
        "-m", str(ram_mb),
        "-smp", "4",
        "-nodefaults",
        "-display", "none",
        "-serial", "stdio",
        "-monitor", "none",
        "-no-reboot",
        "-nic", "none",
        "-global", f"q35-pcihost.pci-hole64-size={hole64_gb}G",
    ]
    if len(bdfs) >= 2:
        # Place all multi-GPU VFIO devices behind a common virtual PCIe switch so
        # direct PCIe BAR1 P2P is supported across every GPU pair in stock & Rust drivers.
        qemu_cmd += [
            "-device", "pcie-root-port,id=rp0,slot=1,chassis=1",
            "-device", "x3130-upstream,id=sw_up,bus=rp0",
        ]
        for idx, bdf in enumerate(bdfs):
            slot = idx + 1
            qemu_cmd += [
                "-device", f"xio3130-downstream,id=sw_dn{idx},bus=sw_up,slot={slot},chassis={slot + 1}",
                "-device", f"vfio-pci,host={bdf},bus=sw_dn{idx}",
            ]
    else:
        for idx, bdf in enumerate(bdfs):
            slot = idx + 1
            qemu_cmd += [
                "-device", f"pcie-root-port,id=rp{idx},slot={slot},chassis={slot}",
                "-device", f"vfio-pci,host={bdf},bus=rp{idx}",
            ]
    qemu_cmd += [
        "-virtfs", f"local,path={ROOT},mount_tag=repo,security_model=none",
        "-virtfs", "local,path=/usr,mount_tag=hostusr,security_model=none,readonly=on",
        "-kernel", str(VMLINUZ),
        "-initrd", str(initramfs_path),
        "-append", "console=ttyS0 rdinit=/init panic=-1 nokaslr pci=realloc",
    ]

    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(qemu_cmd, capture_output=True, text=True, timeout=args.timeout)
        out = proc.stdout + proc.stderr
        rc = proc.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        out = (e.stdout or b"").decode(errors="replace") + (e.stderr or b"").decode(errors="replace")
        rc = None
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)

    log_out.write_text(out)
    run_rc = None
    suite_json = None
    for line in out.splitlines():
        s = line.strip()
        if "NV_RS_VFIO_RUN_END rc=" in s:
            tail = s.split("NV_RS_VFIO_RUN_END rc=", 1)[1].split()[0]
            try:
                run_rc = int(tail)
            except ValueError:
                pass
        elif s.startswith("{") and s.endswith("}") and '"passed":' in s:
            try:
                suite_json = json.loads(s)
            except json.JSONDecodeError:
                pass

    clean_unload = ("4752001a 00000000" in out) if args.driver == "rust" else True
    rmmod_ok = "NV_RS_VFIO_RMMOD_OK" in out
    passed = (not timed_out) and (rc == 0) and (run_rc == 0) and rmmod_ok and clean_unload and (
        suite_json is None or suite_json.get("passed") is True
    )
    report = {
        "passed": passed,
        "bdf": bdfs[0] if len(bdfs) == 1 else ",".join(bdfs),
        "bdfs": bdfs,
        "driver": args.driver,
        "sm_target": sm_target,
        "guest_cmd": args.cmd,
        "elapsed_ms": elapsed_ms,
        "timed_out": timed_out,
        "qemu_rc": rc,
        "guest_run_rc": run_rc,
        "rmmod_ok": rmmod_ok,
        "clean_unload": clean_unload,
        "suite_result": suite_json,
        "log": str(log_out),
    }
    report_out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
