// Host-only XNU interfaces for exercising the actual board and upstream file
// callbacks. All vnodes and device properties live in this process.
#pragma once
#if defined(_WIN32) && !defined(_CRT_RAND_S)
#define _CRT_RAND_S
#endif
#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <mutex>
#include <sys/types.h>
#include <utility>
#ifdef _WIN32
#include <io.h>
#else
#include <unistd.h>
#endif

// XNU's BSD sys/kernel_types.h exposes this tag to the kernel's C++ sources.
struct file;

namespace fixture {
inline thread_local unsigned heldMutexes;
inline uint32_t messages[64];
inline unsigned messageCount;
inline int recordMessage(uint32_t type, const void *argument, size_t length) {
    assert(!heldMutexes && argument && length == sizeof(int32_t));
    int32_t handle;
    memcpy(&handle, argument, sizeof handle);
    assert(handle == -3 && messageCount < sizeof messages / sizeof *messages);
    messages[messageCount++] = type;
    return 0;
}
inline unsigned aks = 1, keybag = 1, store = 2;
inline bool omitKeybagArg, denyCopy, denyAlloc, failSync, exists, shortRead;
inline unsigned lookups, opens, writes, syncs, allocations;
inline uint8_t image[8192];
// Separate inode, contents and counters. A grace write cannot satisfy any
// assertion about the original keybag or participate in its save/reload pipe.
inline dev_t graceDevice = 7;
inline uint8_t graceImage[8192];
inline uint64_t graceSize;
inline unsigned graceWrites, graceSyncs, failGraceSyncAt;
inline bool graceExists, graceShortRead;
inline std::function<void()> duringGraceRead;
inline uint64_t size = sizeof image;
inline uint32_t mode = 0600;
inline dev_t device = 7, fileDevice = 7;
inline int mountFlags;
}

inline bool PE_parse_boot_argn(const char *name, void *out, size_t) {
    if (!strcmp(name, "aks")) *static_cast<unsigned *>(out) = fixture::aks;
    else if (!strcmp(name, "aks-keybag") && !fixture::omitKeybagArg)
        *static_cast<unsigned *>(out) = fixture::keybag;
    else if (!strcmp(name, "passcode-reset")) *static_cast<unsigned *>(out) = 1;
    else return false;
    return true;
}

struct OSData {
    const uint64_t chip = 123;
    size_t getLength() const { return sizeof chip; }
    const void *getBytesNoCopy() const { return &chip; }
};
struct IORegistryEntry {
    static IORegistryEntry *fromPath(const char *, int) { static IORegistryEntry reg; return &reg; }
    OSData *getProperty(const char *) { static OSData id; return &id; }
    void release() {}
};
constexpr int gIODTPlane = 1;
#define OSDynamicCast(type, obj) static_cast<type *>(obj)
#define LCK_GRP_DECLARE(group, name) constexpr int group = 1
#define LCK_MTX_DECLARE(lock, group) std::mutex lock; static_assert(*(group) == 1)
inline void lck_mtx_lock(std::mutex *lock) { lock->lock(); ++fixture::heldMutexes; }
inline void lck_mtx_unlock(std::mutex *lock) { assert(fixture::heldMutexes); --fixture::heldMutexes; lock->unlock(); }
using clock_sec_t = uint64_t;
using clock_usec_t = uint32_t;
inline void clock_get_calendar_microtime(clock_sec_t *s, clock_usec_t *u) { *s = 2000; *u = 0; }
using user_addr_t = uint64_t;
inline int copyin(user_addr_t p, void *out, size_t n) {
    if (!p || fixture::denyCopy) return EFAULT;
    memcpy(out, reinterpret_cast<void *>(p), n);
    return 0;
}
inline void read_random(void *out, unsigned n) {
#ifdef _WIN32
    auto *dst = static_cast<uint8_t *>(out);
    while (n) {
        unsigned word;
        assert(rand_s(&word) == 0);
        unsigned chunk = n < sizeof word ? n : sizeof word;
        memcpy(dst, &word, chunk);
        dst += chunk;
        n -= chunk;
    }
#else
    assert(getentropy(out, n) == 0);
#endif
}
inline void *IOMalloc(size_t n) {
    if (fixture::denyAlloc) return nullptr;
    ++fixture::allocations;
    return malloc(n);
}
inline void IOFree(void *p, size_t n) {
    for (size_t i = 0; i < n; ++i) assert(static_cast<uint8_t *>(p)[i] == 0);
    --fixture::allocations;
    free(p);
}

