// SPDX-License-Identifier: BSD-2-Clause-Patent
// TB710FU persistence and kernel callbacks for UniXNU/AppleKeyStoreState.
// Only linked by builds selecting the separately pinned software keybag.
#include <IOKit/IOLib.h>
#include <kern/clock.h>
#include <kern/locks.h>
#include <libkern/copyio.h>
#include <sys/param.h>
#include "NativeKeyStoreKeybagFile.h"

extern "C" unsigned native_ufs_store_mode(void);
extern "C" bool tb710fu_aks_keybag_requested(void);
extern "C" int32_t native_aks_keybag_load_slots(const uint8_t *, const uint8_t *);

namespace {
static LCK_GRP_DECLARE(keybagGroup, "tb710fu.aks");
static LCK_MTX_DECLARE(keybagLock, &keybagGroup);
dev_t dataDevice = NODEV;
bool ready;

// A missing file means first use only on the already verified writable Data
// volume. Check the parent before the upstream helper can create a file.
bool onData(dev_t expected)
{
    vnode_t dir = nullptr;
    if (vnode_lookup(unixnu::aks_keybag_file::kDefaultKeybagDir, VNODE_LOOKUP_NOFOLLOW_ANY,
                     &dir, vfs_context_kernel()) != 0) {
        return false;
    }
    mount_t mount = vnode_mount(dir);
    vnode_t dev = vfs_devvp(mount);
    bool ok = vnode_isdir(dir) && dev && vnode_specrdev(dev) == expected &&
              !(vfs_flags(mount) & MNT_RDONLY);
    if (dev) vnode_put(dev);
    vnode_put(dir);
    return ok;
}
}

extern "C" int native_aks_keybag_enabled(void)
{
    return __atomic_load_n(&ready, __ATOMIC_ACQUIRE) ? 1 : 0;
}

extern "C" int native_aks_passcode_reset(void)
{
    // The board never authorizes destructive recovery from a boot argument.
    return 0;
}

extern "C" void native_aks_keybag_lock(void)
{
    lck_mtx_lock(&keybagLock);
}

extern "C" void native_aks_keybag_unlock(void)
{
    lck_mtx_unlock(&keybagLock);
}

extern "C" uint64_t native_aks_keybag_now_seconds(void)
{
    // Backoff deadlines in the two slots survive a reboot.
    clock_sec_t sec;
    clock_usec_t usec;
    clock_get_calendar_microtime(&sec, &usec);
    return sec;
}

extern "C" int native_aks_keybag_copyin(uint64_t address, void *dst, size_t bytes)
{
    return copyin(static_cast<user_addr_t>(address), dst, bytes);
}

extern "C" void *native_aks_keybag_alloc_scratch(size_t bytes)
{
    return IOMalloc(bytes);
}

extern "C" void native_aks_keybag_free_scratch(void *ptr, size_t bytes)
{
    if (ptr) {
        unixnu::aks_crypto::wipeMemory(ptr, bytes);
        IOFree(ptr, bytes);
    }
}

extern "C" bool native_aks_keybag_write_slot(uint32_t index, const uint8_t *data)
{
    return native_aks_keybag_enabled() && onData(dataDevice) &&
           unixnu::aks_keybag_file::writeSlot(dataDevice, index, data) == 0;
}

namespace {
// OnePlus KeyStoreStandIn.cpp (onepluspad-2pro-macos@c5dee36f) stores
// grace in NVRAM. TB710FU's volatile NVRAM cannot carry it across boots.
// Use only the file safeguards from UniXNU/AppleKeyStoreState@f08daaac,
// always with a distinct path. No credential, AKS slot or policy is stored.
constexpr char gracePath[] = "/private/var/.tb710fu-aks-grace-v1";
constexpr uint32_t graceMagic = 0x31504754u; // TGP1, little-endian
constexpr uint32_t graceNever = 0x7fffffffu;
static LCK_MTX_DECLARE(graceFileLock, &keybagGroup);
bool graceBlocked;

struct GraceFile {
    // Filesystem work may sleep. Never enter from a timer or keybag guard.
    uint8_t *pages;
    GraceFile() : pages(static_cast<uint8_t *>(
        native_aks_keybag_alloc_scratch(unixnu::aks_keybag::kDualSlotBytes))) {
        lck_mtx_lock(&graceFileLock);
    }
    ~GraceFile() {
        lck_mtx_unlock(&graceFileLock);
        native_aks_keybag_free_scratch(pages, unixnu::aks_keybag::kDualSlotBytes);
    }

    // Both pages must agree. Never select an older, potentially more
    // permissive page after a partial commit. Complements catch corruption,
    // not privileged modification or rollback of the entire Data volume.
    int load(uint32_t &uid, uint32_t &seconds) {
        using namespace unixnu::aks_crypto;
        constexpr size_t pageSize = unixnu::aks_keybag::kSlotSize;
        int err = unixnu::aks_keybag_file::loadDualSlots(dataDevice, pages, gracePath);
        if (err) return err;
        uid = loadLe32(pages + 4);
        seconds = loadLe32(pages + 8);
        if (memcmp(pages, pages + pageSize, pageSize) || loadLe32(pages) != graceMagic ||
            !uid || uid == UINT32_MAX || seconds > graceNever ||
            loadLe32(pages + 12) != ~uid || loadLe32(pages + 16) != ~seconds) return EIO;
        for (size_t i = 20; i < pageSize; ++i) if (pages[i]) return EIO;
        return 0;
    }

