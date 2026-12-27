// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <sys/param.h>
#include <sys/errno.h>
#include <sys/sysctl.h>
#include <kern/clock.h>
#include <libkern/libkern.h>

#include "Tb710fuWakeCapture.h"

// Same continuous SM8650 counter as Tb710fuStandbyClock. No wake timer:
// the first event or query at/after the deadline closes the capture.
extern uint64_t ml_get_hwclock(void);

enum { TBW_OFF, TBW_ACTIVE, TBW_STOPPED, TBW_EXPIRED };
enum { TBW_CAPACITY = 64 };
struct wake_capture {
    uint64_t start, hz;
    unsigned state, duration, dropped, count, next, pon, volume_failed;
    uint32_t events[TBW_CAPACITY]; // milliseconds in the upper bits, code in the low five
};

uint64_t tb710fu_wake_epoch;
static uint64_t wake_serial, wake_misses;
static unsigned wake_busy;
static struct wake_capture capture;

// A callback can interrupt the reader or another callback. Never wait, and
// never perform user copies, formatting or blocking work inside the gate.
static int wake_enter(void)
{
    return !__atomic_exchange_n(&wake_busy, 1u, __ATOMIC_ACQUIRE);
}

static void wake_leave(void)
{
    __atomic_store_n(&wake_busy, 0u, __ATOMIC_RELEASE);
}

// One attempt only. Simultaneous misses may coalesce, so dropped is a lower
// bound under contention. Tag the count to isolate delayed callbacks.
static void wake_missed(uint64_t epoch)
{
    uint64_t old = __atomic_load_n(&wake_misses, __ATOMIC_RELAXED);
    if ((old >> 32) == (uint32_t)epoch && (uint32_t)old != UINT32_MAX)
        (void)__atomic_compare_exchange_n(&wake_misses, &old, old + 1, 0,
                                          __ATOMIC_RELAXED, __ATOMIC_RELAXED);
}

static unsigned wake_total(unsigned dropped, uint64_t misses)
{
    const unsigned total = dropped + (uint32_t)misses;
    return total < dropped ? UINT32_MAX : total;
}

static void wake_stop(unsigned state)
{
    __atomic_store_n(&tb710fu_wake_epoch, 0, __ATOMIC_RELEASE);
    capture.state = state;
    capture.dropped = wake_total(capture.dropped,
        __atomic_exchange_n(&wake_misses, 0, __ATOMIC_RELAXED));
}

static unsigned wake_elapsed(void)
{
    if (capture.state != TBW_ACTIVE) return 0;
    const uint64_t ticks = ml_get_hwclock() - capture.start;
    if (ticks >= capture.hz * capture.duration) {
        wake_stop(TBW_EXPIRED);
        return 0;
    }
    return (unsigned)(ticks * 1000 / capture.hz);
}

void tb710fu_wake_record(uint64_t epoch, unsigned code)
{
    if (!epoch || code > TBW_LIGHT_OFF_REQUEST) return;
    if (!wake_enter()) {
        wake_missed(epoch);
        return;
    }
    if (epoch != __atomic_load_n(&tb710fu_wake_epoch, __ATOMIC_RELAXED)) goto out;
    const unsigned ms = wake_elapsed();
    if (capture.state != TBW_ACTIVE) goto out;
    if (!code || code == TBW_VOLUME_FAIL) {
        const unsigned repeated = capture.volume_failed;
        capture.volume_failed = code != 0;
        if (!code || repeated) goto out;
    }
    if (code == TBW_PON_DOWN || code == TBW_PON_UP || code == TBW_PON_FAIL ||
        (code >= TBW_STANDBY_PON_DOWN && code <= TBW_STANDBY_PON_FAIL)) {
        if (capture.pon == code) goto out;
        capture.pon = code;
    }
    capture.events[capture.next] = (ms << 5) | code;
    capture.next = (capture.next + 1) % TBW_CAPACITY;
    if (capture.count < TBW_CAPACITY) ++capture.count;
    else if (capture.dropped != UINT32_MAX) ++capture.dropped;
out:
    wake_leave();
}

