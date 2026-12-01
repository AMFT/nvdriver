#ifndef DMA_MOCK_TYPES_H
#define DMA_MOCK_TYPES_H
#include <stdint.h>
#include <stdbool.h>
typedef uint64_t u64;
typedef int64_t s64;
typedef uint32_t u32;

/*
 * This mock shadows the UAPI <linux/types.h> for every angle-bracket include
 * on the test include path, because -Itests/dma-mock precedes the system
 * include path. glibc reaches the UAPI header through that same name:
 * <pthread.h> pulls in <sched.h>, which pulls in <linux/sched/types.h>,
 * which does `#include <linux/types.h>` and expects the __u32 family. Without
 * these typedefs that header fails with "unknown type name '__u32'".
 *
 * The definitions mirror asm-generic/int-ll64.h and the __le/__be family from
 * the UAPI <linux/types.h>, so the shadowed header behaves like the one it
 * replaces.
 */
typedef __signed__ char __s8;
typedef unsigned char __u8;
typedef __signed__ short __s16;
typedef unsigned short __u16;
typedef __signed__ int __s32;
typedef unsigned int __u32;
#if defined(__GNUC__) && (__GNUC__ > 2 || (__GNUC__ == 2 && __GNUC_MINOR__ >= 2))
__extension__ typedef __signed__ long long __s64;
__extension__ typedef unsigned long long __u64;
#else
typedef __signed__ long long __s64;
typedef unsigned long long __u64;
#endif

#define __bitwise
#define __bitwise__
typedef __u16 __bitwise __le16;
typedef __u16 __bitwise __be16;
typedef __u32 __bitwise __le32;
typedef __u32 __bitwise __be32;
typedef __u64 __bitwise __le64;
typedef __u64 __bitwise __be64;
typedef __u16 __bitwise __sum16;
typedef __u32 __bitwise __wsum;

#define __aligned_u64 __u64 __attribute__((aligned(8)))
#define __aligned_s64 __s64 __attribute__((aligned(8)))
#define __aligned_be64 __be64 __attribute__((aligned(8)))
#define __aligned_le64 __le64 __attribute__((aligned(8)))

typedef unsigned __bitwise __poll_t;
#endif
