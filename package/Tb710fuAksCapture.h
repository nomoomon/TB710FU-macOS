// SPDX-License-Identifier: BSD-2-Clause-Patent
// Private to AppleKeyStoreHooks.cpp. No timer, per-call history or IO on the call path.
#pragma once
#include <IOKit/IOReturn.h>
#include <kern/clock.h>
#include <libkern/libkern.h>
#include <sys/errno.h>
#include <sys/kauth.h>
#include <sys/sysctl.h>

extern "C" uint64_t ml_get_hwclock(void);

namespace {
// 12/13 are timed only inside the user-bag management branch.
constexpr unsigned selectors[] = {2, 3, 4, 5, 6, 10, 11, 12, 13, 14, 43};
constexpr unsigned slots = sizeof(selectors) / sizeof(selectors[0]);
enum State { Off, Active, Stopped, Expired };
struct Counts {
    unsigned ok, unsupported, notfound, notready, other;
    unsigned first, last, longest;
};
struct Capture {
    uint64_t start, hz;
    State state;
    unsigned duration, dropped, used;
    Counts rows[slots];
};
Capture capture;
uint64_t serial, activeEpoch, misses;
unsigned busy;

unsigned slotFor(unsigned selector)
{
    for (unsigned i = 0; i < slots; ++i)
        if (selectors[i] == selector) return i;
    return slots;
}

bool enter()
{
    return !__atomic_exchange_n(&busy, 1u, __ATOMIC_ACQUIRE);
}

void leave()
{
    __atomic_store_n(&busy, 0u, __ATOMIC_RELEASE);
}

// A single attempt, as in wake capture. Concurrent losses can coalesce.
// The high word prevents a late completion charging a replacement session.
void missed(uint64_t epoch)
{
    uint64_t old = __atomic_load_n(&misses, __ATOMIC_RELAXED);
    if ((old >> 32) == (uint32_t)epoch && (uint32_t)old != UINT32_MAX)
        (void)__atomic_compare_exchange_n(&misses, &old, old + 1, false,
                                          __ATOMIC_RELAXED, __ATOMIC_RELAXED);
}

void stop(State state)
{
    __atomic_store_n(&activeEpoch, 0, __ATOMIC_RELEASE);
    capture.dropped = (uint32_t)__atomic_exchange_n(&misses, 0, __ATOMIC_RELAXED);
    capture.state = state;
}

// Only called inside the gate. The first call or query at the deadline expires it.
uint64_t refresh()
{
    if (capture.state != Active) return 0;
    const uint64_t now = ml_get_hwclock();
    if (now - capture.start >= capture.duration * capture.hz) stop(Expired);
    return now;
}

int controlSysctl SYSCTL_HANDLER_ARGS
{
    (void)oidp; (void)arg1; (void)arg2;
    if (!kauth_cred_issuser(kauth_cred_get())) return EPERM;
    if (req->oldptr || !req->newptr) {
        if (!enter()) return EBUSY;
        refresh();
        const int status = capture.state == Active ? (int)capture.duration : 0;
        leave();
        int error = SYSCTL_OUT(req, &status, sizeof(status));
        if (error || !req->newptr) return error;
    }
    int seconds;
    if (req->newlen != sizeof(seconds)) return EINVAL;
    int error = SYSCTL_IN(req, &seconds, sizeof(seconds));
    if (error) return error;
    if (seconds < -1 || seconds > 1800) return EINVAL;
    uint64_t hz = 0;
    if (seconds > 0) {
        nanoseconds_to_absolutetime(1000000000ull, &hz);
        if (!hz) return EINVAL;
    }
    if (!enter()) return EBUSY;
    if (!seconds) {
        refresh();
        if (capture.state == Active) stop(Stopped);
    } else {
        stop(Off);
        capture = {};
        if (seconds > 0) {
            capture.duration = (unsigned)seconds;
            capture.hz = hz;
            capture.start = ml_get_hwclock();
            capture.state = Active;
            if (!(uint32_t)++serial) ++serial;
            __atomic_store_n(&misses, serial << 32, __ATOMIC_RELAXED);
            __atomic_store_n(&activeEpoch, serial, __ATOMIC_RELEASE);
        }
    }
    leave();
    return 0;
}

int summarySysctl SYSCTL_HANDLER_ARGS
{
    (void)oidp; (void)arg1; (void)arg2;
    if (req->newptr || !kauth_cred_issuser(kauth_cred_get())) return EPERM;
    if (!enter()) return EBUSY;
    refresh();
    Capture snap = capture;
    if (snap.state == Active)
        snap.dropped = (uint32_t)__atomic_load_n(&misses, __ATOMIC_RELAXED);
    leave();

    const char *state = snap.state == Active ? "active" : snap.state == Stopped ? "stopped" :
                        snap.state == Expired ? "expired" : "off";
    char line[96];
    int len = snprintf(line, sizeof(line), "v=1 state=%s duration_s=%u dropped=%u n=%u",
                       state, snap.duration, snap.dropped, snap.used);
    if (len < 0 || (size_t)len >= sizeof(line)) return EOVERFLOW;
    int error = SYSCTL_OUT(req, line, (size_t)len);
    for (unsigned i = 0; !error && i < slots; ++i) {
        const Counts &r = snap.rows[i];
        if (!(r.ok | r.unsupported | r.notfound | r.notready | r.other)) continue;
        len = snprintf(line, sizeof(line), "\n%u %u %u %u %u %u %u %u %u",
                       selectors[i], r.ok, r.unsupported, r.notfound, r.notready,
                       r.other, r.first, r.last, r.longest);
        if (len < 0 || (size_t)len >= sizeof(line)) return EOVERFLOW;
        error = SYSCTL_OUT(req, line, (size_t)len);
    }
    return error ? error : SYSCTL_OUT(req, "", 1);
}

SYSCTL_PROC(_kern, OID_AUTO, tb710fu_aks_capture,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED | CTLFLAG_MASKED,
    nullptr, 0, controlSysctl, "I", "AKS capture seconds (0 stop, -1 clear)");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_aks_summary,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED | CTLFLAG_MASKED,
    nullptr, 0, summarySysctl, "A", "AKS aggregate counts and relative seconds");
} // namespace