static int wake_control_sysctl SYSCTL_HANDLER_ARGS
{
    (void)oidp; (void)arg1; (void)arg2;
    if (req->oldptr || !req->newptr) {
        if (!wake_enter()) return EBUSY;
        (void)wake_elapsed();
        const int status = capture.state == TBW_ACTIVE ? (int)capture.duration : 0;
        wake_leave();
        const int err = SYSCTL_OUT(req, &status, sizeof(status));
        if (err || !req->newptr) return err;
    }
    int seconds;
    if (req->newlen != sizeof(seconds)) return EINVAL;
    const int err = SYSCTL_IN(req, &seconds, sizeof(seconds));
    if (err) return err;
    if (seconds < -1 || seconds > 1800) return EINVAL;
    uint64_t hz = 0;
    if (seconds > 0) {
        nanoseconds_to_absolutetime(1000000000ull, &hz);
        if (!hz) return EINVAL;
    }
    if (!wake_enter()) return EBUSY;
    if (!seconds) {
        (void)wake_elapsed();
        if (capture.state == TBW_ACTIVE) wake_stop(TBW_STOPPED);
    } else {
        wake_stop(TBW_OFF);
        capture = (struct wake_capture){ .state = TBW_OFF };
        if (seconds > 0) {
            capture.duration = (unsigned)seconds;
            capture.hz = hz;
            capture.start = ml_get_hwclock();
            capture.state = TBW_ACTIVE;
            if (!(uint32_t)++wake_serial) ++wake_serial;
            __atomic_store_n(&wake_misses, wake_serial << 32, __ATOMIC_RELAXED);
            __atomic_store_n(&tb710fu_wake_epoch, wake_serial, __ATOMIC_RELEASE);
        }
    }
    wake_leave();
    return 0;
}

static int wake_events_sysctl SYSCTL_HANDLER_ARGS
{
    (void)oidp; (void)arg1; (void)arg2;
    if (req->newptr) return EPERM;
    if (!wake_enter()) return EBUSY;
    (void)wake_elapsed();
    struct wake_capture snap = capture;
    snap.dropped = wake_total(snap.dropped, __atomic_load_n(&wake_misses, __ATOMIC_RELAXED));
    wake_leave();

    const char *state = snap.state == TBW_ACTIVE ? "active" :
                        snap.state == TBW_STOPPED ? "stopped" :
                        snap.state == TBW_EXPIRED ? "expired" : "off";
    char line[96];
    int len = snprintf(line, sizeof(line), "v=1 state=%s duration_s=%u dropped=%u n=%u",
                       state, snap.duration, snap.dropped, snap.count);
    if (len < 0 || (size_t)len >= sizeof(line)) return EOVERFLOW;
    int err = SYSCTL_OUT(req, line, (size_t)len);
    for (unsigned i = 0; !err && i < snap.count; ++i) {
        const unsigned index = (snap.next + TBW_CAPACITY - snap.count + i) % TBW_CAPACITY;
        const unsigned event = snap.events[index];
        len = snprintf(line, sizeof(line), "\n%u %u", event >> 5, event & 31u);
        if (len < 0 || (size_t)len >= sizeof(line)) return EOVERFLOW;
        err = SYSCTL_OUT(req, line, (size_t)len);
    }
    return err ? err : SYSCTL_OUT(req, "", 1);
}

// MASKED is a userland listing hint. Named reads and normal administrator
// write checks remain independent of it (bsd/sys/sysctl.h).
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_wake_capture,
    CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED | CTLFLAG_MASKED,
    NULL, 0, wake_control_sysctl, "I", "Wake capture seconds (0 stop, -1 clear)");
SYSCTL_PROC(_kern, OID_AUTO, tb710fu_wake_events,
    CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED | CTLFLAG_MASKED,
    NULL, 0, wake_events_sysctl, "A", "Relative wake event times and codes");
