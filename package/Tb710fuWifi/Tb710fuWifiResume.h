/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef TB710FU_WIFI_RESUME_H
#define TB710FU_WIFI_RESUME_H

#include <stdint.h>

/* Deadlines are relative to radio resume. A delayed worker posts at most
 * one notice, even if several deadlines passed while it was busy. */
struct tb710fu_wifi_resume {
    uint64_t start_ms;
    unsigned next_ms;
};

static inline int tb710fu_wifi_resume_due(struct tb710fu_wifi_resume *resume, uint64_t now_ms)
{
    if (!resume->next_ms) return 0;
    const uint64_t elapsed = now_ms - resume->start_ms;
    if (elapsed < resume->next_ms) return 0;
    resume->next_ms = elapsed < 3000 ? 3000 : elapsed < 6000 ? 6000 : 0;
    return 1;
}

#endif
