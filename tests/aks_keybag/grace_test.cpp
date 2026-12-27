// SPDX-License-Identifier: BSD-2-Clause-Patent
// Standalone C++17 host test. All times are synthetic continuous nanoseconds.
#include "../../package/Tb710fuAksGrace.h"
#include <assert.h>

using namespace tb710fu_aks_grace;
constexpr uint64_t sec = 1000000000ULL;

struct Bag {
    bool locked = false;
    bool ignoreLock = false;
    int32_t error = 0;
    unsigned calls = 0;

    bool isLocked() const { return locked; }
    int32_t lock() {
        ++calls;
        if (!error && !ignoreLock) locked = true;
        return error;
    }
};

int main() {
    {
        Grace g;
        Bag b;
        assert(g.request(b, false, 3 * sec, 5).state == State::Deferred);
        assert(g.request(b, false, 7 * sec, 5).state == State::Deferred);
        // Neither a wake check nor a failed unlock cancels or extends the timer.
        assert(g.settle(b, 8 * sec - 1, kNever).state == State::Deferred);
        assert(g.deadlineNs() == 8 * sec && !b.locked && !b.calls);
        assert(g.settle(b, 8 * sec, kNever).state == State::Locked);
        assert(g.request(b, false, 9 * sec, kNever).state == State::Locked);
        assert(b.locked && b.calls == 1 && !g.deadlineNs());
    }
    {
        Grace g;
        Bag b;
        assert(g.request(b, false, 0, 10).state == State::Deferred);
        assert(g.settle(b, sec, 10).state == State::Deferred);
        g.didUnlock(); // Only after the existing unlock path accepted this wake.
        assert(g.settle(b, 11 * sec, 10).state == State::Idle && !b.calls);
        assert(g.request(b, false, 12 * sec, kNever).state == State::Deferred);
        assert(!g.deadlineNs() && !b.calls);
        assert(g.settle(b, 120 * sec, kNever).state == State::Deferred);
        assert(g.request(b, true, 121 * sec, kNever).state == State::Locked);
        assert(b.locked && b.calls == 1);
    }
    {
        Grace g;
        Bag b;
        assert(g.request(b, false, sec, kNever).state == State::Deferred);
        assert(g.settle(b, 2 * sec, 4).state == State::Deferred);
        assert(g.deadlineNs() == 5 * sec);
        // Stricter policy applies to elapsed sleep time, even without a timer callback.
        assert(g.settle(b, 4 * sec, 2).state == State::Locked && b.locked);
    }
    {
        Grace g;
        Bag b;
        assert(g.request(b, false, 0, 1).state == State::Deferred);
        b.error = -42;
        const auto failed = g.settle(b, sec, 1);
        assert(failed.state == State::LockFailed && failed.error == -42);
        b.error = 0;
        b.ignoreLock = true;
        const auto ignored = g.request(b, false, 2 * sec, kNever);
        assert(ignored.state == State::LockFailed && ignored.error != 0);
        b.ignoreLock = false;
        assert(g.settle(b, 3 * sec, kNever).state == State::Locked);
        assert(b.locked && b.calls == 3);
    }
    {
        Grace g;
        Bag b;
        assert(g.request(b, false, 0, 0).state == State::Locked && b.locked);
        b.locked = false;
        g.didUnlock();
        assert(g.request(b, false, UINT64_MAX - 1, 1).state == State::Locked && b.locked);
    }
}
