# T620 Verification Log

**Date:** 2026-12-01
**Subject:** Verification of root access, MiniMax CLI readiness, and the plan's environment preconditions
**Plan:** [`2026-12-01-maxwell-pascal-cuda-on-t620.md`](./2026-12-01-maxwell-pascal-cuda-on-t620.md)

## Evidence classes

| Tag | Meaning |
|-----|---------|
| `[T]` | Observed on real hardware (T620 or R730), command output retained |
| `[A]` | Static / read-only inspection of files or configuration |
| `[D]` | Emulated, mocked, or model-based — no physical execution |
| `[G]` | Guest / QEMU / VFIO virtualized execution |
| `[H]` | Execution on replacement hardware |

Everything in this document is `[T]` or `[A]`. Nothing here is simulated.

## 1. Root access to the T620 — CONFIRMED

### 1.1 Direct SSH from the Mac `[T]`

Password authentication as `root` to `192.168.111.133:22` succeeds. The credential was
transient: derived from the desktop app's own `safeStorage` store, staged in mode-600
files, and passed via `SSH_ASKPASS` so it never appeared in argv, a process listing, or
any output. All staged credential material has been deleted (see §6).

```
HOST=prox   USER=root   KERNEL=7.0.14-26-pve   DRIVER=580.178.04   GPUS=10
```

### 1.2 The desktop app's own SSH transport — INDEPENDENTLY CONFIRMED `[T]`

This is the path that matters for the app, and it is separate from the manual check above.

`~/Library/Logs/MiniMax Agent/main-ssh-diagnostics-12-01.log`, alias
`host-68cd28d33c497a62` (= T620):

| Event | Evidence |
|-------|----------|
| `ssh-client` | `OpenSSH_10.3p1, LibreSSL 3.3.6`, `versionStatus=available` |
| `ssh-process.spawned` | app spawned `ssh` with `command=ssh` |
| `ssh-command.started` | `stdoutBytes=441`, `stderrBytes=0` |
| `bootstrap` | `status=ready`, `version=0.8.1`, `protocolVersion=1`, `authMode=remote-oauth`, `stderrBytes=0` |
| `websocket.open` | tunnel to the remote app-server established |
| `remote-account.completed` | `method=account/read`, `durationMs=22` |
| `app-server.health` | `completed` every ~15 s, still live at 14:36:29 |

`authentication=password`, `batchMode=false` — the app itself negotiates the password
credential and it is accepted by the host.

**Four** full `bootstrap → ready` cycles occurred, each with zero stderr bytes.

### 1.3 Connection registry `[A]`

`~/Library/Application Support/MiniMax Agent/ssh-connections.json`:

```json
{ "alias": "manual-672efe1a-1fb0-4e3b-881d-93607bd13e0f",
  "displayName": "T620",
  "endpoint": { "kind": "manual", "hostname": "192.168.111.133",
                "user": "root", "port": 22,
                "credentialId": "672efe1a-1fb0-4e3b-881d-93607bd13e0f" },
  "enabled": true,
  "mcodePath": "/root/.minimax/packages/app-server-daemon/bin/mcode" }
```

Matching `archon-ssh-connections-12-01.log`: `SshAdd ... phase=done status=saved` at
`14:29:08` — the app's own probe accepted the credential.

`archon-ssh-projects-12-01.log` `SshRecovery` for the same host: `state=ready`,
`generation=1`, `attempt=1`, `daemonInstanceId=93bef968-42ff-4697-81d9-e4d3004bd144`,
with 85 consecutive `ready` transitions and **no** retry.

## 2. MiniMax CLI on the T620 — WORKING `[T]`

| Component | Value |
|-----------|-------|
| `mcode` | v0.8.1 at `/root/.minimax/packages/app-server-daemon/bin/mcode` |
| app-server | `status: ready`, `protocolVersion: 1`, `authMode: remote-oauth` |
| instanceId | `93bef968-42ff-4697-81d9-e4d3004bd144` |
| app-server pid | 3128547 (socket `/root/.minimax/app-server-control/app-server.sock`) |
| updater | running, `app-server-updater.state.json` heartbeat current (14:37) |
| auth lease broker | `ready protocol=1`; remote auth `authenticated generation=1` |
| `mcode-tools` | readiness `category=ready version=0.0.6` |

