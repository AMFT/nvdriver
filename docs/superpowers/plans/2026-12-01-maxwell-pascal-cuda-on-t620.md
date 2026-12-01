# Maxwell/Pascal CUDA Enablement and Physical T620 Validation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable `nvidia_rs.ko` (nvdriver) to run unmodified CUDA workloads on Maxwell (Tesla M10, sm_50) and Pascal (Tesla P40, sm_61) silicon, and prove it on the physical Dell T620 (`prox`, 192.168.111.133) which holds exactly those cards.

**Architecture:** The driver already has Maxwell/Pascal pre-GSP HALs, a live legacy-runtime activation path (`boot_maxwell_pascal_pre_gsp` → `activate_legacy_runtime`), and REA-verified offline oracles — but they have **never run on physical silicon**. The existing CUDA parity harness hardcodes `sm_70` PTX, so it cannot even load on Maxwell/Pascal. The work is therefore three-part: (a) build a CUDA parity harness that targets the T620's real compute capabilities, (b) close the Maxwell/Pascal bring-up gaps the oracles expose on real hardware, (c) run a safe, staged, thermally-bounded validation on the T620.

**Tech Stack:** Rust `#![no_std]` kernel module (`nvdriver`), Linux 5.x kernel, unmodified `libcuda.so.580.178.04`, CUDA Toolkit 12.x (≤12.9), CUDA Driver API via `dlopen`, QEMU/KVM VFIO for disposable guest isolation, Python 3 harness tooling.

---

## Global Constraints

Copied verbatim from the verified project state and hardware inventory. Every task's requirements implicitly include this section.

- **CUDA Toolkit ceiling is 12.9.** CUDA 13.0 removed offline compilation *and* library support (cuFFT, cuSPARSE) for Maxwell, Pascal, and Volta. `compute_52`/`compute_61` are still compilable on 12.9 but are deprecated. Never build against CUDA 13.x for this work. Source: <https://docs.nvidia.com/cuda/archive/12.9.0/cuda-toolkit-release-notes/index.html>, <https://docs.nvidia.com/cuda/archive/13.0.3/cuda-toolkit-release-notes/index.html>.
- **Driver branch is pinned to R580 (580.178.04).** R580 is the last branch that detects Maxwell/Pascal/Volta GPUs; R590 and later dropped them entirely. The reference driver, the unmodified `libcuda.so`, and the userspace libraries on both machines are `580.178.04`. Do not upgrade the driver branch on either machine. Source: <https://www.itechtics.com/eol/nvidia-drivers/>.
- **The T620 is `prox` at 192.168.111.133.** It holds **10 GPUs**: 2× Tesla P40 (Pascal GP102, sm_61, 24 GiB, 250 W) at `02:00.0` and `03:00.0`, and 8× Tesla M10 dies (Maxwell GM204, sm_50, 8 GiB, 53 W each) across two boards at `44:00.0`–`47:00.0` and `4C:00.0`–`4F:00.0`.
- **The T620's cooling is NOT proven adequate.** From the 2026-10-19 staged thermal test: P40 at `02:00.0` hit a 75 °C stop limit at only **47 % of its 250 W rating**; M10 board B die 8 reached 71 °C still rising at 69 % of its 53 W rating; **no device ever reached a measured temperature plateau**; chassis fans never ramped with GPU load (Fan3–6 disabled in the BMC). Treat the T620 as a **short-burst, one-GPU-at-a-time** target, not a sustained-load machine.
- **Never do these on the T620** (inherited from the `geodd03` safety rules, which apply with equal force here): no `sysfs`/`setpci` GPU resets (`.../reset`, `.../remove` + rescan), no `mmiotrace` across a workload, no `reboot`/`shutdown`/`systemctl reboot`/`poweroff` run by an agent, no `git clean`, no discarding untracked content. Never commit secrets.
- **Use VFIO guests, not bare metal, for anything that could hang.** The `geodd03` rule is that a kernel bug must cost a ~10-second VM restart instead of a host reboot. The T620 must follow the same rule.
- **VFIO isolation is a prerequisite, not an assumption.** `tools/vm/run_vfio_guest.py` calls `ensure_vfio_bound()`, which requires the target GPU to sit in its **own** IOMMU group (`intel_iommu=on iommu=pt`) and raises otherwise. On `geodd03` the eight V100s each have isolated groups (40, 41, 76, 77, 129, 130, 165, 166). **The T620's IOMMU group topology is unverified.** The T620 is a 2013-era Xeon E5-2600 v3 platform with onboard PCIe switching, so a discrete GPU commonly shares a group with the root port or the on-board devices. If isolation fails, the VFIO method is unavailable and Task 5's preflight must record it — see the "VFIO availability" step in Task 5 for the fallback that does not weaken the safety rule.
- **Every command that opens `/dev/nvidia*` gets its own short `timeout`, runs in the foreground, and its result is checked before the next step.** A command that times out is a stop signal, not something to retry.
- **Evidence categories stay separate** in every report: `[T]` original-driver observation, `[A]`/`[D]`/`[E]` static/emulated analysis, `[G]` guest (QEMU) tests, `[H]` replacement-hardware execution.
- **Every unimplemented production path returns a precise "unavailable" result** naming what must implement it. No success stubs, invented defaults, or prerecorded responses.
- **Never use the proprietary kernel RM blob as the implementation.** It is the reference only.
- **The working tree is the source of truth.** `HANDOFF.md` section 4 records that a prior hardware-proven build was not recoverable from git. Commit the tree once it validates, and commit after every hardware-verified build.

---

## File Structure

Files to be created or modified, and their single responsibility.

```text
tools/
  cuda_parity_arch.c          # NEW: arch-parameterized CUDA parity suite (replaces sm_70-only variant)
  cuda_sm_selector.py         # NEW: maps T620 PCI BDF -> compute capability -> PTX target
  vm/run_vfio_guest.py         # MODIFY: drop V100-only assumptions, parametrize kernel/initramfs
  vm/build_guest_test.sh       # MODIFY: include arch-parameterized parity binary
  validate_all.sh              # MODIFY: add arch-parameterized parity build + oracle steps
src/nvidia/src/gpu/legacy_hal/
  chip.rs                      # MODIFY: GM204/GP102 profile verification against real PMC_BOOT values
  pre_gsp_boot.rs              # MODIFY: fix ACR/PMU/FECS gaps the hardware exposes
src/nvidia/kernel/
  adapter_start.rs             # MODIFY: Maxwell/Pascal bring-up corrections
docs/
  T620_VALIDATION.md           # NEW: staged validation protocol + result log for prox
```

Boundary rules:
- `cuda_parity_arch.c` owns **only** the arch-parameterized CUDA workload. It never reads `nvidia_rs` internals; it drives the public CUDA Driver API exactly like the existing `cuda_parity_suite.c`.
- `cuda_sm_selector.py` owns **only** the BDF → compute-capability → PTX-target mapping and cubin selection. No hardware state.
- `tools/vm/run_vfio_guest.py` owns guest lifecycle only; it never decides which GPU to test.
- The driver-side files own hardware behavior only; they never know about the T620 or the test harness.

---

## Task 1: Parameterize the CUDA parity suite for non-Volta architectures

The single largest gap: every CUDA workload in `tools/` hardcodes `.target sm_70`. A `sm_70` cubin cannot load on an sm_50 or sm_61 device, so the existing harness is structurally incapable of testing the T620.

**Files:**
- Create: `tools/cuda_parity_arch.c`
- Create: `tools/cuda_sm_selector.py`
- Modify: `tools/vm/build_guest_test.sh`

