// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

// Strong references: a build missing the native SE3 driver must fail to
// link. Only the DP worker calls these under its hardware lock. The status
// function returns the last result without touching registers.
extern "C" int tb710fu_dp_aux_claim(uint32_t reverse, bool (*current)());
extern "C" int tb710fu_dp_aux_run(uint32_t reverse, bool (*current)(), unsigned level, bool gpio);
extern "C" int tb710fu_dp_aux_run_policy(uint32_t reverse, bool (*current)(), unsigned level,
                                         bool gpio, unsigned policy);
extern "C" void tb710fu_dp_aux_report(char *buf, unsigned size);
extern "C" bool tb710fu_dp_aux_restore(void);
extern "C" const char *tb710fu_dp_aux_status(void);