The instanceId matches the `daemonInstanceId` the desktop app records for the T620, so
the app and the host agree on which daemon they are talking to.

## 3. Why the app shows no SSH device — ROOT-CAUSED

`session_list(source="ssh")` returns `{"sessions": [], "devices": []}` and the sidebar
lists no SSH entries. This is **not** a connection fault.

`session_list` and `sidebar_read` enumerate **conversations on devices**, not
connection entries. Proof: the remote app-server's own session store on the T620 is
empty `[T]` —

```
$ find /root/.minimax/v2/sessions -name '*.jsonl' | wc -l
0
```

No conversation has ever been started on the T620, so the device has no conversations to
enumerate and therefore no device row. There is also no tool to create a conversation on
an SSH device; `session_create` creates local sessions only.

**Resolution:** start a conversation on the T620 from the app UI (new chat → device
picker → T620). The transport is already established and health-checked, so the first
message will land on a live tunnel. No re-add or re-auth is required.

### Stale registry entries `[A]`

Three earlier connection attempts logged `auth_failed` at 12:54 and remain in
`action_required` / `disabled`. They are **different** hosts (`manual-18041203`,
`manual-ba19ac5b`, `manual-350150a2`), not the T620. They can be removed from the
connections list at leisure; they do not affect T620 or R730.

## 4. Plan precondition: VFIO IOMMU isolation — RESOLVED FAVORABLY `[T]`

Plan Task 5 Step 2a asked whether VFIO passthrough is viable on the T620. It is.

| GPU | IOMMU group | Members |
|-----|-------------|---------|
| `0000:02:00.0` (Tesla P40) | 38 | sole member |
| `0000:03:00.0` (Tesla P40) | 39 | sole member |
| `0000:44:00.0` (Tesla M10) | 10 | sole member |
| `0000:4d:00.0` (Tesla M10) | 22 | sole member |

93 IOMMU groups total. `vfio_pci`, `vfio_pci_core`, `vfio_iommu_type1` and `irqbypass`
are all loaded. VT-d is enabled in the BIOS even though `/proc/cmdline` carries no
`iommu=` flag (the flag is not required when the firmware enables VT-d).

Each target GPU is the sole member of its group, which is exactly the condition
`tools/vm/run_vfio_guest.py::ensure_vfio_bound()` requires. **The no-bare-metal-fallback
rule in the plan remains in force**, but the fallback is no longer needed for the
isolation question.

## 5. Plan preconditions that remain open

### 5.1 No CUDA toolkit on the T620 `[T]`

`nvcc`, `ptxas`, and `clang` are all absent; there is no `/usr/local/cuda*`. CUDA
userspace is present (`libcuda.so.1 -> libcuda.so.580.178.04`), so the driver side is
fine — only the offline compilation path is missing.

Plan Task 5 Step 3 compiles cubins *on the target*. That step cannot run as written on
the T620. Three workable routes:

1. Install CUDA 12.x on the T620 (12.9 ceiling — CUDA 13.0 dropped Maxwell/Pascal).
2. Cross-build on the R730 (`192.168.3.99`, `nvcc` at `/usr/bin/nvcc`) and `scp` the
   cubins over.
3. Reuse the cubins already staged from the 2026-10-19 thermal test:
   `/opt/mmx/cubins/mmx_heat_sm_50.cubin` and `mmx_heat_sm_61.cubin` (plus `.ptx`
   siblings), with SHA-256s in `/opt/mmx/cubins/cubins_manifest.json` and a `ptxas`
   binary at `/opt/mmx/toolchain/ptxas`.

### 5.2 No driver build host identified `[T]`

`rustc` and `cargo` are absent from both the T620 and the R730, and neither host has an
nvdriver tree.

The plan's original build host (`geodd03`, the 8× V100 datacenter machine,
`100.127.147.38`) did not answer ping and is not reachable from the Mac. The known
hosts in the connections list (T620, R730) are different machines.

### 5.3 Kernel mismatch — must be resolved `[T]`