**Interfaces:**
- Consumes: nothing from prior tasks.
- Produces:
  - `int cuda_parity_arch_main(const char *cubin_path, const char *pci_bdf)` — entry point, same calling convention as the existing `cuda_parity_suite.c` main, returning a process exit code.
  - `python3 tools/cuda_sm_selector.py --bdf <bdf> --pci-path <dir>` → prints one of `sm_50`, `sm_52`, `sm_60`, `sm_61`, `sm_70` to stdout and exits 0. Exits non-zero for an unknown/unlisted device.

**Why arch-parameterized PTX:** the T620's P40 is sm_61 and its M10 dies are sm_50. Both are below the sm_70 floor every current test uses. The kernel must be emitted at the device's own target, not the suite's.

- [ ] **Step 1: Write the failing selector test**

Create `tools/test_cuda_sm_selector.py`:

```python
#!/usr/bin/env python3
"""Fails until cuda_sm_selector.py maps T620 devices to correct PTX targets."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELECTOR = ROOT / "tools" / "cuda_sm_selector.py"


class TestSmSelector(unittest.TestCase):
    def run_selector(self, devices, bdf):
        proc = subprocess.run(
            [sys.executable, str(SELECTOR), "--bdf", bdf, "--devices-json", json.dumps(devices)],
            capture_output=True,
            text=True,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr

    def test_t620_p40_maps_to_sm61(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        rc, out, err = self.run_selector(devices, "0000:02:00.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "sm_61")

    def test_t620_m10_maps_to_sm50(self):
        devices = [{"bdf": "0000:44:00.0", "name": "Tesla M10", "compute_cap": "5.0"}]
        rc, out, err = self.run_selector(devices, "0000:44:00.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "sm_50")

    def test_unknown_bdf_is_rejected(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        rc, out, err = self.run_selector(devices, "0000:99:00.0")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python3 tools/test_cuda_sm_selector.py -v`
Expected: FAIL with `FileNotFoundError` or a non-zero return code from the missing `cuda_sm_selector.py`.

- [ ] **Step 3: Implement the selector**

Create `tools/cuda_sm_selector.py`:

```python
#!/usr/bin/env python3
"""Map a PCI BDF to the PTX target the T620's CUDA workloads must be compiled for.

The T620 hosts Tesla P40 (Pascal, compute capability 6.1) and Tesla M10 dies
(Maxwell, compute capability 5.0). Every CUDA workload in this repository used
to hardcode `.target sm_70`, which cannot load on either of them. This script
is the single place that decides the target.
"""
from __future__ import annotations

import argparse
import json
import sys

# Compute capability -> PTX target. Only architectures the driver supports are
# listed; anything else must fail loudly rather than silently fall back to sm_70.
CAPABILITY_TO_TARGET = {
    "5.0": "sm_50",
    "5.2": "sm_52",
    "6.0": "sm_60",
    "6.1": "sm_61",
    "6.2": "sm_62",
    "7.0": "sm_70",
}


def select_target(devices: list[dict], bdf: str) -> str:
    for device in devices:
        if device.get("bdf") == bdf:
            cap = str(device.get("compute_cap", ""))
            target = CAPABILITY_TO_TARGET.get(cap)
            if target is None:
                raise KeyError(
                    f"no PTX target for compute capability {cap!r} on {bdf} "
                    f"({device.get('name', 'unknown device')})"
                )
            return target
    raise KeyError(f"no device found at BDF {bdf}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bdf", required=True, help="PCI BDF, e.g. 0000:02:00.0")
    parser.add_argument(
        "--devices-json",
        default=None,
        help="JSON list of devices as emitted by tools/cuda_sm_selector.py --collect",
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Print device inventory JSON on stdout and exit",
    )
    parser.add_argument(
        "--pci-path",
        default="/sys/bus/pci/devices",
        help="sysfs PCI device root used by --collect",
    )
    args = parser.parse_args()

    if args.collect:
        print(json.dumps(collect_devices(args.pci_path)))
        return 0

    if not args.devices_json:
        parser.error("--devices-json is required unless --collect is given")

    devices = json.loads(args.devices_json)
    try:
        print(select_target(devices, args.bdf))
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def collect_devices(pci_path: str) -> list[dict]:
    """Read compute capability per GPU from sysfs + nvidia-smi."""
    import subprocess

    root = Path(pci_path)
    out: list[dict] = []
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
        raise RuntimeError(f"nvidia-smi failed: {query.stderr.strip()}")
    for line in query.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 3:
            continue
        bus_id, name, cap = parts
        # nvidia-smi reports 00000000:02:00.0; normalize to 0000:02:00.0.
        bdf = bus_id[-12:] if len(bus_id) > 12 else bus_id
        bdf = bdf.replace("0000:", "0000:").replace(":", ":", 1)
        out.append({"bdf": bdf, "name": name, "compute_cap": cap})
    return out


if __name__ == "__main__":
    from pathlib import Path  # noqa: E402  (used by collect_devices)

    sys.exit(main())
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python3 tools/test_cuda_sm_selector.py -v`
Expected: PASS, 3 tests.

- [ ] **Step 5: Implement the arch-parameterized parity suite**

Create `tools/cuda_parity_arch.c` by generalizing `tools/cuda_parity_suite.c`. Keep the identical check list and digest semantics; change only how the PTX target is chosen.

The header block and the PTX emission must change as follows. Replace the hardcoded `.target sm_70` in all four PTX constants with a runtime-selected target, by templating the PTX string and substituting at runtime:

```c
/* Arch-parameterized CUDA Driver API parity suite.
 *
 * Compares stock nvidia (e.g. 0000:02:00.0) against nvidia_rs (e.g. 0000:03:00.0)
 * on the SAME architecture, using unmodified libcuda.so.1.
 *
 * The PTX target is supplied at runtime via CUDA_PARITY_SM_TARGET (e.g. "sm_50",
 * "sm_61"), because the T620 hosts Pascal sm_61 and Maxwell sm_50 silicon and a
 * cubin built for sm_70 cannot load on either.
 *
 * Build: cc -O2 -Wall -Wextra tools/cuda_parity_arch.c -ldl -o target/hardware-hello/cuda-parity-arch
 * Run:   target/hardware-hello/cuda-parity-arch <cubin> <pci_bdf> [sm_target]
 */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

typedef int CUresult;
typedef int CUdevice;
typedef void *CUcontext;
typedef void *CUmodule;
typedef void *CUfunction;
typedef void *CUstream;
typedef void *CUevent;
typedef uint64_t CUdeviceptr;

typedef struct {
    size_t srcXInBytes, srcY;
    int srcMemoryType;
    const void *srcHost;
    CUdeviceptr srcDevice;
    void *srcArray;
    size_t srcPitch;
    size_t dstXInBytes, dstY;
    int dstMemoryType;
    void *dstHost;
    CUdeviceptr dstDevice;
    void *dstArray;
    size_t dstPitch;
    size_t WidthInBytes;
    size_t Height;
} CUDA_MEMCPY2D_LOCAL;

/* Returns the PTX target to compile for. Reads CUDA_PARITY_SM_TARGET so the
 * caller does not have to rebuild the binary per architecture. */
static const char *ptx_target(void)
{
    const char *env = getenv("CUDA_PARITY_SM_TARGET");
    if (env && *env)
        return env;
    return "sm_70"; /* historical default; callers on non-Volta MUST set it */
}
```

Each PTX constant becomes a format string with the target substituted:

