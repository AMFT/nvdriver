#!/usr/bin/env python3
"""Map a PCI BDF to the PTX target the CUDA workloads must be compiled for.

The T620 hosts Tesla P40 (Pascal, compute capability 6.1) and Tesla M10 dies
(Maxwell, compute capability 5.0). Every CUDA workload in this repository used
to hardcode ``.target sm_70``, which cannot load on either of them. This
script is the single place that decides the target.

Usage
-----
    cuda_sm_selector.py --bdf 0000:03:00.0
    cuda_sm_selector.py --bdf 0000:03:00.0 --pci-path /sys/bus/pci/devices
    cuda_sm_selector.py --bdf 0000:03:00.0 --devices-json '[{"bdf":...}]'
    cuda_sm_selector.py --collect

With no ``--devices-json`` the inventory is collected from the running host:
``nvidia-smi`` supplies the bus id, name and compute capability, and sysfs
supplies the PCI device id when the sysfs tree is readable.

A device whose compute capability is not in the map is an error. The script
never falls back to a default target: a cubin built for the wrong
architecture fails to load at run time and looks like a driver bug, when the
real cause is a missing mapping.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# Compute capability -> PTX target. Only architectures the driver supports are
# listed; anything else must fail loudly rather than silently fall back.
CAPABILITY_TO_TARGET = {
    "5.0": "sm_50",
    "5.2": "sm_52",
    "5.3": "sm_53",
    "6.0": "sm_60",
    "6.1": "sm_61",
    "6.2": "sm_62",
    "7.0": "sm_70",
}

DEFAULT_PCI_PATH = "/sys/bus/pci/devices"


def normalize_bdf(bus_id: str) -> str:
    """Normalize a PCI address to the short ``domain:bus:device.function`` form.

    ``nvidia-smi`` prints a 32-bit domain (``00000000:02:00.0``) while the
    kernel and every BDF in this repository use a 16-bit domain
    (``0000:02:00.0``). The two must compare equal.
    """
    text = str(bus_id).strip().lower()
    if ":" not in text:
        return text
    domain, rest = text.split(":", 1)
    if len(domain) > 4:
        domain = domain[-4:]
    return f"{domain}:{rest}"


def capability_to_target(compute_cap: str) -> str:
    """Return the PTX target for a compute capability string.

    Raises KeyError for a capability this tool does not know how to target.
    """
    cap = str(compute_cap).strip()
    try:
        return CAPABILITY_TO_TARGET[cap]
    except KeyError:
        raise KeyError(
            f"no PTX target for compute capability {cap!r}; "
            f"known capabilities: {', '.join(sorted(CAPABILITY_TO_TARGET))}"
        ) from None


def select_target(devices: list[dict], bdf: str) -> str:
    """Return the PTX target for ``bdf`` from a device inventory."""
    wanted = normalize_bdf(bdf)
    for device in devices:
        if normalize_bdf(device.get("bdf", "")) == wanted:
            name = device.get("name", "unknown device")
            return capability_to_target(device.get("compute_cap", ""))
    raise KeyError(f"no device found at BDF {wanted}")


def collect_devices(pci_path: str = DEFAULT_PCI_PATH) -> list[dict]:
    """Read the GPU inventory from the running host.

    ``nvidia-smi`` is the authority for bus id, name and compute capability.
    sysfs, when readable, adds the PCI device id so the inventory can be tied
    back to the hardware without trusting the name string.
    """
    query = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=pci.bus_id,name,compute_cap",
            "--format=csv,noheader,nounits",
        ],
        capture_output=True,
        text=True,
    )
    if query.returncode != 0:
        raise RuntimeError(
            f"nvidia-smi failed (rc={query.returncode}): {query.stderr.strip()}"
        )

    devices: list[dict] = []
    for line in query.stdout.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        # Split from the right: the compute capability is always last and the
        # device name is the only field that could contain a comma.
        parts = [p.strip() for p in line.split(",", 2)]
        if len(parts) != 3:
            continue
        bus_id, name, cap = parts
        bdf = normalize_bdf(bus_id)
        device = {"bdf": bdf, "name": name, "compute_cap": cap}
        device_node = Path(pci_path) / bdf
        if device_node.is_dir():
            try:
                # sysfs already prints the id in hex form ("0x1b38").
                device["pci_device_id"] = (
                    (device_node / "device").read_text().strip().lower()
                )
            except OSError:
                pass
        devices.append(device)
    return devices


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Print the PTX target for a PCI BDF.",
    )
    parser.add_argument("--bdf", help="PCI BDF, e.g. 0000:02:00.0")
    parser.add_argument(
        "--devices-json",
        default=None,
        help="JSON list of devices, as produced by --collect",
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Print the device inventory JSON on stdout and exit",
    )
    parser.add_argument(
        "--pci-path",
        default=DEFAULT_PCI_PATH,
        help="sysfs PCI device root used when collecting from this host",
    )
    args = parser.parse_args()

    if args.collect:
        try:
            print(json.dumps(collect_devices(args.pci_path)))
        except (RuntimeError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0

    if not args.bdf:
        parser.error("--bdf is required unless --collect is given")

    try:
        if args.devices_json:
            devices = json.loads(args.devices_json)
        else:
            devices = collect_devices(args.pci_path)
        print(select_target(devices, args.bdf))
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
