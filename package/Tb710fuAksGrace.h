// SPDX-License-Identifier: BSD-2-Clause-Patent
// Copyright (c) 2026, NativeKeyStoreEvents contributors. All rights reserved.
//
// Timing semantics adapted from yzddmr6/onepluspad-2pro-macos, commit
// c5dee36fa8637bc6b558168fc0609f5ae8750547, drivers/common/platform/
// KeyStoreStandIn.cpp:1078-1206 (DeviceLock), 2557-2563 and 2821-2849.
// For configuration only, macOS delegates the ACM request to signed platform
// code in the active session. The driver cannot validate the context or query
// management limits independently. A faulty caller could extend the grace
// period beyond policy. The ACM data never authorizes an unlock.
#pragma once

#include <stdint.h>

namespace tb710fu_aks_grace {

constexpr uint32_t kNever = 0x7fffffffu;
enum class State { Idle, Deferred, Locked, LockFailed };
struct Result {
    State state;
    int32_t error;  // Lock operation only. No result here authenticates a user.
};

// KeybagLockGuard serializes one timer for the initialized device bag. Expiry
// locks the passcode-backed keybag or sets the existing macOS soft-lock latch
// when there is no separate bag passcode. Supply continuous nanoseconds
// (including sleep) and the seconds allowed by macOS, or 0 on read failure.
// Schedule deadlineNs() on the continuous clock and also settle before bag
// access, wake, state queries and on policy changes. Propagate LockFailed and
// deny use until resolved. Only the existing unlock path can accept a wake.
class Grace {
    static constexpr uint64_t kNsPerSecond = 1000000000ULL;
    uint64_t startNs_ = 0;
    uint32_t limit_ = 0;
    bool pending_ = false;

public:
    bool pending() const { return pending_; }

    // Zero means no finite timer. Never stays Deferred with no timer, and
    // only a finite Deferred interval reports the system's "locking" state.
    uint64_t deadlineNs() const {
        if (!pending_ || !limit_ || limit_ == kNever) return 0;
        const uint64_t interval = limit_ * kNsPerSecond;
        return interval <= UINT64_MAX - startNs_ ? startNs_ + interval : 0;
    }

    template <class Bag>
    Result request(Bag &bag, bool immediate, uint64_t nowNs, uint32_t effectiveSeconds) {
        if (!pending_) {
            pending_ = true;
            startNs_ = nowNs;
            limit_ = kNever;
        }
        // Selector 32 and forced locks always take precedence over selector 8.
        return settle(bag, nowNs, immediate ? 0u : effectiveSeconds);
    }

    template <class Bag>
    Result settle(Bag &bag, uint64_t nowNs, uint32_t effectiveSeconds) {
        if (bag.isLocked()) {
            pending_ = false;
            return {State::Locked, 0};
        }
        if (!pending_) return {State::Idle, 0};

        // Repeated requests and policy relaxation cannot restart the window.
        if (effectiveSeconds > kNever || nowNs < startNs_) limit_ = 0;
        else if (effectiveSeconds < limit_) limit_ = effectiveSeconds;
        if (limit_ == kNever || nowNs < deadlineNs())
            return {State::Deferred, 0};

        // A deadline that would overflow expires immediately.
        // Latch expiry across failures so no later request can defer a retry.
        limit_ = 0;
        const int32_t rc = bag.lock();
        if (rc) return {State::LockFailed, rc};
        if (!bag.isLocked()) {
            // KeybagEngine::lock() can succeed without locking a passwordless bag.
            return {State::LockFailed, static_cast<int32_t>(0xe00002e2u)}; // kIOReturnNotPermitted
        }
        pending_ = false;
        return {State::Locked, 0};
    }

    // Call only after the existing unlock operation succeeds under the same
    // guard. A display wake or unsuccessful authentication cannot cancel expiry.
    void didUnlock() { pending_ = false; }
};

}  // namespace tb710fu_aks_grace