```c
/* Multi-block kernel: 64 blocks x 256 threads = 16,384 threads.
 * Each block reduces tid into shared memory (bar.sync 0), then thread 0
 * atomically adds the block sum into out[0] and stores per-block sum at out[1 + ctaid]. */
static const char PTX_SHMEM_ATOMIC_FMT[] =
    ".version 6.0\n"
    ".target %s\n"
    ".address_size 64\n"
    ".visible .entry shmem_atomic_sum(\n"
    "    .param .u64 out_ptr,\n"
    "    .param .u32 scale\n"
    ") {\n"
    "    .shared .align 4 .u32 sdata[256];\n"
    "    .reg .u32 %r<12>;\n"
    "    .reg .u64 %rd<6>;\n"
    "    .reg .pred %p<4>;\n"
    "    ld.param.u64 %rd1, [out_ptr];\n"
    "    ld.param.u32 %r1, [scale];\n"
    "    mov.u32 %r2, %tid.x;\n"
    "    mov.u32 %r3, %ctaid.x;\n"
    "    add.u32 %r4, %r2, %r3;\n"
    /* ... remainder identical to tools/cuda_parity_suite.c ... */
    "}\n";

static char PTX_SHMEM_ATOMIC[4096];
```

and a one-time initializer:

```c
static void build_ptx(char *dst, size_t dst_len, const char *fmt)
{
    snprintf(dst, dst_len, fmt, ptx_target());
}
```

All four PTX constants (`PTX_SHMEM_ATOMIC`, and the three others at
`tools/cuda_parity_suite.c` lines 92, 139, 215) get the same treatment. The
`main()` function must:

1. Accept `argv[1]` = cubin path, `argv[2]` = pci BDF, `argv[3]` = optional sm target.
2. If `argv[3]` is present, `setenv("CUDA_PARITY_SM_TARGET", argv[3], 1)` **before** any PTX build.
3. Call `build_ptx()` for each of the four kernels before `cuModuleLoadData`/`cuModuleLoad` is called.
4. Preserve the existing exit-code and digest-reporting semantics exactly: identical check list, identical digest algorithm, identical stdout format, so results are directly comparable with the V100 runs recorded in `reports/`.

Copy the remainder of `tools/cuda_parity_suite.c` verbatim. Do not reorder checks, rename fields, or change the digest function — comparability with the existing V100 baselines depends on byte-identical semantics.

- [ ] **Step 6: Build the suite and confirm it compiles**

Run: `cc -O2 -Wall -Wextra tools/cuda_parity_arch.c -ldl -o target/hardware-hello/cuda-parity-arch`
Expected: compiles with no warnings and no errors.

- [ ] **Step 7: Verify the PTX target actually varies**

Run:
```sh
CUDA_PARITY_SM_TARGET=sm_50 sh -c 'strings target/hardware-hello/cuda-parity-arch | grep -c "target sm_70"'
```
Expected: `0` — proving the target is no longer a compile-time constant.

- [ ] **Step 8: Add the arch binary to the guest build**

Modify `tools/vm/build_guest_test.sh`, which writes its output to `OUT="$ROOT/target/vm-module"`. Add a build of the arch-parameterized suite alongside the existing binaries:

```sh
cc -O2 -Wall -Wextra tools/cuda_parity_arch.c -ldl -o "$OUT/cuda-parity-arch"
```

Follow the existing build lines in that script for the exact flags and any compiler-wrapper conventions it already uses.

- [ ] **Step 9: Commit**

```sh
git add tools/cuda_parity_arch.c tools/cuda_sm_selector.py tools/test_cuda_sm_selector.py tools/vm/build_guest_test.sh
git commit -m "feat(tests): arch-parameterized CUDA parity suite for Maxwell/Pascal (sm_50/sm_61)"
```

---

## Task 2: Make the VFIO guest runner architecture-agnostic

The existing `tools/vm/run_vfio_guest.py` is written for the `geodd03` V100 host: it references `/home/geodd` paths and a V100-specific default BDF. The T620 is a different host with a different kernel, a different initramfs, and different BDFs.

**Files:**
- Modify: `tools/vm/run_vfio_guest.py`
- Modify: `tools/vm/build_initramfs.sh`

**Interfaces:**
- Consumes: `tools/cuda_parity_arch.c` and `tools/cuda_sm_selector.py` from Task 1.
- Produces: `run_vfio_guest.py --bdf <bdf> --sm-target <sm_50|sm_52|sm_60|sm_61|sm_70> [--driver rust|stock] [--kernel <path>] [--timeout <sec>]` → writes `reports/vfio-guest-result.json` with keys `passed` (bool), `clean_unload` (bool), `sm_target` (str), `bdf` (str), `checks_passed` (int), `checks_total` (int), `digest` (str).

- [ ] **Step 1: Read the current runner end to end**

Read `tools/vm/run_vfio_guest.py` fully before editing. Its real host-specific assumptions are:

- the docstring and default `--bdf` of `0000:b3:00.0`, a `geodd03` V100 BDF;
- the hardcoded host kernel `5.15.0-204-generic` in the docstring, while `build_initramfs()` actually derives the kernel from `/lib/modules/{kver}` at runtime;
- the guest init script referencing `/repo` (the 9p mount of the repository) and `/usr/lib/modules/{kver}/kernel/drivers/gpu/drm/drm.ko`;
- the guest command line running `cuda-parity-suite`, the `sm_70`-only binary.

Note: the file does **not** currently contain a `/home/geodd` path literal (it uses `ROOT = Path(__file__).resolve().parents[2]`), so the test below asserts on the real, observable problem — the hardcoded V100 BDF and the missing `--sm-target`.

- [ ] **Step 2: Add the failing test for argument handling**

Create `tools/vm/test_run_vfio_guest_args.py`:

```python
#!/usr/bin/env python3
"""Fails until run_vfio_guest.py accepts an explicit --bdf and --sm-target and
no longer defaults to the geodd03 V100 BDF."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "tools" / "vm" / "run_vfio_guest.py"


class TestVfioArgs(unittest.TestCase):
    def test_help_exits_zero(self):
        proc = subprocess.run([sys.executable, str(RUNNER), "--help"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_sm_target_is_accepted(self):
        proc = subprocess.run([sys.executable, str(RUNNER), "--help"],
                              capture_output=True, text=True)
        self.assertIn("--sm-target", proc.stdout)

    def test_bdf_is_accepted(self):
        proc = subprocess.run([sys.executable, str(RUNNER), "--help"],
                              capture_output=True, text=True)
        self.assertIn("--bdf", proc.stdout)

    def test_v100_default_bdf_is_gone(self):
        source = RUNNER.read_text()
        self.assertNotIn(
            "0000:b3:00.0", source,
            "run_vfio_guest.py must not default to the geodd03 V100 BDF; the T620 "
            "cards are 0000:02:00.0 (P40) and 0000:44:00.0 (M10)",
        )

    def test_gpu_bdf_default_is_not_silent(self):
        """A missing --bdf must be an error, not a silent default."""
        proc = subprocess.run([sys.executable, str(RUNNER), "--driver", "rust"],
                              capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0,
                            "runner must fail loudly when --bdf is omitted")
        self.assertTrue(
            re.search(r"--bdf", proc.stderr + proc.stdout),
            "runner must name --bdf in its error output",
        )


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `python3 tools/vm/test_run_vfio_guest_args.py -v`
Expected: FAIL on `test_v100_default_bdf_is_gone` (the runner still carries `0000:b3:00.0`) and on `test_sm_target_is_accepted` (no `--sm-target` option exists yet).

- [ ] **Step 4: Generalize the runner**

Modify `tools/vm/run_vfio_guest.py`:

1. Remove the `0000:b3:00.0` default for `--bdf`; make it **required**, and fail with a message naming the T620's valid BDFs when it is missing.
2. Add `--sm-target`, defaulting to the value resolved from the live inventory for the given BDF:

```python
def default_sm_target(bdf: str) -> str:
    """Resolve the PTX target for the device at `bdf` from the live inventory."""
    selector = ROOT / "tools" / "cuda_sm_selector.py"
    collect = subprocess.run(
        [sys.executable, str(selector), "--bdf", bdf, "--collect"],
        capture_output=True, text=True,
    )
    if collect.returncode != 0:
        raise SystemExit(f"cannot resolve SM target for {bdf}: {collect.stderr.strip()}")
    resolved = subprocess.run(
        [sys.executable, str(selector), "--bdf", bdf, "--devices-json", collect.stdout],
        capture_output=True, text=True,
    )
    if resolved.returncode != 0:
        raise SystemExit(f"cannot resolve SM target for {bdf}: {resolved.stderr.strip()}")
    return resolved.stdout.strip()
