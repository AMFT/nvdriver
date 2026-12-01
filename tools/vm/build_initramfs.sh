#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
OUT="$ROOT/target/vm"
FS="$OUT/root"
mkdir -p "$FS/bin" "$FS/dev" "$FS/proc" "$FS/sys" "$FS/tmp"
cp /usr/bin/busybox "$FS/bin/busybox"
# A dynamically linked busybox needs its ELF interpreter and shared libraries
# inside the initramfs. Without them the kernel cannot exec /init and reports
# "Failed to execute /init (error -2)", because a missing interpreter is
# reported as ENOENT just like a missing script.
if readelf -l "$FS/bin/busybox" 2>/dev/null | grep -q 'Requesting program interpreter'; then
    ldd "$FS/bin/busybox" 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i ~ /^\//) print $i}' | sort -u | while read -r lib; do
        [ -e "$lib" ] || continue
        mkdir -p "$FS$(dirname "$lib")"
        cp -L "$lib" "$FS$lib"
    done
fi
cp "$ROOT/target/vm-module/nv_rs_edu_test.ko" "$FS/test.ko"
cp "$ROOT/target/vm-module/rmapi_user_test" "$FS/rmapi_test"
sudo -n cat "/boot/vmlinuz-$(uname -r)" > "$OUT/vmlinuz"
if [ ! -e "$FS/dev/console" ]; then sudo -n mknod "$FS/dev/console" c 5 1; fi
cat > "$FS/init" <<'INIT'
#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
echo NV_RS_VM_START
for irq_mode in 2 4; do
    if [ "$irq_mode" -eq 2 ]; then
        set -- NVreg_EnableMSI=0 NVreg_RegistryDwords=EnableMSI=1
    else
        set -- NVreg_EnableMSI=1 'NVreg_RegistryDwordsPerDevice=pci=0000:00:01.0;EnableMSI=0'
    fi
    if insmod /test.ko irq_allowed=$irq_mode "$@"; then
        echo NV_RS_VM_MODULE_LOADED_$irq_mode
        # RM API control and device nodes from userspace (tests/vm/rmapi_user_test.c).
        /rmapi_test || echo NV_RS_VM_RMAPI_FAIL exit $?
        if rmmod nv_rs_edu_test; then echo NV_RS_VM_CLEAN_UNLOAD_$irq_mode; else echo NV_RS_VM_UNLOAD_FAIL_$irq_mode; fi
    else
        echo NV_RS_VM_MODULE_FAIL_$irq_mode
    fi
done
sync
poweroff -f
INIT
chmod +x "$FS/init"
(cd "$FS" && find . -print0 | cpio --null -o -H newc 2>/dev/null | gzip -n -1 > "$OUT/initramfs.cpio.gz")