extern "C" uint64_t tb710fu_aks_capture_begin(uint32_t selector, uint64_t *start_ticks)
{
    const uint64_t epoch = __atomic_load_n(&activeEpoch, __ATOMIC_ACQUIRE);
    if (!epoch || slotFor(selector) == slots) return 0;
    if (!enter()) {
        missed(epoch);
        return 0;
    }
    bool current = epoch == __atomic_load_n(&activeEpoch, __ATOMIC_RELAXED);
    if (current) {
        *start_ticks = refresh();
        current = capture.state == Active;
    }
    leave();
    return current ? epoch : 0;
}

extern "C" void tb710fu_aks_capture_end(uint64_t epoch, uint64_t start_ticks,
                                         uint32_t selector, int32_t result)
{
    if (!epoch) return;
    const unsigned index = slotFor(selector);
    if (index == slots) return;
    if (!enter()) {
        missed(epoch);
        return;
    }
    if (epoch == __atomic_load_n(&activeEpoch, __ATOMIC_RELAXED)) {
        const uint64_t now = refresh();
        if (capture.state == Active && now - start_ticks <= now - capture.start) {
            Counts &r = capture.rows[index];
            const unsigned at = (unsigned)((now - capture.start) / capture.hz);
            const unsigned elapsed = (unsigned)((now - start_ticks) / capture.hz);
            if (!(r.ok | r.unsupported | r.notfound | r.notready | r.other)) {
                ++capture.used;
                r.first = at;
            }
            r.last = at;
            if (elapsed > r.longest) r.longest = elapsed;
            unsigned &count = result == kIOReturnSuccess ? r.ok :
                              result == (int32_t)kIOReturnUnsupported ? r.unsupported :
                              result == (int32_t)kIOReturnNotFound ? r.notfound :
                              result == (int32_t)kIOReturnNotReady ? r.notready : r.other;
            if (count != UINT32_MAX) ++count;
            else missed(epoch);
        }
    }
    leave();
}
