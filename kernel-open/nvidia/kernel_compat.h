/* SPDX-License-Identifier: GPL-2.0 */
/* Kernel-version compatibility shims for the diagnostic nvidia_rs module.
 *
 * The module is developed against a 5.15 kernel and is also built for newer
 * trees (the T620 runs 7.0.14-26-pve). Each shim here documents the kernel
 * change that forced it and the upstream guidance it follows.
 */
#ifndef NV_RS_KERNEL_COMPAT_H
#define NV_RS_KERNEL_COMPAT_H

#include <linux/version.h>

/*
 * no_llseek was removed from Linux in 6.12 ("fs: remove no_llseek"), and the
 * 6.12 porting guide states: "no_llseek is gone; don't set .llseek to that -
 * just leave it NULL instead. Checks for 'does that file have llseek(2), or
 * should it fail with ESPIPE' should be done by looking at FMODE_LSEEK in
 * file->f_mode."
 *
 * Leaving .llseek NULL is not the same as the old behaviour: before 6.12 a
 * NULL .llseek meant default_llseek, which allowed a seek on a device that
 * never wanted one. From 6.12 the core sets FMODE_LSEEK appropriately for a
 * NULL .llseek, so the correct modern spelling is to omit the member
 * entirely rather than substitute another function.
 *
 * Use this in a struct file_operations initializer, with the trailing comma
 * already present on the preceding member:
 *
 *     static const struct file_operations ops = {
 *         .owner = THIS_MODULE,
 *         .open  = foo_open,
 *         NV_RS_LLSEEK_NONE
 *     };
 */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 0)
#define NV_RS_LLSEEK_NONE
#else
#define NV_RS_LLSEEK_NONE .llseek = no_llseek,
#endif

/*
 * struct vm_area_struct::vm_flags became a read-only member in Linux 6.3
 * ("mm: split vm_flags into vm_flags and vm_page_prot"). From that release
 * the flags live in a union with a mutable vma_flags_t copy and must be
 * changed through the vm_flags_set() / vm_flags_clear() helpers; assigning
 * to vma->vm_flags no longer compiles.
 *
 * The helpers arrived with the same series, so the two sides of this shim
 * line up at 6.3.
 */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 3, 0)
#define NV_RS_VM_FLAGS_SET(vma, flags) vm_flags_set((vma), (flags))
#define NV_RS_VM_FLAGS_CLEAR(vma, flags) vm_flags_clear((vma), (flags))
#else
#define NV_RS_VM_FLAGS_SET(vma, flags) ((vma)->vm_flags |= (flags))
#define NV_RS_VM_FLAGS_CLEAR(vma, flags) ((vma)->vm_flags &= ~(flags))
#endif

/*
 * Linux 6.8 renamed the PCI IRQ type flag PCI_IRQ_LEGACY to PCI_IRQ_INTX
 * ("PCI: Rename PCI_IRQ_LEGACY to PCI_IRQ_INTX"), keeping the old name as a
 * deprecated alias for one release; the alias was dropped in 6.10. The
 * semantics did not change: PCI_IRQ_INTX still means "allow INTx interrupts,
 * if and only if min_vecs == 1", and INTx is still fully supported.
 *
 * NV_RS_PCI_IRQ_INTX therefore selects the spelling that the running kernel
 * provides. The value is identical either way (1 << 0).
 */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 8, 0)
#define NV_RS_PCI_IRQ_INTX PCI_IRQ_INTX
#else
#define NV_RS_PCI_IRQ_INTX PCI_IRQ_LEGACY
#endif

/*
 * Linux 7.0 removed hrtimer_init(). The replacement, hrtimer_setup(), takes
 * the callback as an argument instead of requiring it to be assigned
 * afterwards.
 *
 * from_timer() is gone as well; the plain container_of() it expanded to is
 * available on every kernel version and is used directly instead.
 */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 0, 0)
#define NV_RS_HRTIMER_SETUP(timer, fn, clock_id, mode) \
    hrtimer_setup((timer), (fn), (clock_id), (mode))
#else
#define NV_RS_HRTIMER_SETUP(timer, fn, clock_id, mode) \
    do { \
        hrtimer_init((timer), (clock_id), (mode)); \
        (timer)->function = (fn); \
    } while (0)
#endif

/*
 * Linux 6.10 replaced MAX_ORDER with MAX_PAGE_ORDER when the buddy
 * allocator's maximum order was reworked.
 *
 * The bound also changed shape: the old MAX_ORDER was exclusive (alloc_pages
 * rejected order >= MAX_ORDER), while MAX_PAGE_ORDER is inclusive (NR_PAGE_ORDERS
 * is MAX_PAGE_ORDER + 1, and alloc_pages rejects order > MAX_PAGE_ORDER).
 * NV_RS_MAX_ALLOC_ORDER is the exclusive bound in both cases, so a guard
 * written as "order >= NV_RS_MAX_ALLOC_ORDER" keeps the same effective limit.
 */
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 10, 0)
#define NV_RS_MAX_ALLOC_ORDER (MAX_PAGE_ORDER + 1)
#else
#define NV_RS_MAX_ALLOC_ORDER MAX_ORDER
#endif

#endif /* NV_RS_KERNEL_COMPAT_H */