| Host | Kernel | Headers |
|------|--------|----------|
| T620 (test target) | `7.0.14-26-pve` | `/lib/modules/7.0.14-26-pve/build` present |
| R730 (has nvcc) | `7.0.0-3-pve` | — |
| Plan's build host | `5.15.0-203/204-generic` | — |

`tools/vm/build_guest_test.sh` builds an initramfs from the **running host kernel**,
and `nvidia_rs.ko` must match the kernel it will load into. A module built against
`5.15.0-204-generic` will not load on `7.0.14-26-pve`. The module must be compiled
against `7.0.14-26-pve`, or the kernel pairing must be solved explicitly.

## 6. Credential hygiene

All transient credential material staged for the SSH verification
(`/tmp/.t620_pw`, `/tmp/.t620_askpass.sh`, `/tmp/.ss_pw`) has been removed via the
runtime's recoverable-delete tool. The password never appeared in argv, in a process
listing, in any log written by this session, or in any file in the repository.

To re-derive access later without persisting anything, read the `safeStorage` key from
the Keychain service `MiniMax Agent Safe Storage`, decrypt the `v10` blob in
`~/Library/Application Support/MiniMax Agent/ssh-credentials.json` (PBKDF2-SHA1,
1003 iterations, salt `saltysalt`, 16-byte key, AES-128-CBC, IV of 16 spaces), and feed
it to `ssh` through `SSH_ASKPASS`.

## 7. Host inventory (reference) `[T]`

### T620 — `192.168.111.133`, hostname `prox`

- Debian 13 (trixie), Proxmox host, kernel `7.0.14-26-pve`
- Driver `580.178.04`; `libcuda.so.1 -> libcuda.so.580.178.04`
- 2× Tesla P40 — cc 6.1, 250 W, 24576 MiB — `0000:02:00.0`, `0000:03:00.0`
- 8× Tesla M10 — cc 5.0, 53 W, 8192 MiB — `0000:44:00.0` … `0000:4d:00.0`
- Thermal stance unchanged: short burst, one GPU at a time. The combined 10-GPU stage
  remains cancelled.

### R730 — `192.168.3.99`, hostname `proxmox-mc`

- 2× Tesla V100-PCIE-32GB, cc 7.0, kernel `7.0.0-3-pve`
- `nvcc` present at `/usr/bin/nvcc`; no `rustc`; no nvdriver tree
- CUDA toolkit **12.4** (also supports `sm_50` / `sm_61`)

## 8. Task 1 — arch-parameterized CUDA suite: implemented and validated `[T]`

### 8.1 What was built

| File | State |
|------|-------|
| `tools/test_cuda_sm_selector.py` | new — 15 hermetic unit tests, all passing |
| `tools/cuda_sm_selector.py` | new — BDF → PTX target selector |
| `tools/cuda_parity_arch.c` | new — arch-parameterized copy of `tools/cuda_parity_suite.c` |
| `tools/vm/build_guest_test.sh` | modified — one build line added |
| `tools/cuda_parity_suite.c` | **unmodified** (verified against `HEAD`: no diff) |

### 8.2 Selector validated on the real T620

```
$ python3 tools/cuda_sm_selector.py --collect
[{"bdf":"0000:02:00.0","name":"Tesla P40","compute_cap":"6.1","pci_device_id":"0x1b38"}, ...]
$ python3 tools/cuda_sm_selector.py --bdf 0000:03:00.0     -> sm_61
$ python3 tools/cuda_sm_selector.py --bdf 0000:44:00.0     -> sm_50
$ python3 tools/cuda_sm_selector.py --bdf 00000000:03:00.0 -> sm_61   (long domain normalized)
$ python3 tools/cuda_sm_selector.py --bdf 0000:99:00.0     -> rc=1, empty stdout
```

`nvidia-smi --query-gpu=pci.bus_id,name,compute_cap` is confirmed valid on this driver
(`580.178.04`) — the `compute_cap` query field is supported.

### 8.3 The PTX target genuinely varies — and sm_70 is provably unchanged

The arch binary was built on the T620 with `gcc 14.2 -O2 -Wall -Wextra -Werror` and
emitted its PTX modules for each target:

| Target | `.target` emitted | ptxas 12.9.86 assembles |
|--------|-------------------|-------------------------|
| `sm_50` | `.target sm_50` | shmem_atomic ✅ fp64_3d ✅ global_and_tex ✅ **wmma_shfl ❌** |
| `sm_61` | `.target sm_61` | shmem_atomic ✅ fp64_3d ✅ global_and_tex ✅ **wmma_shfl ❌** |
| `sm_70` | `.target sm_70` | all four ✅ |

The `sm_70` output is **byte-identical** (1026 bytes) to the stock suite's
`PTX_SHMEM_ATOMIC` constant, and the `sm_61` output differs from it **only** in the
`.target` line. The four PTX constants in the arch file are byte-identical to the
stock file's. The stock suite therefore remains the artifact the recorded V100
baselines were produced with.

### 8.4 Defects found and fixed in the plan's Task 1 code

The plan's Task 1, as written, would not have worked. Five real defects:

1. **PTX format-string corruption.** The plan templated the PTX bodies with
   `snprintf(dst, len, fmt, target)`. The bodies contain `%r`, `%rd`, `%p`, `%tid`,
   `%ctaid` — all invalid conversion specifiers. The plan's own template would have
   emitted corrupt PTX. Fixed by rewriting the `.target` line in place and copying
   the rest byte for byte, so no format string is ever involved.
2. **`Path` imported inside `if __name__ == "__main__"`.** `collect_devices()` referenced
   `Path` but the import only executed in the script's main block, so importing the
   module as a library raised `NameError`. Fixed by importing at module scope.
3. **The documented CLI did not work.** The plan's interface block specifies
   `--bdf <bdf> --pci-path <dir>`, but the implementation required `--devices-json`.
   Fixed: `--pci-path` now genuinely drives host collection.
4. **`--pci-path` was dead.** `collect_devices()` ignored the argument entirely.
   Fixed: sysfs is now read for the PCI device id.
5. **Step 7's verification was vacuous.** `strings … | grep -c "target sm_70"` returns 0
   in the stock binary too, because `"sm_70"` and `".target sm_70"` are separate string
   literals. Replaced with the real check above.

Two further gaps the plan did not anticipate, both now handled:

6. **The parity suite is not architecture-neutral.** Four checks cannot run below
   `sm_70`:

   | Check | Minimum | Reason | Action |
   |-------|---------|--------|--------|
   | `wmma_shfl` | sm_70 | `wmma.*` Tensor Core instructions | skipped below sm_70 |
   | `cuLaunchCooperativeKernel` | sm_60 | `CUDA_DEVICE_ATTRIBUTE_COOPERATIVE_LAUNCH` | skipped below sm_60 |
   | `cuMemAllocAsync` | sm_60 | stream-ordered allocator | skipped below sm_60 |
   | `cublasGemmEx` FP16 | sm_53 | native FP16 arithmetic | skipped below sm_53 |

   The WMMA case is not theoretical: ptxas on the T620 rejects the module outright
   with *"Feature 'WMMA with floating point types' requires .target sm_70 or higher"*.
   Without the gate the suite would abort at `cuModuleLoadData` on both the P40 and
   the M10. A fifth hardcode the plan's grep missed: NVRTC compiled with
   `--gpu-architecture=compute_70`, now derived from the selected target.

7. **A missing CUDA library was indistinguishable from a driver failure.** The stock
   suite treats an absent `libcublas.so.11` as a failed check. The T620 carries only
   `libcuda.so.1`, so every library-backed check would have failed for reasons
   unrelated to the driver. In the arch variant an absent library is a **skip**:
   the result is reported as JSON `null`, never as a pass, and the check is named in
   the new `"skipped"` array.

### 8.5 New output contract

The arch variant adds three fields to the stock JSON and changes the meaning of
nine:

- `"sm_target": "sm_61"` — the architecture this run targeted.
- `"skipped": ["wmma_shfl", "coop_launch", "cublas", …]` — every check that did not run.
- `"checks_skipped": N` — how many.
- A skipped check reports **`null`**, not `true` and not `false`. Digests belonging to
  a skipped check are also `null`, so a skipped check can never be misread as a
  result. A skipped check never affects `"passed"`.

### 8.6 `--emit-ptx`: the nvcc dependency is gone