#include <fcntl.h>
#ifdef _WIN32
// These bits belong only to the in-process vnode fixture.
#ifndef O_DIRECTORY
constexpr int O_DIRECTORY = 0x100000;
#endif
#ifndef O_NONBLOCK
constexpr int O_NONBLOCK = 0x200000;
#endif
#endif
constexpr dev_t NODEV = static_cast<dev_t>(-1);
constexpr int VNODE_LOOKUP_NOFOLLOW_ANY = 8, MNT_RDONLY = 1, VREG = 1, MNT_WAIT = 1;
constexpr int UIO_READ = 0, UIO_WRITE = 1, UIO_SYSSPACE = 1, IO_UNIT = 1;
#ifndef F_FULLFSYNC
constexpr int F_FULLFSYNC = 51;
#endif
#ifndef FREAD
constexpr int FREAD = 1, FWRITE = 2;
#endif
using vnode_t = dev_t *;
using mount_t = vnode_t;
using vfs_context_t = int;
inline int vfs_context_kernel() { return 1; }
inline int vfs_context_proc(int ctx) { return ctx; }
inline int vfs_context_ucred(int ctx) { return ctx; }
inline vnode_t vnode_mount(vnode_t vp) { return vp; }
inline vnode_t vfs_devvp(mount_t m) { return m; }
inline int vfs_flags(mount_t) { return fixture::mountFlags; }
inline bool vnode_isdir(vnode_t vp) { return vp == &fixture::device; }
inline int vnode_vtype(vnode_t vp) { return vnode_isdir(vp) ? 2 : VREG; }
inline dev_t vnode_specrdev(vnode_t vp) { return *vp; }
inline void vnode_put(vnode_t) {}
inline int vnode_lookup(const char *path, int flags, vnode_t *vp, int) {
    assert(flags == VNODE_LOOKUP_NOFOLLOW_ANY && !strcmp(path, "/private/var"));
    ++fixture::lookups;
    *vp = &fixture::device;
    return 0;
}
struct vnode_attr { uint32_t va_uid, va_mode, va_nlink; uint64_t va_data_size; };
#define VATTR_INIT(va) (*(va) = {})
#define VATTR_WANTED(va, field) ((void)0)
#define VATTR_IS_SUPPORTED(va, field) true
inline int vnode_getattr(vnode_t vp, vnode_attr *va, int) {
    *va = {0, fixture::mode, 1, vp == &fixture::graceDevice ? fixture::graceSize : fixture::size};
    return 0;
}
inline int vnode_open(const char *path, int mode, int perm, int flags, vnode_t *vp, int ctx) {
    using namespace fixture;
    if (mode & O_DIRECTORY) return vnode_lookup(path, flags, vp, ctx);
    const bool grace = !strcmp(path, "/private/var/.tb710fu-aks-grace-v1");
    assert(flags == VNODE_LOOKUP_NOFOLLOW_ANY && (grace || !strcmp(path, "/private/var/.unixnu-aks-keybag-v1")));
    if (!grace) ++opens;
    bool &present = grace ? graceExists : exists;
    if (!present) {
        if (!(mode & O_CREAT)) return ENOENT;
        assert((mode & O_EXCL) && perm == 0600);
        present = true;
        (grace ? graceSize : size) = 0;
    }
    *vp = grace ? &graceDevice : &fileDevice;
    return 0;
}
inline int vnode_close(vnode_t, int, int) { return 0; }
inline int vn_rdwr(int op, vnode_t vp, char *buf, int n, off_t off, int, int, int, int *resid, int) {
    using namespace fixture;
    assert(off >= 0 && n > 0 && static_cast<size_t>(off + n) <= sizeof image);
    const bool grace = vp == &graceDevice;
    uint8_t *contents = grace ? graceImage : image;
    uint64_t &length = grace ? graceSize : size;
    *resid = 0;
    if (op == UIO_READ) {
        if (grace && duringGraceRead) {
            auto callback = std::move(duringGraceRead);
            duringGraceRead = nullptr;
            callback();
        }
        memcpy(buf, contents + off, n);
        if (grace ? graceShortRead : shortRead) *resid = 1;
    } else {
        ++(grace ? graceWrites : writes);
        memcpy(contents + off, buf, n);
        if (static_cast<uint64_t>(off + n) > length) length = off + n;
    }
    return 0;
}
inline int VNOP_IOCTL(vnode_t vp, int cmd, void *, int, int) {
    assert(cmd == F_FULLFSYNC);
    if (vp == &fixture::graceDevice)
        return ++fixture::graceSyncs == fixture::failGraceSyncAt ? EIO : 0;
    ++fixture::syncs;
    return fixture::failSync ? EIO : 0;
}
inline int VNOP_FSYNC(vnode_t, int, int) { return fixture::failSync ? EIO : 0; }
