// SPDX-License-Identifier: BSD-2-Clause-Patent
// Inlined beside f08daaac's gKeybag. DeviceLock timing reference and risks
// are in Tb710fuAksGrace.h and LICENSE.OnePlusKeyStore. Unlike the reference,
// the expiry call runs on XNU's continuous time base. A system login password
// need not be installed as an independent software keybag passcode. Preserve
// the board's existing screen lock in that case, including its reliance on
// macOS for credential verification. Never set or remove a keybag password.
#pragma once

#include "Tb710fuAksGraceBackend.h"
#ifdef TB710FU_AKS_GRACE_HOST_TEST
#include "grace_kernel_fixture.h"
#else
#include <kern/clock.h>
#include <kern/thread_call.h>
#include <mach/mach_time.h>
#ifndef THREAD_CALL_CONTINUOUS
#error "AKS grace requires the XNU_KERNEL_PRIVATE continuous thread-call API"
#endif
#endif

namespace tb710fu_aks_grace {

// The board has a single device bag with kernel lifetime. All timer and grace
// state is serialized by its existing mutex. Never wait for a callback while
// holding the mutex. A late call rechecks the current deadline under the lock.
static Grace grace;
static Session owner;
static thread_call_t timer;
static uint64_t scheduledNs, policyGeneration;
// Under the keybag mutex, including timer expiry. A later unlock must not
// revive an outstanding per-user authorization from before a device lock.
static uint64_t deviceStateGeneration;

static bool softLockBagLocked() {
    return native_aks_keybag_enabled() > 0 && gKeybag.isInitialized() &&
           !gKeybag.isCorrupted() && !gKeybag.hasPasscode() && softScreenLockEnabled();
}

static bool deviceLocked() {
    return gKeybag.isLocked() || (softLockBagLocked() &&
           __atomic_load_n(&gSoftDeviceLocked, __ATOMIC_ACQUIRE) != 0);
}

// DeviceLock notifications from yzddmr6/onepluspad-2pro-macos@c5dee36fa8637bc6b558168fc0609f5ae8750547
// drivers/common/platform/KeyStoreStandIn.cpp:1078-1202 (LICENSE.OnePlusKeyStore).
// Only actual device transitions are reported. The board already initializes
// a passwordless bag with unlockedSinceBoot set. It must never synthesize the
// first-unlock event from that initial value or from a soft-screen wake.
constexpr uint32_t kChangedMessage = 0xe3ffd00du, kFirstMessage = 0xe3ffd00fu;
constexpr uint8_t kNotReady = 0xffu, kFirstOutstanding = 4u;
static struct {
    IOService *target;
    thread_call_t worker;
    uint64_t pendingChanges, changesBeforeFirst;
    bool scheduled, firstPending, firstObserved, verifiedUnlock;
} notifications;

// One kernel-lifetime worker drains the device bag's ordered events. The only
// distinct event can occur once, so its position and a count preserve order
// without allocating a node under the keybag mutex for each transition.
static void deliverNotifications(thread_call_param_t, thread_call_param_t) {
    for (;;) {
        native_aks_keybag_lock();
        IOService *target = notifications.target;
        if (!target || (!notifications.pendingChanges && !notifications.firstPending)) {
            notifications.scheduled = false;
            native_aks_keybag_unlock();
            return;
        }
        target->retain();
        uint32_t message = kChangedMessage;
        if (notifications.firstPending && !notifications.changesBeforeFirst) {
            notifications.firstPending = false;
            message = kFirstMessage;
        } else {
            --notifications.pendingChanges;
            if (notifications.firstPending) --notifications.changesBeforeFirst;
        }
        native_aks_keybag_unlock();
        int32_t handle = -3;
        target->messageClients(message, &handle, sizeof(handle));
        target->release();
    }
}

static void startNotifications(IOService *service) {
    service->retain();
    native_aks_keybag_lock();
    IOService *previous = notifications.target;
    if (!notifications.worker) notifications.worker = thread_call_allocate(deliverNotifications, nullptr);
    notifications.target = service;
    notifications.pendingChanges = 0;
    notifications.firstPending = false;
    native_aks_keybag_unlock();
    if (previous) previous->release();
}

static void stopNotifications(IOService *service) {
    native_aks_keybag_lock();
    const bool active = notifications.target == service;
    if (active) {
        notifications.target = nullptr;
        notifications.pendingChanges = 0;
        notifications.firstPending = false;
    }
    native_aks_keybag_unlock();
    // A callback that already dequeued a message holds its own reference.
    if (active) service->release();
}

static uint8_t notificationStateLocked() {
    if (!gKeybag.isInitialized() || gKeybag.isCorrupted()) return kNotReady;
    const uint8_t state = deviceLocked() ? 1u : grace.deadlineNs() ? 2u : 0u;
    return state | (gKeybag.hasPasscode() && !gKeybag.unlockedSinceBoot() ? kFirstOutstanding : 0u);
}

static void noteChangesLocked(uint8_t before) {
    const uint8_t after = notificationStateLocked();
    if (before != after) ++deviceStateGeneration;
    const bool verified = notifications.verifiedUnlock;
    notifications.verifiedUnlock = false;
    if (before == kNotReady || after == kNotReady) return;
    const bool changed = (before & 3u) != (after & 3u);
    const bool first = verified && !notifications.firstObserved && (before & kFirstOutstanding) &&
                       gKeybag.unlockedSinceBoot() && !deviceLocked();
    if (first) notifications.firstObserved = true;
    if ((!changed && !first) || !notifications.target || !notifications.worker) return;
    if (changed) ++notifications.pendingChanges;
    if (first) {
        notifications.firstPending = true;
        notifications.changesBeforeFirst = notifications.pendingChanges;
    }
    if (!notifications.scheduled) {
        notifications.scheduled = true;
        thread_call_enter(notifications.worker);
    }
}

// The upstream lock() returns success without locking a passwordless bag.
// Use the original screen-lock latch for that mode, and the real keybag for
// passcode-backed class protection. The timer never unlocks either one.
struct DeviceLock {
    bool isLocked() const { return deviceLocked(); }
    int32_t lock() {
        if (!softLockBagLocked()) return gKeybag.lock();
        __atomic_store_n(&gSoftDeviceLocked, 1u, __ATOMIC_RELEASE);
        return 0;
    }
};
static DeviceLock device;

static uint64_t continuousNs() {
    uint64_t now;
    absolutetime_to_nanoseconds(mach_continuous_time(), &now);
    return now;
}

static void expire(thread_call_param_t, thread_call_param_t);

static void disarmLocked() {
    if (scheduledNs) thread_call_cancel(timer);
    scheduledNs = 0;
}

static IOReturn applyLocked(Result result) {
    const uint64_t deadline = grace.deadlineNs();
    if (deadline && deadline != scheduledNs) {
        if (!timer) timer = thread_call_allocate(expire, nullptr);
        if (timer) {
            uint64_t ticks, roundedNs;
            nanoseconds_to_absolutetime(deadline, &ticks);
            absolutetime_to_nanoseconds(ticks, &roundedNs);
            // Round up once. Re-arming a truncated deadline can spin on the
            // last hardware tick before the nanosecond deadline.
            if (roundedNs < deadline && ticks != UINT64_MAX) ++ticks;
            thread_call_enter_delayed_with_leeway(timer, nullptr, ticks, 0, THREAD_CALL_CONTINUOUS);
            scheduledNs = deadline;
        } else {
            // A finite grace period cannot be honored without a working timer.
            result = grace.request(device, true, continuousNs(), 0);
        }
    } else if (!deadline) {
        disarmLocked();
    }
    if (result.state == State::Locked || result.state == State::LockFailed)
        __atomic_store_n(&gSoftDeviceLocked, 1u, __ATOMIC_RELEASE);
    return static_cast<IOReturn>(result.error);
}

static IOReturn settleLocked(uint32_t limit) {
    if (!grace.pending()) return kIOReturnSuccess;
    if (!limit) return applyLocked(grace.settle(device, continuousNs(), 0));
    Session current{};
    if (!consoleSession(current)) current = {};
    const uint32_t cap = activeLimit(current);
    if (!sameSession(current, owner) || cap > kNever) limit = 0;
    else if (cap < limit) limit = cap;
    return applyLocked(grace.settle(device, continuousNs(), limit));
}

static bool lockingLocked() { return grace.deadlineNs() != 0; }

inline bool eligibleDeviceBag() {
    if (native_aks_keybag_enabled() <= 0) return false;
    KeybagLockGuard guard;
    return !guard.error && gKeybag.isInitialized() && !gKeybag.isCorrupted() &&
           (gKeybag.hasPasscode() || softLockBagLocked());
}

static void expire(thread_call_param_t, thread_call_param_t) {
    native_aks_keybag_lock();
    const uint8_t before = notificationStateLocked();
    scheduledNs = 0;
    settleLocked();
    noteChangesLocked(before);
    native_aks_keybag_unlock();
}

inline void policyChanged(Session session, uint32_t seconds) {
    native_aks_keybag_lock();
    const uint8_t before = notificationStateLocked();
    __atomic_add_fetch(&policyGeneration, 1ULL, __ATOMIC_RELEASE);
    settleLocked(sameSession(owner, session) ? seconds : 0);
    noteChangesLocked(before);
    native_aks_keybag_unlock();
}

struct DeviceRequest {
    Session session{};
    uint64_t generation = 0;
    uint64_t startNs = 0;
    uint32_t seconds = 0;
    bool authorized = false;
};

// Read persistence outside the keybag mutex. Bind the snapshot to the calling
// system process, console session and policy generation across that I/O.
static DeviceRequest deviceRequest(const IOExternalMethodArguments *args) {
    DeviceRequest request;
    request.startNs = continuousNs();
    if (!args->scalarInputCount || !args->scalarInput) return request;
    const uint64_t handle = args->scalarInput[0];
    if (handle != 0 && handle != 0xfffffffdu && handle != 0xfffffffffffffffdULL) return request;
    if (!authorizedDeviceCaller(request.session)) return request;
    request.authorized = true;
    request.generation = __atomic_load_n(&policyGeneration, __ATOMIC_ACQUIRE);
    Backend backend;
    effectiveSeconds(backend, request.seconds); // Errors leave the effective period at zero.
    return request;
}

static uint32_t periodLocked(const DeviceRequest &request) {
    Session current{};
    if (!request.authorized || request.generation != __atomic_load_n(&policyGeneration, __ATOMIC_ACQUIRE) ||
        !consoleSession(current) || !sameSession(request.session, current) ||
        (grace.pending() && !sameSession(request.session, owner))) return 0;
    const uint32_t cap = activeLimit(current);
    if (cap > kNever) return 0;
    return request.seconds < cap ? request.seconds : cap;
}

static IOReturn screenLock(const IOExternalMethodArguments *args, bool immediate) {
    if (args->scalarInputCount != 1 || !args->scalarInput || args->scalarOutputCount)
        return kIOReturnBadArgument;
    if (isPerUserBag(args->scalarInput[0])) return perUserNotFoundEnabled() ? kAksNotFound : kAksUnsupported;
    const bool active = keybagModeEnabled();
    // Selector 32 never depends on I/O, a login session or a configured grace period.
    const DeviceRequest request = !immediate && active ? deviceRequest(args) : DeviceRequest{};
    KeybagLockGuard guard(immediate ? 0 : kNever);
    if (guard.error) return guard.error;
    if (active && gKeybag.isCorrupted()) return kAksNotPermitted;
    if (!active || !gKeybag.isInitialized() || (!gKeybag.hasPasscode() && !softLockBagLocked())) {
        if (!softScreenLockEnabled()) return kAksUnsupported;
        __atomic_store_n(&gSoftDeviceLocked, 1u, __ATOMIC_RELEASE);
        return kIOReturnSuccess;
    }
    const uint32_t seconds = immediate ? 0 : periodLocked(request);
    if (!grace.pending()) owner = request.session;
    Result result = grace.request(device, immediate, request.startNs, seconds);
    if (result.state == State::Deferred) result = grace.settle(device, continuousNs(), seconds);
    return applyLocked(result);
}

static void didUnlockLocked(bool verified = false) {
    notifications.verifiedUnlock = verified;
    grace.didUnlock();
    disarmLocked();
    __atomic_store_n(&gSoftDeviceLocked, 0u, __ATOMIC_RELEASE);
}

// f08daaac uses a single handle for an empty unlock. The macOS scalar ABI
// also carries an address, byte count and optional ACM flag (OnePlus lines
// 2578-2596). None of those can be treated as proof of an empty wake.
static bool emptyWake(const IOExternalMethodArguments *args) {
    // MIG can supply an in-band buffer even when its actual length is zero.
    if (!args->scalarInput || args->structureInputSize || args->structureInputDescriptor) return false;
    const uint32_t count = args->scalarInputCount;
    return count == 1 || ((count == 3 || count == 4) && !args->scalarInput[1] &&
                         !args->scalarInput[2] && (count == 3 || !args->scalarInput[3]));
}

static IOReturn wakeLocked(const DeviceRequest &request) {
    if (!gKeybag.isInitialized() || gKeybag.isCorrupted() || deviceLocked()) return kAksNotPermitted;
    if (!grace.pending()) return kIOReturnSuccess;
    if (!request.authorized || !sameSession(owner, request.session)) return kAksNotPermitted;
    const IOReturn rc = settleLocked(periodLocked(request));
    if (rc) return rc;
    if (deviceLocked() || !grace.pending()) return kAksNotPermitted;
    didUnlockLocked();
    return kIOReturnSuccess;
}

static IOReturn softWake(const IOExternalMethodArguments *args, bool hasPasscode) {
    {
        KeybagLockGuard guard;
        if (guard.error) return guard.error;
        if (!softLockBagLocked()) return kAksNotPermitted;
        if (!grace.pending()) {
            // Original f08daaac behavior after an actual soft lock. Credential
            // validation belongs to macOS. An empty wake cannot clear the latch.
            if (deviceLocked() && !hasPasscode) return kAksNotPermitted;
            if (hasPasscode) didUnlockLocked();
            return kIOReturnSuccess;
        }
    }
    // Only an early wake needs the new session check. Do not hold the bag
    // mutex during identity resolution or the persistent policy read.
    if (!hasPasscode && !emptyWake(args)) return kAksNotPermitted;
    const auto request = deviceRequest(args);
    KeybagLockGuard guard;
    if (guard.error) return guard.error;
    if (!softLockBagLocked()) return kAksNotPermitted;
    return wakeLocked(request);
}

} // namespace tb710fu_aks_grace