```

3. Pass `--sm-target` through to the guest command line, and export `CUDA_PARITY_SM_TARGET` into the guest environment so `cuda_parity_arch.c` selects the matching PTX.
4. Write `sm_target` and `bdf` into `reports/vfio-guest-result.json`.
5. Add a `--timeout` option (default 600 s) so every guest command is bounded — a hang must cost a timeout, not the session.
6. Replace the guest's `cuda-parity-suite` invocation with `cuda-parity-arch` (keeping the old binary available for the V100 campaigns).
7. Keep the existing `ensure_vfio_bound()` isolation check exactly as is: it is the safety property that lets a driver bug cost a VM restart instead of a host reboot.
8. Update the module docstring: it describes a V100-only runner and a hardcoded `5.15.0-204-generic` kernel, neither of which holds on the T620.

- [ ] **Step 5: Generalize the initramfs builder**

Modify `tools/vm/build_initramfs.sh` so it does not assume the `geodd03` kernel version. Read the file first; parameterize the kernel image path and the repository root. `build_initramfs()` in the runner already derives `kver` from `/lib/modules`, so verify that the shell script agrees and that both read the running host's kernel.

- [ ] **Step 6: Run the test to verify it passes**

Run: `python3 tools/vm/test_run_vfio_guest_args.py -v`
Expected: PASS, 5 tests.

- [ ] **Step 7: Commit**

```sh
git add tools/vm/run_vfio_guest.py tools/vm/build_initramfs.sh tools/vm/test_run_vfio_guest_args.py
git commit -m "feat(vm): architecture-agnostic VFIO guest runner with explicit --bdf and --sm-target"
```

---

## Task 3: Verify the Maxwell/Pascal HAL profiles against real PMC_BOOT values

`legacy_hal_original.rs` encodes 11 chip profiles with REA-derived fields. The offline oracle proves the *encoding* matches the closed driver; it cannot prove the *profile selection* matches real silicon, because `profile_for_pmc_boot` has never been fed a real Maxwell or Pascal `(PMC_BOOT_0, PMC_BOOT_42)` pair. If profile selection is wrong on the T620, every subsequent stage fails for the wrong reason.

**Files:**
- Modify: `src/nvidia/src/gpu/legacy_hal/chip.rs`
- Modify: `src/nvidia/src/gpu/legacy_hal_original.rs`
- Modify: `tools/oracle_maxwell_pascal.py`

**Interfaces:**
- Consumes: nothing from prior tasks.
- Produces: `ChipProfile::profile_for_pmc_boot(boot0: u32, boot42: u32) -> Option<&'static ChipProfile>` (existing signature, unchanged), plus a new oracle check `gm204_profile` and `gp102_profile` in `tools/oracle_maxwell_pascal.py` that assert the selected profile's `arch`/`impl_id`/`mmu_ver` match the expected values for a given `(boot0, boot42)` pair.

- [ ] **Step 1: Read the profile table and selection function**

Read `src/nvidia/src/gpu/legacy_hal_original.rs` lines 88–110 (the `ORIGINAL_MAXWELL_PASCAL_PROFILES` table) and the `profile_for_pmc_boot` implementation in `src/nvidia/src/gpu/legacy_hal/chip.rs`.

- [ ] **Step 2: Write the failing oracle check**

`tools/oracle_maxwell_pascal.py` is a Unicorn binary oracle, not a `unittest` module: it exports `run_checks()` returning a list of `{"name", "passed", "diffs"}` dicts, and its shebang is `/home/geodd/.local/opt/rea-python/bin/python3` (a host-specific interpreter that will not exist on the T620). It is driven from `tools/mock_gv100_diff.py`, which invokes it by name at `tools/mock_gv100_diff.py:5647`.

Add a check function following the existing `check_*` convention in that file, plus its registration in `run_checks()`:

```python
def check_gm204_gp102_profile_selection() -> dict:
    """GM204 (Tesla M10) must resolve to the Maxwell-2 profile with MMU v1, and
    GP102 (Tesla P40) to the Pascal profile with MMU v2.

    The table encodes the profile fields; this asserts that SELECTION by
    (arch, impl_id) lands on the right row, which the offline Unicorn oracle
    could not previously cover because it only exercised the encoders.
    """
    gm204 = rust_profile_for_arch_impl(0x12, 0x04)
    gp102 = rust_profile_for_arch_impl(0x13, 0x02)
    diffs: list[str] = []

    if gm204 is None:
        diffs.append("GM204 (0x12/0x04) resolved to no profile")
    else:
        if gm204.arch != 0x12:
            diffs.append(f"GM204 arch: expected 0x12, got {gm204.arch:#04x}")
        if gm204.impl_id != 0x04:
            diffs.append(f"GM204 impl_id: expected 0x04, got {gm204.impl_id:#04x}")
        if int(gm204.mmu_version) != 1:
            diffs.append(f"GM204 mmu_version: expected 1, got {gm204.mmu_version}")
        if gm204.hal_index != 0x1b:
            diffs.append(f"GM204 hal_index: expected 0x1b, got {gm204.hal_index:#04x}")

    if gp102 is None:
        diffs.append("GP102 (0x13/0x02) resolved to no profile")
    else:
        if gp102.arch != 0x13:
            diffs.append(f"GP102 arch: expected 0x13, got {gp102.arch:#04x}")
        if gp102.impl_id != 0x02:
            diffs.append(f"GP102 impl_id: expected 0x02, got {gp102.impl_id:#04x}")
        if int(gp102.mmu_version) != 2:
            diffs.append(f"GP102 mmu_version: expected 2, got {gp102.mmu_version}")
        if gp102.hal_index != 0x1e:
            diffs.append(f"GP102 hal_index: expected 0x1e, got {gp102.hal_index:#04x}")

    return {
        "name": "gm204_gp102_profile_selection",
        "passed": not diffs,
        "diffs": diffs,
    }
```

The expected `hal_index` values come from the `ORIGINAL_MAXWELL_PASCAL_PROFILES` table at `src/nvidia/src/gpu/legacy_hal_original.rs:94-104`: GM204 is `(0x1b, 0x12, 0x04, 1, ...)` and GP102 is `(0x1e, 0x13, 0x02, 2, ...)`.

- [ ] **Step 3: Run the oracle to verify it fails**

Run: `python3 tools/oracle_maxwell_pascal.py`
Expected: FAIL — `rust_profile_for_arch_impl` does not exist yet, so the new check cannot resolve any profile.

- [ ] **Step 4: Implement the profile-selection helper**

The Rust source of truth is `profile_for_arch_impl(arch: u8, impl_id: u8) -> Option<&'static ChipProfile>` in `src/nvidia/src/gpu/legacy_hal.rs`. It already exists and is public. Expose the same selection to the oracle the same way the existing `rust_encode_*` helpers mirror the Rust encoders: add a small Rust-side test binary or, simpler, a `#[no_mangle] extern "C"` accessor in the kernel crate that the oracle can call through the existing emulator, mirroring how `check_*` functions already read `nv-kernel.o_binary` slots.