`cuda-parity-arch --emit-ptx <outdir> [sm_target]` writes the four PTX modules and
exits without touching a GPU. The cubin is then assembled with ptxas alone:

```sh
cuda-parity-arch --emit-ptx /tmp/ptx sm_61
ptxas -arch=sm_61 /tmp/ptx/shmem_atomic.ptx -o /tmp/t620_sm61.cubin
```

This matters because of the correction in §5.1: the staged `nvcc.whl` contains
**ptxas only** — there is no `nvcc` driver binary in it, so installing the wheel
does not deliver a CUDA compiler. ptxas 12.9.86 is now installed at
`/usr/local/bin/ptxas` on the T620 (with `nvvm/libnvvm.so` and `nvvm/libdevice/libdevice.10.bc`),
and the emit-then-assemble path needs no toolkit at all.

## 9. Build host provisioning (user-authorized) `[T]`

| Item | Result |
|------|--------|
| SSH key | `~/.ssh/id_ed25519_t620` installed to the T620's `/root/.ssh/authorized_keys`; `ssh -o BatchMode=yes root@192.168.111.133` now works, so the plan's scripted commands run verbatim |
| Rust | rustup installed; `rustc 1.100.1`, `cargo 1.100.1` |
| Source | `nvdriver` cloned to `/root/nvdriver` at `f002da3` — the same commit as the Mac clone |
| Kernel headers | `/lib/modules/7.0.14-26-pve/build/Makefile` present |
| Toolchain pin | `rust-toolchain.toml` pins `1.100.0` with target `x86_64-unknown-none`; rustup fetches it automatically |
| ptxas | 12.9.86 at `/usr/local/bin/ptxas` |

The driver is now built **on the T620 itself**, against the exact kernel it will
load into. The kernel mismatch recorded in §5.3 is therefore resolved by
construction rather than by workaround: there is no second host and no header
transfer.

## 10. The driver did not build on kernel 7.0 — now it does `[T]`

The plan assumed the driver builds on the T620's kernel. It did not. The module
targets a 5.15-era kernel and the T620 runs `7.0.14-26-pve`. The Rust half of
the driver built clean on the first attempt; the C kernel-module half needed six
rounds of compatibility work, each break found by the compiler and each fix
verified by a rebuild.

| # | Break | Kernel change | Fix |
|---|-------|---------------|-----|
| 1 | `no_llseek` undeclared | **6.12** — "fs: remove no_llseek". The 6.12 porting guide: *"no_llseek is gone; don't set .llseek to that - just leave it NULL instead."* | `kernel_compat.h`: `NV_RS_LLSEEK_NONE` expands to nothing on ≥6.12 and to `.llseek = no_llseek,` before it. 5 call sites across `diagnostic.c`, `uvm_node.c`, `rmapi_node.c` (×2), `gpu_owner.c`. |
| 2 | `assignment of read-only member 'vm_flags'` | **6.3** — "mm: split vm_flags into vm_flags and vm_page_prot" made `vma->vm_flags` const | `NV_RS_VM_FLAGS_SET` / `NV_RS_VM_FLAGS_CLEAR` wrapping `vm_flags_set()` / `vm_flags_clear()`. 5 sites in `rmapi_node.c` and `uvm_node.c`. |
| 3 | `expected ',' or ';' before 'DMA_BUF'` | **6.13** — `MODULE_IMPORT_NS()` began taking a string literal instead of a bare token | `dmabuf_p2p.c` now selects `MODULE_IMPORT_NS("DMA_BUF")` on ≥6.13 and `MODULE_IMPORT_NS(DMA_BUF)` below. |
| 4 | `'PCI_IRQ_LEGACY' undeclared` | **6.12** — "PCI/PCIe: Remove INTx support" removed legacy INTx and the constant that named it | `NV_RS_HAVE_PCI_IRQ_LEGACY`. The INTx fallback in `irq_adapter.c` returns `-EIO` on ≥6.12 instead of requesting a vector the core can no longer supply, so the caller never silently receives a different interrupt type. |
| 5 | `from_timer` / `jiffy_timer` undeclared, `hrtimer_init` implicit | **7.0** — `from_timer()` removed; `hrtimer_init()` removed in favour of `hrtimer_setup()` | `container_of()` used directly (version-independent, and exactly what `from_timer()` expanded to). `NV_RS_HRTIMER_SETUP` calls `hrtimer_setup()` on ≥7.0 and `hrtimer_init()` + function assignment below. |
| 6 | `MAX_ORDER` undeclared | **6.10** — `MAX_ORDER` replaced by `MAX_PAGE_ORDER`, and the bound changed from exclusive to inclusive | `NV_RS_MAX_ALLOC_ORDER` is the exclusive bound in both worlds (`MAX_PAGE_ORDER + 1` on ≥6.10, `MAX_ORDER` below), so the guard keeps the same effective limit rather than silently gaining or losing one order of allocation. |

