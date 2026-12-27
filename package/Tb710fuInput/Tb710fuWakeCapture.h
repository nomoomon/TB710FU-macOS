// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    TBW_PON_DOWN = 1, TBW_PON_UP = 2, TBW_POWER_ACCEPT = 3,
    TBW_PON_FAIL = 4, TBW_VOLUME_FAIL = 5, TBW_SLEEP_BEGIN = 6,
    TBW_SLEEP_RETURN = 7, TBW_WAKE_POWER = 8, TBW_WAKE_COVER = 9,
    TBW_COVER_BLOCK = 10, TBW_LIGHT_ON_REQUEST = 11, TBW_LIGHT_ON_OK = 12,
    TBW_LIGHT_ON_FAIL = 13, TBW_LIGHT_OFF_OK = 14, TBW_LIGHT_OFF_FAIL = 15,
    TBW_PM_ON = 16, TBW_PM_OFF = 17, TBW_STANDBY_PON_DOWN = 18,
    TBW_STANDBY_PON_UP = 19, TBW_STANDBY_PON_FAIL = 20,
    TBW_LIGHT_ALREADY_ON = 21, TBW_LIGHT_ALREADY_OFF = 22, TBW_LIGHT_OFF_REQUEST = 23
};

extern uint64_t tb710fu_wake_epoch;
void tb710fu_wake_record(uint64_t epoch, unsigned code);

static inline void tb710fu_wake_note(unsigned code)
{
    const uint64_t epoch = __atomic_load_n(&tb710fu_wake_epoch, __ATOMIC_ACQUIRE);
    if (epoch && code && code <= TBW_LIGHT_OFF_REQUEST)
        tb710fu_wake_record(epoch, code);
}

static inline void tb710fu_wake_pon(int standby, int sample)
{
    const uint64_t epoch = __atomic_load_n(&tb710fu_wake_epoch, __ATOMIC_ACQUIRE);
    if (!epoch || sample < -1 || sample > 1) return;
    unsigned code = sample < 0 ? TBW_PON_FAIL : (sample ? TBW_PON_DOWN : TBW_PON_UP);
    if (standby)
        code = sample < 0 ? TBW_STANDBY_PON_FAIL :
               (sample ? TBW_STANDBY_PON_DOWN : TBW_STANDBY_PON_UP);
    tb710fu_wake_record(epoch, code);
}

static inline void tb710fu_wake_volume_ok(void)
{
    const uint64_t epoch = __atomic_load_n(&tb710fu_wake_epoch, __ATOMIC_ACQUIRE);
    if (epoch) tb710fu_wake_record(epoch, 0); // end a failure run without an event
}

#ifdef __cplusplus
}
#endif