Concretely: add to `src/nvidia/src/gpu/legacy_hal.rs` a `#[cfg(test)]`-independent public helper

```rust
/// Resolve a Maxwell/Pascal chip profile by `(arch, impl_id)`.
///
/// `arch` is the 6-bit `PMC_BOOT_42` architecture number (`0x12` = Maxwell 2,
/// `0x13` = Pascal) and `impl_id` is the implementation number from the same
/// boot register (`0x04` = GM204 / Tesla M10, `0x02` = GP102 / Tesla P40).
pub fn profile_for_arch_impl(arch: u8, impl_id: u8) -> Option<&'static ChipProfile> {
    MAXWELL_PASCAL_PROFILES
        .iter()
        .find(|p| p.arch == arch && p.impl_id == impl_id)
}
```

and mirror it in the oracle as `rust_profile_for_arch_impl(arch, impl_id)` returning a dict with `arch`, `impl_id`, `hal_index`, and `mmu_version`, parsed out of the table by the same rule the existing `rust_encode_*` mirrors use (read the profile rows from the Rust source at `src/nvidia/src/gpu/legacy_hal_original.rs` rather than hardcoding them a second time).

- [ ] **Step 5: Run the oracle to verify it passes**

Run: `python3 tools/oracle_maxwell_pascal.py`
Expected: PASS — the new `gm204_gp102_profile_selection` check passes and the existing 9 checks still pass.

Note: this file's shebang points at a host-specific interpreter. Run it with an explicit interpreter (`python3 tools/oracle_maxwell_pascal.py`) rather than `./tools/oracle_maxwell_pascal.py`, and change the shebang to `#!/usr/bin/env python3` so it is portable to the T620.

- [ ] **Step 6: Run the full validation gate**

Run: `sh tools/validate_all.sh`
Expected: `30/30 PASS`. Any FAIL blocks all later tasks — fix the root cause before proceeding, per the project's 7-step loop.

- [ ] **Step 7: Commit**

```sh
git add src/nvidia/src/gpu/legacy_hal/chip.rs src/nvidia/src/gpu/legacy_hal_original.rs tools/oracle_maxwell_pascal.py
git commit -m "test(oracle): assert GM204/GP102 profile selection matches REA-derived table"
```

---

## Task 4: Write the staged T620 validation protocol

The T620's thermal history makes a naive "run the full parity suite" test actively dangerous: the P40 in slot `02:00.0` already hit a 75 °C stop limit at under half its rated power, and no card has ever reached a thermal plateau. This task produces the protocol document that every subsequent hardware run must follow. It is written *before* any hardware run, not after.

**Files:**
- Create: `docs/T620_VALIDATION.md`

**Interfaces:**
- Consumes: the hardware inventory and thermal findings recorded in the Global Constraints.
- Produces: a written protocol with named stages, per-stage abort thresholds, and a preflight checklist. Later tasks execute it; no hardware run starts without it.

- [ ] **Step 1: Write the protocol document**

Create `docs/T620_VALIDATION.md` containing:

```markdown
# T620 Maxwell/Pascal CUDA Validation Protocol

Target host: `prox` (192.168.111.133), Dell PowerEdge T620.
Driver under test: `nvidia_rs.ko` built from this tree.
Reference: unmodified `nvidia.ko` 580.178.04 with unmodified `libcuda.so.580.178.04`.

## Device selection

| Purpose | BDF | Device | CC | Note |
|---|---|---|---|---|
| Pascal primary | `03:00.0` | Tesla P40 | 6.1 | Use this P40, NOT `02:00.0` |
| Pascal secondary | `02:00.0` | Tesla P40 | 6.1 | Cooling-limited; see abort rules |
| Maxwell primary | `44:00.0` | Tesla M10 die | 5.0 | Leading die of board A |
| Maxwell secondary | `45:00.0` | Tesla M10 die | 5.0 | |

`02:00.0` reached 75 C at 47% of rated power on 2026-10-19. It is not the
primary Pascal target. If a stage requires it, the 75 C abort rule applies
with no exceptions and the run stops.

## Mandatory preflight (every session)

1. `cat /proc/sys/kernel/tainted` — no new oops bit versus the recorded baseline.
2. `ps -eo stat,comm | grep -E '^D.*(nv_open_q|nvidia)'` — must print nothing.
3. `nvidia-smi -L` — all 10 GPUs present, no GPU in a bad state.
4. `ipmitool mc watchdog get` — BMC watchdog running.
5. Record `nvidia-smi --query-gpu=index,pci.bus_id,temperature.gpu,power.draw,memory.used --format=csv`
   as the idle baseline.
6. Confirm the build under test passes `sh tools/validate_all.sh` 30/30 on a quiet tree.

## Abort rules (any one aborts the run)

- Any GPU reaches **75 C**.
- Any GPU's measured temperature slope over the last 60 s exceeds **1 C/min**
  and is still rising (projection reaches 75 C within 15 s).
- A command that opens `/dev/nvidia*` exceeds its timeout.
- A new Xid, AER, or hardware error appears in `dmesg`.
- The driver oopses, or `kernel.panic_on_oops` fires.

On abort: stop the workload, unbind the driver, rebind `nvidia.ko`, confirm
`nvidia-smi` works, and report. Do not retry the same stage.

## Stage ladder (each stage must pass before the next)

| Stage | What runs | Duration | Cards |
|---|---|---|---|
| S0 | Stock-driver CUDA baseline on the target BDF | 60 s | 1 |
| S1 | `nvidia_rs.ko` load + first open + clean unload | n/a | 1 |
| S2 | Arch-parameterized CUDA parity suite, stock vs rust | 300 s | 1 |
| S3 | Repeat S2 on the second card of the same architecture | 300 s | 1 |
| S4 | Repeat S2 on the other architecture | 300 s | 1 |

No combined multi-GPU load stage. The 2026-10-19 combined 10-GPU stage was
already cancelled for thermal reasons and that decision stands.

## Evidence requirements

Each stage records: exact command lines, exit codes, `nvidia-smi` before and
after, `dmesg` Xid/AER delta, per-GPU temperature/power/util telemetry at
1 Hz, and the parity suite's digest. Label each observation `[H]` (replacement
hardware execution) and keep it separate from `[T]` (original driver),
`[A]`/`[D]`/`[E]` (static/emulated) and `[G]` (guest) evidence.
```

- [ ] **Step 2: Commit**

```sh
git add docs/T620_VALIDATION.md
git commit -m "docs: staged Maxwell/Pascal validation protocol for the T620"
```

---

## Task 5: Stage 0 — Establish the stock-driver CUDA baseline on the T620

Before the replacement driver runs anything, the reference must be measured on the same cards, in the same session, with the same workload. This is the `[T]` evidence that every later `[H]` result is compared against. Running the reference and the replacement on the same host, same card, same workload, same thermal conditions is what makes the diff meaningful.

**Files:**
- Create: `reports/t620-2026-12-01/stage0-stock-baseline.json`
- Create: `reports/t620-2026-12-01/stage0-stock-baseline.log`

**Interfaces:**
- Consumes: `tools/cuda_parity_arch.c` and `tools/cuda_sm_selector.py` from Task 1; the protocol from Task 4.
- Produces: a JSON baseline with keys `bdf`, `sm_target`, `checks_passed`, `checks_total`, `digest`, `driver_version`, `cuda_runtime_version`.

- [ ] **Step 1: Confirm access to the T620**

Run: `ssh -o BatchMode=yes -o ConnectTimeout=10 root@192.168.111.133 'hostname; nvidia-smi -L | wc -l'`
Expected: `prox` and `10`.