    void encode(uint32_t uid, uint32_t seconds) {
        using namespace unixnu::aks_crypto;
        memset(pages, 0, unixnu::aks_keybag::kSlotSize);
        storeLe32(pages, graceMagic);
        storeLe32(pages + 4, uid);
        storeLe32(pages + 8, seconds);
        storeLe32(pages + 12, ~uid);
        storeLe32(pages + 16, ~seconds);
    }

    bool put(uint32_t page) {
        return onData(dataDevice) &&
               unixnu::aks_keybag_file::writeSlot(dataDevice, page, pages, gracePath) == 0;
    }
};
// A user-bag query observes the same verified preference as the device,
// including any existing block, but cannot change the device policy latch.
int32_t readGrace(uint32_t uid, uint32_t *seconds, bool devicePolicy)
{
    using namespace unixnu::aks_keybag;
    if (!seconds) return kStatusBadArgument;
    *seconds = 0;
    if (!uid || uid == UINT32_MAX) return kStatusBadArgument;
    GraceFile file;
    if (graceBlocked) return kStatusError;
    if (!file.pages || !native_aks_keybag_enabled() || !onData(dataDevice)) {
        if (devicePolicy) graceBlocked = true;
        return file.pages ? kStatusError : kStatusNoMemory;
    }
    uint32_t owner, value;
    int err = file.load(owner, value);
    if (err == ENOENT) return kStatusSuccess;
    if (err) {
        if (devicePolicy) graceBlocked = true;
        return kStatusError;
    }
    if (uid == owner) *seconds = value;
    return kStatusSuccess;
}
} // namespace

extern "C" int32_t tb710fu_aks_grace_read(uint32_t uid, uint32_t *seconds)
{
    return readGrace(uid, seconds, true);
}

extern "C" int32_t tb710fu_aks_grace_peek(uint32_t uid, uint32_t *seconds)
{
    return readGrace(uid, seconds, false);
}

// The caller authorizes this specific value before entering and rechecks
// the same principal, session and policy through stillCurrent. No user
// address or caller-provided identity reaches the filesystem here.
extern "C" int32_t tb710fu_aks_grace_write(uint32_t uid, uint32_t seconds,
                                          bool (*stillCurrent)(void *), void *ctx)
{
    using namespace unixnu::aks_keybag;
    if (!uid || uid == UINT32_MAX || seconds > graceNever || !stillCurrent) return kStatusBadArgument;
    GraceFile file;
    if (!stillCurrent(ctx)) return kStatusNotPermitted;
    graceBlocked = true;
    if (!native_aks_keybag_enabled() || !onData(dataDevice)) return kStatusError;
    if (!file.pages) return kStatusNoMemory;
    uint32_t owner, value;
    file.encode(uid, seconds);
    int32_t result = kStatusError;
    if (file.put(0)) {
        if (!stillCurrent(ctx)) result = kStatusNotPermitted;
        else if (file.put(1) && file.load(owner, value) == 0 && owner == uid && value == seconds) {
            if (stillCurrent(ctx)) {
                graceBlocked = false;
                return kStatusSuccess;
            }
            result = kStatusNotPermitted;
        }
    }
    // A failed sync may leave the bytes in cache. Try both pages even if
    // the first one fails. Keep rejecting reads until a verified commit.
    // No software can guarantee persistence after loss of the Data device.
    file.encode(uid, 0);
    file.put(0);
    file.put(1);
    return result;
}

// Serialized by the pre-launchd Data mount path. Never replace live state on
// a repeated prepare, or turn a read/validation error into an empty keybag.
extern "C" void tb710fu_aks_data_ready(dev_t device)
{
    if (!tb710fu_aks_keybag_requested() || native_aks_keybag_enabled()) return;
    if (native_ufs_store_mode() != 2 || device == NODEV || !onData(device)) {
        printf("TB710FU AKS: persistent Data unavailable\n");
        return;
    }
    constexpr size_t bytes = unixnu::aks_keybag_file::kExpectedKeybagBytes;
    auto *slots = static_cast<uint8_t *>(native_aks_keybag_alloc_scratch(bytes));
    if (!slots) {
        printf("TB710FU AKS: slot allocation failed\n");
        return;
    }
    int status = unixnu::aks_keybag_file::loadDualSlots(device, slots);
    if (status == ENOENT) {
        status = native_aks_keybag_load_slots(nullptr, nullptr);
    } else if (status == 0) {
        status = native_aks_keybag_load_slots(slots, slots + unixnu::aks_keybag::kSlotSize);
    }
    native_aks_keybag_free_scratch(slots, bytes);
    if (status != 0) {
        printf("TB710FU AKS: keybag load failed (%d)\n", status);
        return;
    }
    dataDevice = device;
    __atomic_store_n(&ready, true, __ATOMIC_RELEASE);
}