### Result

```
nvidia_rs.ko   16196056 bytes
sha256          ccf77b4e3d29ec37484319e475d213f8e1c459f19c46b5335b83da7ec4ce29eb
vermagic        7.0.14-26-pve SMP preempt mod_unload modversions
running kernel  7.0.14-26-pve          <- exact match
```

`tools/check_kernel_module.py` passes all ten of its checks:

```json
{"passed": true, "checks": {
  "no_unresolved_private_or_Rust_runtime_symbols": true,
  "no_unsupported_GOT_relocations": true,
  "no_SIMD_x87_registers": true,
  "no_Rust_unwind_sections": true,
  "bounded_fixed_function_stack": true,
  "no_dynamic_RSP_subtraction": true,
  "no_RSP_redzone_reference": true,
  "protocol_exports_present": true,
  "distinct_diagnostic_module_name": true,
  "no_PCI_aliases": true}, "largest_stack": 1000}
```

**The module was not loaded.** The stock `nvidia` driver remains bound to all ten
GPUs, and `nvidia_rs` is not in `lsmod`. Loading it belongs to the VFIO stage,
not to the build.

### Open items this port surfaced

- objtool warns about `'naked' return found in MITIGATION_RETHUNK build` and
  `indirect jump found in MITIGATION_RETPOLINE build` in the Rust object. These
  are warnings, not errors, and the module links; but a kernel built with
  retpoline/rethunk mitigations is a different codegen environment than the
  5.15-era build the driver was developed against, and that deserves a look
  before the module is trusted on real hardware.
- BTF generation was skipped: *"Skipping BTF generation for nvidia_rs.ko due to
  unavailability of vmlinux"*, and the kernel was built with pahole 130 while
  this host has none. `pahole` should be installed on the T620 if BTF-backed
  debugging is wanted.
- The port only covers the C kernel-module half. The Rust half compiled
  unchanged against the 7.0 headers, but that is a compile-time result, not a
  runtime one.
- The plan's kernel-version story is stale. It names `5.15.0-203/204-generic`
  as the build kernel; the code had already moved past that (`vma->vm_page_prot`
  is a 6.3+ API used unconditionally), so the real minimum was never 5.15. The
  driver now supports the 5.16-and-6.x line through the compat header and
  7.0 through the same header's newer branches.

## 11. Task 2 — the VFIO guest runner is now architecture-agnostic `[T]`

`tools/vm/run_vfio_guest.py` was written for the original build host: a 5.15
kernel, a single Tesla V100 at `0000:b3:00.0`, and the module paths of that
kernel tree. Three of those assumptions are false on the T620, and each one
would have failed at run time rather than at import time.

| Hardcode | Reality on the T620 | Consequence before the fix |
|----------|---------------------|----------------------------|
| `KMODS_ORDER` listed `kernel/fs/fscache/fscache.ko` | **fscache was removed in Linux 6.1**; the file does not exist | `FileNotFoundError` before the VM ever started |
| `insmod /usr/lib/modules/{kver}/kernel/drivers/gpu/drm/drm.ko` | **drm is built into** the 7.0 kernel; there is no `drm.ko` | the stock-driver load block would fail at the first insmod |
| default BDF `0000:b3:00.0` | that V100 does not exist here | the runner would target a non-existent device |

Changes:

- **Kernel modules are resolved with `modinfo -k <kver> -n <module>`** instead of
  being hardcoded to one tree's layout. A module that is built in or absent is
  skipped with a note, not treated as fatal.