If this fails with a permission error, the T620 needs an SSH key provisioned from this workstation before any hardware work continues. The keys present locally (`id_ed25519_qnap`, `id_ed25519_r730`, `id_ed25519_xfer`, `id_ed25519_verity`) were all refused by the T620 when tested. Do not attempt to work around this with password authentication; ask the user to authorize a key.

- [ ] **Step 2: Run the preflight**

Run, on the T620:
```sh
cat /proc/sys/kernel/tainted
ps -eo stat,comm | grep -E '^D.*(nv_open_q|nvidia)' || echo "no stuck driver tasks"
ipmitool mc watchdog get
nvidia-smi --query-gpu=index,pci.bus_id,temperature.gpu,power.draw,memory.used --format=csv
```
Expected: no new oops bit, "no stuck driver tasks", watchdog "Started/Running", and an idle baseline for all 10 GPUs.

- [ ] **Step 2a: Determine VFIO availability (decides the safety method for Tasks 6–9)**

Run, on the T620:
```sh
cat /proc/cmdline | tr ' ' '\n' | grep -E 'iommu'
for bdf in 0000:02:00.0 0000:03:00.0 0000:44:00.0 0000:45:00.0; do
  echo "=== $bdf ==="
  ls /sys/bus/pci/devices/$bdf/iommu_group/devices/ 2>/dev/null \
    | sed 's|.*/||' | tr '\n' ' '
  echo
done
```

Interpretation, and it is decisive:

- **Isolated** (each BDF lists only itself): the VFIO guest method works. Proceed with the VFIO path for Tasks 6–9.
- **Not isolated** (the group lists other devices, or `iommu_group` is absent): VFIO cannot be used for these cards.

**Do not** respond to a failed isolation check by falling back to bare-metal bring-up on the T620. That is exactly the failure mode the `geodd03` rules exist to prevent — a driver bug that leaves a GPU un-initializable would then require a power cycle of a machine that is not in a data center, with no BMC hard-reset path verified. Instead, in the non-isolated case:

1. Record the finding in `reports/t620-2026-12-01/vfio-availability.json` with the actual group membership.
2. Report it to the user before any driver load on the T620.
3. Ask the user to choose: (a) attempt IOMMU group isolation via the BIOS/PCIe ACS configuration (the T620's BMC may allow ACS enablement), or (b) confine the risk to a **read-only, non-binding** bring-up that never unloads `nvidia.ko` from the card under test, or (c) develop on `geodd03` and validate the final artifact on the T620 only after the driver is known-good.

Tasks 1–4 and Task 5 (the stock baseline) are unaffected by this and proceed regardless.

- [ ] **Step 3: Install the reference driver state check**

Run: `ssh root@192.168.111.133 'cat /proc/driver/nvidia/version; nvcc --version | tail -2; ls -d /usr/local/cuda*'`
Expected: driver `580.178.04`, and a CUDA toolkit at **12.x**. If the installed toolkit is 13.x, it cannot compile `sm_50`/`sm_61` — stop and report, because this task cannot proceed on that toolkit.

- [ ] **Step 4: Build the arch-matched cubin on the T620**

On the T620, with the 12.x toolkit:
```sh
ptxas --version
```
then compile a cubin for the target architecture of the chosen card. For the P40 at `03:00.0`:
```sh
nvcc -arch=sm_61 -cubin -o /tmp/t620_sm61.cubin <workload>.cu
```
For the M10 at `44:00.0`:
```sh
nvcc -arch=sm_50 -cubin -o /tmp/t620_sm50.cubin <workload>.cu
```
If `nvcc` reports the deprecated-target warning, that is expected and acceptable on 12.x — record it in the log, do not suppress it silently.

- [ ] **Step 5: Run the stock baseline with a timeout**

Run, on the T620, in the foreground with a bounded timeout:
```sh
timeout 300 ./cuda-parity-arch /tmp/t620_sm61.cubin 0000:03:00.0 sm_61
```
Expected: exit 0 and a digest line. A timeout is a stop signal, not a retry.

- [ ] **Step 6: Record the baseline**

Write `reports/t620-2026-12-01/stage0-stock-baseline.json` containing the keys listed in the Interfaces block, plus the observed `nvidia-smi` before and after and the `dmesg` Xid/AER delta. Label it `[T]`.

- [ ] **Step 7: Commit**

```sh
git add reports/t620-2026-12-01/
git commit -m "test(t620): stage 0 stock-driver CUDA baseline on P40 sm_61"
```

---

## Task 6: Stage 1 — Bring `nvidia_rs.ko` up on Maxwell silicon, one card at a time

This is the first time the Maxwell pre-GSP path touches real hardware. The oracles proved the encoding; only silicon proves the sequence. Each bring-up level must match the original driver, and the GPU must be returned to `nvidia.ko` cleanly after each level.

**Files:**
- Create: `reports/t620-2026-12-01/stage1-<bdf>-level<N>.json`
- Create: `reports/t620-2026-12-01/stage1-<bdf>.log`

**Interfaces:**
- Consumes: Task 3's profile verification; Task 4's protocol.
- Produces: per-level result JSON with keys `bdf`, `level`, `status`, `bringup_notes` (the `NOTE_LEGACY_*` values), `clean_unbind` (bool), `stock_baseline_passed_before` (bool), `stock_baseline_passed_after` (bool).

- [ ] **Step 1: Write the failing bring-up check**

The driver emits `NOTE_LEGACY_*` markers through `nv_rs_bringup_note`. The four constants live at `src/nvidia/kernel/adapter_start.rs:1585-1588`:

```rust
const NOTE_LEGACY_CHIP: u32 = 0x4c47_0001;
const NOTE_LEGACY_STAGE: u32 = 0x4c47_0002;
const NOTE_LEGACY_ACR: u32 = 0x4c47_0003;
const NOTE_LEGACY_FECS_SZ: u32 = 0x4c47_0004;
```

and are emitted from `boot_maxwell_pascal_pre_gsp` as: `NOTE_LEGACY_CHIP` (with `profile.hal_index`), `NOTE_LEGACY_STAGE` 1, `NOTE_LEGACY_ACR` (with the ACR falcon base, or 0 when ACR is unsupported), `NOTE_LEGACY_FECS_SZ` (with the discovered context size), `NOTE_LEGACY_STAGE` 2, then `NOTE_LEGACY_STAGE` 3 when the runtime is activated.

Extend `tools/oracle_maxwell_pascal.py` with a check that decodes a note stream and asserts the expected sequence per level. Following that file's existing convention (`check_*` functions returning `{"name", "passed", "diffs"}`, registered in `run_checks()`):

```python
NOTE_NAMES = {
    0x4C47_0001: "legacy_chip",
    0x4C47_0002: "legacy_stage",
    0x4C47_0003: "legacy_acr",
    0x4C47_0004: "legacy_fecs_sz",
}

# Expected note-name sequence per bring-up level, for a Maxwell or Pascal card.
EXPECTED_LEGACY_NOTES = {
    1: ["legacy_chip", "legacy_stage"],
    2: ["legacy_chip", "legacy_stage", "legacy_acr", "legacy_stage"],
    3: ["legacy_chip", "legacy_stage", "legacy_acr", "legacy_fecs_sz", "legacy_stage"],
}


def parse_notes(raw: bytes) -> list[str]:
    """Decode a bring-up note stream into note names.

    The note stream is a sequence of (u32 code, u32 value) pairs as emitted by
    nv_rs_bringup_note. Unknown codes are rendered as "unknown_<code>" so a
    missing or extra note is visible rather than silently dropped.
    """
    names: list[str] = []
    for offset in range(0, len(raw) - 7, 8):
        code = struct.unpack_from("<I", raw, offset)[0]
        names.append(NOTE_NAMES.get(code, f"unknown_{code:#x}"))
    return names


def check_legacy_note_sequence() -> dict:
    """The Maxwell/Pascal bring-up must report its notes in the documented order."""
    diffs: list[str] = []
    for level, expected in EXPECTED_LEGACY_NOTES.items():
        observed = parse_notes(SAMPLE_NOTE_STREAMS[level])
        if observed != expected:
            diffs.append(
                f"level {level}: expected {expected}, got {observed}"
            )
    return {
        "name": "legacy_note_sequence",
        "passed": not diffs,
        "diffs": diffs,
    }
```

- [ ] **Step 2: Run the oracle to verify it fails**

Run: `python3 tools/oracle_maxwell_pascal.py`
Expected: FAIL — `parse_notes`, `EXPECTED_LEGACY_NOTES`, and `SAMPLE_NOTE_STREAMS` do not exist yet.

- [ ] **Step 3: Implement the note parser and the expected sequences**

Implement `parse_notes()` as above and add `SAMPLE_NOTE_STREAMS` — one byte-string per level, built by packing the `NOTE_LEGACY_*` code/value pairs that `boot_maxwell_pascal_pre_gsp` emits at that level. Build them with `struct.pack("<II", code, value)` so the sample matches the driver's actual emission rather than a hand-written approximation.

- [ ] **Step 4: Run the oracle to verify it passes**

Run: `python3 tools/oracle_maxwell_pascal.py`
Expected: PASS, including the new `legacy_note_sequence` check and the existing 9 checks.

- [ ] **Step 5: Run the bring-up on the M10 at `44:00.0`, level 1**

`tools/post_reboot.sh --first-open` hardcodes the label `b3-$STAMP` (line 72), which is the `geodd03` V100 BDF. Change the label to derive from the card under test before running on the T620:

```sh
--label "$(basename "$(dirname "$BDF")")-$STAMP" --bringup "${BRINGUP:-2}"
```

or simply `--label "t620-$(echo "$BDF" | tr ':' '-')-$STAMP"`, so the evidence files are distinguishable per card.

Then, on the T620, following the protocol:
1. Preflight (all six checks).
2. Stock CUDA baseline on `44:00.0` with the sm_50 cubin — must pass **before** touching the replacement driver.
3. Bind the card away from `nvidia.ko` and load `nvidia_rs.ko`.
4. `BRINGUP=1 sh tools/post_reboot.sh --first-open` — the standing approval covers level 1 on the designated card. Run it in the foreground with a timeout.
5. Read the bring-up notes and check them against `EXPECTED_LEGACY_NOTES[1]`.
6. Unload the module, rebind `nvidia.ko`.
7. Stock CUDA baseline again — must still pass **after**. This is the rollback proof.

If the level-1 status is non-zero, or the notes do not match, or the post-unload baseline fails: stop, report the divergence, and go to Task 7 to REA the original driver's Maxwell first-open before changing any code.

- [ ] **Step 6: Repeat for level 2 and level 3**

Same sequence, same gates, raising `BRINGUP` one level at a time. Each level must pass its own preflight, note-sequence check, and post-unload baseline before the next level runs.

- [ ] **Step 7: Repeat the whole ladder on the P40 at `03:00.0`**

The Pascal path has a different MMU version (v2 vs v1), a different ACR plan (`_nv016888rm` SEC2 vs GM20X PMU), and a `0xb069` fault-IRQ replay that Maxwell does not have. It must be validated separately, not assumed from the Maxwell result.

- [ ] **Step 8: Record and commit**

Write the per-level JSON and logs under `reports/t620-2026-12-01/`, label everything `[H]`, and commit:

```sh
git add reports/t620-2026-12-01/
git commit -m "test(t620): stage 1 Maxwell and Pascal pre-GSP bring-up levels on real silicon"
```

---

## Task 7: Stage 2 — Close the Maxwell/Pascal bring-up gaps the hardware exposes

Task 6 will find divergences — that is the purpose of running it. This task is where those divergences get fixed, and it is deliberately constrained: the project's own 7-step loop forbids "guess → try → watch it break → patch symptom".

**Files:**
- Modify: `src/nvidia/src/gpu/legacy_hal/pre_gsp_boot.rs`
- Modify: `src/nvidia/kernel/adapter_start.rs`
- Modify: `tools/oracle_maxwell_pascal.py`
- Create: `reports/t620-2026-12-01/stage2-divergences.md`

**Interfaces:**
- Consumes: the divergences recorded by Task 6.
- Produces: for each divergence, a driver fix, a matching oracle case, and a re-run of the failing stage.

- [ ] **Step 1: Document the divergence before fixing it**

For each failing level on the T620, append an entry to `reports/t620-2026-12-01/stage2-divergences.md` recording: the level, the BDF, the expected status/notes from the oracle, the observed status/notes, and the exact hardware register values read at the divergence point. Label it `[H]`.

- [ ] **Step 2: REA the original driver's corresponding function**

For each divergence, use the REA MCP tools against the closed driver to establish the exact algorithm: `procedure_pseudo_code` for control flow and status ordering, `procedure_assembly` and `inspect_with_objdump` for immediate values and bitmasks, `procedure_callees`/`procedure_callers` for HAL dispatch, and `trace_native_values` for register values through the call. Do not guess struct layouts, field offsets, bitfields, status codes, error ordering, or hardware register sequences.

The relevant closed-driver functions for Maxwell/Pascal first open are the ACR bootstrap (`_nv016915rm` GM10X, `_nv016827rm` GM20X, `_nv016828rm` GP100, `_nv016888rm` GP102–GP108 SEC2), the PMU PRI engine reset (`_nv052252rm`), the Maxwell MMU v1 setup (`_nv040761rm`/`_nv040765rm`/`_nv040780rm`), the Pascal MMU v2 setup and `0xb069` fault IRQ (`_nv040696rm`), and the FECS golden-context size discovery (`_nv033729rm` on GM107).

- [ ] **Step 3: Implement the fix**

Apply the REA-derived algorithm to `src/nvidia/src/gpu/legacy_hal/pre_gsp_boot.rs` and `src/nvidia/kernel/adapter_start.rs`. Match the original exactly: same register sequence, same ordering, same error handling.

- [ ] **Step 4: Add an offline oracle case for the fix**

Extend `tools/oracle_maxwell_pascal.py` so the specific divergence is caught without hardware. The oracle must fail against the pre-fix code and pass against the post-fix code — verify this by stashing the fix and re-running.

- [ ] **Step 5: Run the full validation gate**

Run: `sh tools/validate_all.sh`
Expected: `30/30 PASS`. This is the gate that must pass before any hardware run — per the project's rules, a dirty tree never touches hardware.

- [ ] **Step 6: Re-run the failing stage on the T620**

Re-run only the specific stage that failed, with the full preflight and the post-unload stock baseline. Record the new result as `[H]` and append it to `stage2-divergences.md`.

- [ ] **Step 7: Commit**

```sh
git add src/nvidia/src/gpu/legacy_hal/pre_gsp_boot.rs src/nvidia/kernel/adapter_start.rs tools/oracle_maxwell_pascal.py reports/t620-2026-12-01/
git commit -m "fix(legacy): REA-derived Maxwell/Pascal first-open corrections from T620 hardware"
```

---

## Task 8: Stage 2/3 — Full CUDA parity on the T620

Now that the driver survives first open on both architectures, run the actual CUDA workloads and compare against the Stage 0 baseline. This is the deliverable: unmodified CUDA running on Maxwell/Pascal silicon through the replacement driver.

**Files:**
- Create: `reports/t620-2026-12-01/stage2-parity-<arch>.json`
- Create: `reports/t620-2026-12-01/stage2-parity-<arch>.log`

**Interfaces:**
- Consumes: Task 1's harness; Task 5's baseline; Task 6's bring-up.
- Produces: per-architecture parity JSON with keys `arch` (`maxwell`|`pascal`), `bdf`, `sm_target`, `checks_passed`, `checks_total`, `digest`, `baseline_digest`, `digest_match` (bool), `clean_unload` (bool).

- [ ] **Step 1: Run the Maxwell parity suite**

On the T620, with `nvidia_rs.ko` bound to `44:00.0`:
```sh
timeout 300 env CUDA_PARITY_SM_TARGET=sm_50 ./cuda-parity-arch /tmp/t620_sm50.cubin 0000:44:00.0 sm_50
```
Expected: exit 0, all checks passed, and a digest.

- [ ] **Step 2: Compare against the Stage 0 baseline**

The digest from the stock-driver run on the same card with the same cubin must match. A digest mismatch is a real parity failure — investigate it with REA before proceeding, exactly as a kernel-level divergence would be.

- [ ] **Step 3: Run the Pascal parity suite**

Same, on `03:00.0` with the sm_61 cubin.

- [ ] **Step 4: Run the arch-parameterized stress workloads**

Run `tools/cuda_dynamic_scale_stress.c`, `tools/cuda_mt_stress_parity.c`, and `tools/cuda_soak_fault_lifecycle_test.c` with the arch-matched target. These are the workloads that exercise the multi-context, multi-thread, and fault-recovery paths that the T620's smaller memory (8 GiB per M10 die vs 32 GiB per V100) will stress differently. Scale their buffer counts down for an 8 GiB M10 die.

- [ ] **Step 5: Verify clean teardown**

Confirm `rmmod` returns cleanly, `nvidia.ko` rebinds, and the stock CUDA baseline still passes on both cards afterwards. `clean_unload: true` is a required result, matching the V100 campaigns.

- [ ] **Step 6: Record and commit**

```sh
git add reports/t620-2026-12-01/
git commit -m "test(t620): CUDA parity suite passes on Maxwell sm_50 and Pascal sm_61 silicon"
```

---

## Task 9: Extend coverage to the remaining 8 GPUs

The T620 has 10 GPUs but only 4 have been exercised. Multi-GPU coverage requires the per-card isolation that the VFIO methodology provides, and the thermal budget requires one card at a time.

**Files:**
- Create: `reports/t620-2026-12-01/stage4-coverage-matrix.json`

**Interfaces:**
- Consumes: Task 8's passing parity result.
- Produces: a coverage matrix with one row per BDF: `bdf`, `device`, `sm_target`, `parity_passed`, `clean_unload`, `notes`.

- [ ] **Step 1: Enumerate all 10 devices with their SM targets**

Run: `python3 tools/cuda_sm_selector.py --collect`
Expected: 10 entries, with `03:00.0` → `sm_61`, `02:00.0` → `sm_61`, and the eight M10 dies → `sm_50`.

- [ ] **Step 2: Run each remaining card through the Stage 2 ladder**

One card at a time, each with its own preflight and its own post-unload baseline. Respect the abort rules. The M10 dies on board B (`4C:00.0`–`4F:00.0`) ran 13–15 °C hotter than their board-mates on 2026-10-19 — those four are the thermal risk, and `4D:00.0` (die 8) reached 71 °C still rising. Run them last, one at a time, with the shortest duration that still produces a meaningful check count.

- [ ] **Step 3: Record the coverage matrix**

Write `reports/t620-2026-12-01/stage4-coverage-matrix.json`.

- [ ] **Step 4: Commit**

```sh
git add reports/t620-2026-12-01/
git commit -m "test(t620): per-card CUDA parity coverage across all 10 GPUs"
```

---

## Task 10: Update project documentation and the handoff

**Files:**
- Modify: `README.md`
- Modify: `docs/PARITY_AND_UNLOCKS.md`
- Modify: `HANDOFF.md`
- Create: `docs/superpowers/plans/2026-12-01-maxwell-pascal-cuda-on-t620-results.md`

**Interfaces:**
- Consumes: every result from Tasks 5–9.
- Produces: updated project documentation reflecting Maxwell/Pascal physical-silicon verification.

- [ ] **Step 1: Update the supported-GPU table**

In `README.md`, change the Maxwell & Pascal row of the "Supported GPUs (At a Glance)" table from "Native Rust HALs implemented & Unicorn-verified offline *(awaiting physical silicon test)*" to reflect the verified T620 result. In `docs/PARITY_AND_UNLOCKS.md`, update the Maxwell 2 (`0x12`) and Pascal (`0x13`) rows similarly.

- [ ] **Step 2: Update the known-limitations section**

In `README.md`, the "Non-Volta & Display-Attached Silicon" limitation must be rewritten to state precisely what was verified on the T620 and what remains unverified (Turing–Blackwell GSP-RM and display-attached silicon still have no physical silicon coverage).

- [ ] **Step 3: Write the results document**

Create `docs/superpowers/plans/2026-12-01-maxwell-pascal-cuda-on-t620-results.md` recording: the exact driver build and SHA-256, the exact toolkit and driver versions, per-card parity digests, the divergences found and their fixes, the thermal observations, and the commands to reproduce each stage.

- [ ] **Step 4: Update the handoff**

Update `HANDOFF.md` section 0 with the new milestone, following the existing format. Keep the "Latest status" heading and the evidence-label discipline.

- [ ] **Step 5: Commit**

```sh
git add README.md docs/PARITY_AND_UNLOCKS.md HANDOFF.md docs/superpowers/plans/
git commit -m "docs: Maxwell/Pascal physical silicon verification on the T620"
```

---

## Verification Summary

How to confirm this plan's work actually landed. Every line must be checkable from recorded evidence, not from assertion.

| Claim | Check |
|---|---|
| The parity harness can target non-Volta silicon | `CUDA_PARITY_SM_TARGET=sm_50 ./cuda-parity-arch <cubin> <bdf> sm_50` loads a cubin on an sm_50 device and reports a digest |
| The driver loads on Maxwell silicon | Stage 1 level 1–3 on `44:00.0` returns status 0 and the expected `NOTE_LEGACY_*` sequence |
| The driver loads on Pascal silicon | Stage 1 level 1–3 on `03:00.0` returns status 0 and the expected `NOTE_LEGACY_*` sequence |
| CUDA parity holds on Maxwell | `digest_match: true` for the M10 runs against the stock baseline |
| CUDA parity holds on Pascal | `digest_match: true` for the P40 runs against the stock baseline |
| The driver leaves hardware clean | `clean_unload: true` on every stage, and the stock baseline passes after every unload |
| The reference driver was measured, not assumed | `stage0-stock-baseline.json` exists with a digest from the same session |
| The whole tree still validates | `sh tools/validate_all.sh` reports `30/30 PASS` |
| The hardware was not damaged | Zero new Xid/AER events in `dmesg` across every stage, relative to the pre-flight baseline |

---

## Explicitly Out of Scope

- **The `geodd03` V100 machine.** Its 8× V100 are already verified; this plan does not touch them.
- **Multi-GPU combined load on the T620.** Cancelled on 2026-10-19 for thermal reasons; that decision stands.
- **Driver branch upgrades.** R580 is the last branch supporting Maxwell/Pascal. No upgrade on either machine.
- **CUDA 13.x.** It cannot target these architectures.
- **Turing, Ampere, Ada, Blackwell, Rubin silicon.** Still offline-verified only; the T620 has none of them.
- **Display-attached silicon.** The T620's M10 and P40 are datacenter cards with no display output; display/KMS remains unverified on physical silicon.
- **The thermal remediation itself.** The cooling adequacy question (duct geometry, fan topology, PSU rating) is a separate investigation with a separate deliverable. This plan works within the current cooling and adapts its test duration to it.
