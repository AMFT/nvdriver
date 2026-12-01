#!/usr/bin/env python3
from pathlib import Path
import subprocess,json,hashlib,re,argparse,os,getpass,grp
from guest_results import validate_guest_results
parser=argparse.ArgumentParser();parser.add_argument("--iommu",action="store_true");options=parser.parse_args()
def qemu_prefix():
    """Privilege prefix for QEMU, which needs /dev/kvm.

    On a workstation the guest runs as the invoking user in the group that
    owns /dev/kvm, which is what the passwordless sudo call was for. On a root
    host (the T620) no sudo is needed at all. Override with QEMU_USER and
    QEMU_GROUP.
    """
    user=os.environ.get('QEMU_USER') or os.environ.get('SUDO_USER')
    if not user:
        try: user=getpass.getuser()
        except Exception: user='root'
    if os.geteuid()==0 and user=='root': return []
    group=os.environ.get('QEMU_GROUP')
    if not group:
        try: group=grp.getgrgid(os.stat('/dev/kvm').st_gid).gr_name
        except OSError: group='kvm'
    return ['sudo','-n','-u',user,'-g',group]
# 1 GiB of guest RAM: the host kernel reserves a large slice for itself, and the
# RM API userspace test allocates enough that a 512 MiB guest runs the kernel
# out of memory part way through it.
R=Path(__file__).resolve().parents[2];O=R/'target/vm';args=qemu_prefix()+['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m','1024','-smp','2','-nodefaults','-display','none','-serial','stdio','-monitor','none','-no-reboot','-nic','none','-device','edu,addr=01.0,dma_mask=4294967295','-kernel',str(O/'vmlinuz'),'-initrd',str(O/'initramfs.cpio.gz'),'-append','console=ttyS0 rdinit=/init panic=-1 nokaslr']
if options.iommu:
 args[args.index('-append')+1]+=' intel_iommu=on iommu.strict=1'
 args+=['-device','intel-iommu,intremap=off,caching-mode=on']
suffix='-iommu' if options.iommu else ''
timeout=False
try:
 p=subprocess.run(args,capture_output=True,text=True,timeout=90);out=p.stdout+p.stderr;code=p.returncode
except subprocess.TimeoutExpired as e:
 timeout=True;out=(e.stdout or b'').decode(errors='replace')+(e.stderr or b'').decode(errors='replace');code=None
(R/('reports/vm-adapter'+suffix+'-serial.log')).write_text(out)
results=[json.loads(m) for m in re.findall(r'NV_RS_VM_PASS (\{[^\n]*\})',out)]
validation_errors=validate_guest_results(results,out,options.iommu)
d={'passed':not timeout and code==0 and not validation_errors,'validation_errors':validation_errors,'exit_code':code,'timeout':timeout,'guest_results':results,'command':args,'scope':'Real Linux PCI/MMIO/coherent-DMA/IRQ adapters and Rust-backed unpublished GV100-format page tables and coherent instance blocks in QEMU EDU, not NVIDIA hardware or CUDA parity. Production adapter sources use guest-only EDU admission macro.','inputs':{str(p.relative_to(R)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [O/'vmlinuz',O/'initramfs.cpio.gz',R/'target/vm-module/nv_rs_edu_test.ko']},'specification':'https://www.qemu.org/docs/master/specs/edu.html'}
(R/('reports/vm-adapter'+suffix+'-validation.json')).write_text(json.dumps(d,indent=2)+'\n');print(json.dumps(d,indent=2));raise SystemExit(0 if d['passed'] else 1)