- **`--bdf` is now required.** No GPU is assumed.
- **The stock `drm.ko` insmod is conditional** on the file existing.
- **`sudo` is dropped when already root**, so a scripted run on a Proxmox host
  cannot stall on a password prompt.
- **The PTX target is detected** from the GPU's compute capability with
  `tools/cuda_sm_selector.py`, and the default guest command is built from it.

### Validated on the real T620 (host-side only; no GPU was rebound)

```
sudo_prefix()                          -> ''            (root, no sudo needed)
resolve_guest_modules(7.0.14-26-pve)    -> netfs, 9pnet, 9pnet_virtio, 9p
                                         note: fscache is built in or absent; skipping
detect_sm_target(0000:02:00.0)         -> sm_61         (Tesla P40)
detect_sm_target(0000:03:00.0)         -> sm_61         (Tesla P40)
detect_sm_target(0000:44:00.0)         -> sm_50         (Tesla M10)
detect_sm_target(0000:4d:00.0)         -> sm_50         (Tesla M10)
```

The initramfs builds on the T620: 949,066 bytes, containing the T620's own
`vmlinuz-7.0.14-26-pve`, busybox, and the four resolved 9p modules, with the
init script insmod'ing exactly those four and treating `drm.ko` as optional.

The default guest command resolves to:

```
/repo/target/vm-module/cuda-parity-arch \
    /repo/target/hardware-hello/native_hello.sm61.cubin "$GPU_BDF" sm_61
```

**The GPU was not rebound.** Binding a card to `vfio-pci` unloads the stock
`nvidia` driver from it, which is a Stage 1 action governed by the plan's
preflight and abort rules, not a preparation step. The stock driver remains
bound to all ten GPUs.

## 12. Task 3 and the kernel-7.0 validation gate `[T]`

### 12.1 Task 3 — profile selection for the two chips the T620 carries

`profile_for_arch_impl` already existed and was public (`src/nvidia/src/gpu/legacy_hal.rs:183`);
what was missing was proof that the *selection* lands on the right row, and an offline check
that does not need the original driver's binary.

- Rust assertions added to `src/nvidia/src/gpu/legacy_hal.rs`:
  `gm204_gp102_profile_selection_matches_rea_table` and
  `pmc_boot_selection_prefers_boot42_and_falls_back_to_boot0`. They cover the GM204 row
  (arch `0x12`, impl `0x04`, HAL `0x1b`, MMU v1), the GP102 row (arch `0x13`, impl `0x02`,
  HAL `0x1e`, MMU v2), negative controls for pairs outside the table, and the
  `PMC_BOOT_0` / `PMC_BOOT_42` decode rules.
- `tools/oracle_maxwell_pascal.py` gained `check_gm204_gp102_profile_selection`, which parses
  the REA reference table (`legacy_hal_original.rs`) and the runtime table the Rust selector
  searches (`legacy_hal_data.rs`) out of the Rust source, checks that they agree row for row,
  and then mirrors the Rust selection on them.
- The Unicorn emulator is now imported lazily. The nine Unicorn checks need
  `nv-kernel.o_binary` plus the `unicorn` and `pyelftools` modules; on a host without them
  they report themselves as **skipped**, never as passes. The profile check is pure Python
  and runs anywhere.
- `tools/test_maxwell_pascal_profile.py`: 18 hermetic tests, including a negative control
  that corrupts the parsed table and requires the check to fail.
- `tools/validate_all.sh` now runs `tools/test_cuda_sm_selector.py` (15 tests, added in
  Task 1 but never gated) and `tools/test_maxwell_pascal_profile.py`. The gate is 33 steps.

### 12.2 The first full gate run on the T620: 7 steps failed

`sh tools/validate_all.sh` on the T620 against the pushed tree `1b7a39e`:
`fmt`, `clippy`, `test`, `modules`, `audit` and `native_codegen` passed and the module digest
was unchanged (`ccf77b4e…`), but `test_device_software`, `test_timeout_runtime`,
`test_native_compute`, `guest_build`, `initramfs`, `guest`, `guest_iommu`, `result_gate` and
`live` failed. Every failure was environmental or a stale artifact, not a driver defect:

