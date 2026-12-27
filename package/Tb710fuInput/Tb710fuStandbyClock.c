// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8650 keeps the architectural counter running through ArmCpu standby.
// XNU rebases mach_absolute_time on resume, excluding the suspended interval.
#include <sys/param.h>
#include <sys/sysctl.h>
#include <kern/clock.h>
#include <machine/machine_routines.h>

// The BSD compile record does not expose the private ARM clock declaration.
extern uint64_t ml_get_hwclock(void);

// Match the latched_time ABI consumed by clock_initialize_calendar and
// clock_wakeup_calendar_legacy in XNU 12377. XNU tracks the difference
// between these clocks and credits only the new sleep interval on each wake.
struct tb710fu_latched_time {
    uint64_t monotonic_time_usec;
    uint64_t mach_time;
};

static int tb710fu_monotonic_clock SYSCTL_HANDLER_ARGS
{
    (void)oidp;
    (void)arg1;
    (void)arg2;
    struct tb710fu_latched_time sample;
    const boolean_t enabled = ml_set_interrupts_enabled(FALSE);
    sample.mach_time = mach_absolute_time();
    const uint64_t counter = ml_get_hwclock();
    ml_set_interrupts_enabled(enabled);

    clock_sec_t seconds;
    clock_usec_t usecs;
    absolutetime_to_microtime(counter, &seconds, &usecs);
    sample.monotonic_time_usec = (uint64_t)seconds * 1000000ull + usecs;
    // Scalar readers request one uint64_t. Size queries and XNU retain the pair.
    if (req->oldptr && req->oldlen == sizeof(sample.monotonic_time_usec)) {
        return SYSCTL_OUT(req, &sample.monotonic_time_usec, sizeof(sample.monotonic_time_usec));
    }
    return SYSCTL_OUT(req, &sample, sizeof(sample));
}

SYSCTL_PROC(_kern, OID_AUTO, monotonicclock_usecs,
    CTLTYPE_OPAQUE | CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED,
    NULL, 0, tb710fu_monotonic_clock, "S,latched_time", "TB710FU standby and Mach clock sample");

// The converted counter advances in microseconds per second, independent of CNTFRQ.
static long long tb710fu_monotonic_rate_usecs = 1000000LL;
SYSCTL_QUAD(_kern, OID_AUTO, monotonicclock_rate_usecs,
    CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED,
    &tb710fu_monotonic_rate_usecs, "Monotonic clock microseconds per second");