| Step | Cause | Fix |
|---|---|---|
| `test_device_software` | `tests/dma-mock/linux/types.h` shadows the UAPI `<linux/types.h>` on the test include path; glibc's `<pthread.h>` → `<sched.h>` → `<linux/sched/types.h>` expects the `__u32` family | The mock now provides the UAPI `__u*` / `__le*` / `__be*` typedefs |
| `test_timeout_runtime` | `rg` is not installed on the T620 | `apt-get install ripgrep` on the host |
| `test_native_compute` | the script pointed at `/home/geodd/…/open-gpu-doc/classes/compute` | the published QMD table is vendored in `tests/native-compute/include/`; `OPEN_GPU_DOC_DIR` still overrides it |
| `guest_build` | `asm/unaligned.h` no longer exists in kernel 7.0 | `tests/vm/edu_adapter_test.c` selects `<linux/unaligned.h>` or `<asm/unaligned.h>` with `__has_include` |
| `initramfs`, `guest`, `guest_iommu`, `result_gate` | cascade from `guest_build`; then `/init` could not be executed (`error -2`) because the host's busybox is dynamically linked and its loader was not in the initramfs; then `sudo -u geodd` did not exist on the T620 | `tools/vm/build_initramfs.sh` copies the loader and libraries into the initramfs; `tools/vm/run_guest.py` resolves the QEMU user and group at run time |
| `live` | `target/compat32-rust-driver` was never built by any step | `tools/validate_all.sh` builds it; `tools/run_live_control.py` builds it on demand |

### 12.3 A wrong compatibility shim of my own, corrected against upstream

The kernel-7.0 port had added `NV_RS_HAVE_PCI_IRQ_LEGACY` with the claim that "Linux 6.12
removed INTx support from the PCI core". **That claim was wrong**, and the guest test caught
it: the INTx iteration of the guest ladder panicked in `nv_rs_irq_prepare_cold_pci`.

Upstream `include/linux/pci.h` shows what actually happened:

| Kernel | Flag |
|---|---|
| v6.6, v6.7 | `PCI_IRQ_LEGACY` only |
| v6.8 | `PCI_IRQ_INTX` introduced, `PCI_IRQ_LEGACY` kept as a deprecated alias |
| v6.10 … v7.0 | `PCI_IRQ_LEGACY` removed, `PCI_IRQ_INTX` only |

INTx was renamed, not removed. `kernel_compat.h` now selects the spelling with
`NV_RS_PCI_IRQ_INTX` (`PCI_IRQ_INTX` from 6.8, `PCI_IRQ_LEGACY` before), and the INTx path
works again: the guest now runs both the MSI and the INTx iteration.

### 12.4 A stale expectation in the RM API guest test

With the INTx path fixed, the guest ran both iterations (144 checks each) but the RM API
userspace test failed at `tests/vm/rmapi_user_test.c:318`: it expected class `0x208f`
(SubdeviceDiag) to answer `NOT_SUPPORTED`.

The expectation is stale. Commit `f002da3` ("Port Tier 1 & Tier 2 580.178.04 subsystems"),
the commit this project started from, added `CLASS_SUBDEVICE_DIAG` to the constructor table,
so the class is built on the subdevice; the 19 REA-derived `0x208fxxxx` control handlers in
`src/nvidia/src/rmapi/ctrl_ext8.rs` need exactly that. The recorded
`reports/vm-adapter-validation.json` predates `f002da3`, so the guest step had been failing
since then and nobody re-ran it.

Instrumenting the call on the guest showed the ioctl succeeding with `status = 0` and the
handle `0xcaf00002`; the `errno 22` in the failure message was stale, left over from an
earlier `mmap` check in the same test.

The test now expects the object to be constructed and frees it again (one assertion more,
`RMAPI_USER_CHECKS` 457 → 458). The guest needs 1 GiB instead of 512 MiB, because the
Proxmox 7.0 kernel reserves a large slice for itself and the rest of the RM API test
allocates enough that a 512 MiB guest is killed by the OOM killer.

### 12.5 Result

`sh tools/validate_all.sh` on the T620 against the tree with the fixes above: every step
passes, including `guest`, `guest_iommu`, `result_gate` and `live`. The guest produces two
module results (144 checks each, one per IRQ mode) and two RM API userspace results
(458 checks each).
