"""Replay the captured R17 AUX failure through the DP worker and native SE3 transport."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

if __package__:
    from . import test_tb710fu_dp_aux_bus as bus, test_tb710fu_dp_aux_route as route
else:
    import test_tb710fu_dp_aux_bus as bus
    import test_tb710fu_dp_aux_route as route


# The line and clock values are observed. Firmware, idle FIFOs, WCD identity
# and the panel's response after a real switch are explicit simulation inputs.
DEVICE = r"""
static void setup() {
    votes = 0x23c0000;
    pins[0] = pins[1024] = 0x2007;
    pins[1] = pins[1025] = 1;
    pins[2] = pins[1026] = 0x702;
    branch[0x284/4] = 0x4000;
    se[GENI_FW_REVISION/4] = 3u << 8;
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 1;
    se[GENI_TX_PACK0/4] = 0x987;
    chip[0] = 2;
    chip[0x3a] = 1; chip[0x3b] = 3; chip[0x13] = 1; chip[0x19] = 5;
    chip[6] = 9; chip[4] = 0x14; chip[3] = 0x98; chip[5] = 1;
}
static void verifyRestored() {
    assert(chip[0] == 2 && chip[3] == 0x98 && chip[4] == 0x14 && chip[5] == 1);
    assert(!chip[7] && !chip[0x25] && !chip[0x29] && !chip[0x80] && !chip[0x81]);
    assert(se[GENI_TX_PACK0/4] == 0x987 && !se[GENI_M_IRQ_EN/4]);
    assert(!Tb710fuDpAuxBus::switchPending && !Tb710fuDpAuxBus::config.pending);
}
}
"""

MAIN = r"""
static void attach(unsigned orientation = 0) {
    reset();
    gRoute.hostReady = true;
    gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, orientation, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
}
int main() {
    Serial::setup();
    attach(); status[0] = kIntrAuxDone; work();
    assert(!Serial::writes && gDp.stage == 4);
    attach(); status[7] |= kIntrAuxDone; work();
    assert(!Serial::writes && !gDp.discovery.switchAttempted);
    attach(); Serial::se[TB710FU_GENI_STATUS/4] = 1; work();
    assert(!Serial::writes && !Serial::commands && transfers == 22 && gDp.lastErr == -60);
    wcdStatus("tried=1 result=0 held=0 reason=busy");
    Serial::se[TB710FU_GENI_STATUS/4] = 0;
    attach(); Serial::se[GENI_SE_IRQ_EN/4] = 4; work();
    assert(!Serial::writes && transfers == 22);
    wcdStatus("tried=1 result=0 held=0 reason=dma_or_irq");
    Serial::se[GENI_SE_IRQ_EN/4] = 0;
    // A fully routed switch still need not produce a panel response.
    attach(); work();
    assert(transfers == 44 && probes == 30 && gDp.stage == -3 && gDp.lastErr == -60 && !gDp.auxClaimed);
    wcdStatus("tried=1 result=1 held=0 reason=restored");
    Serial::verifyRestored();
    assert(gDp.evidence.stopped && gDp.evidence.events == 44);
    assert(gTrace[0].irq == kIntrTimeout && gTrace[0].len == 16);
    assert(!strcmp(gDp.evidence.busResult, "routed"));
    // Run the R18 failure, then all three stage limits, without a reboot.
    Serial::se[GENI_CLK_CFG/4] = Serial::se[GENI_SCL_COUNTERS/4] = 0;
    Serial::branch[0x294/4] = 1;
    attach();
    const unsigned plans[] = {10,21,22,31,32};
    for (unsigned trial : plans) {
        gRoute.trial = trial; queueLocked(true); work();
        assert(!transfers && !starts && !gDp.auxClaimed);
        assert(gDp.evidence.finished && gDp.evidence.stopped && !gDp.evidence.error);
        assert(!strcmp(gDp.evidence.busResult, trial == 10 ? "survey" : trial < 30 ? "identified" : "routed"));
        assert(!Serial::se[GENI_CLK_CFG/4] && !Serial::se[GENI_SCL_COUNTERS/4]);
        Serial::verifyRestored();
    }
    const unsigned beforeTrial = Serial::writes;
    gRoute.trial = 40; queueLocked(true); work();
    assert(transfers == 22 && !gDp.discovery.switchAttempted && Serial::writes == beforeTrial);
    for (unsigned plan = 41; plan <= 44; ++plan) {
        attach(1); gRoute.trial = plan; status[0] = kIntrAuxDone; work();
        assert(transfers == 1 && !gDp.auxClaimed && gDp.evidence.stage == 2);
        assert(gDp.evidence.stopped && gDp.evidence.phyCfg[1] == 0x13);
        assert(Serial::Tb710fuDpAuxBus::diag.gpio == !(plan % 2));
        Serial::verifyRestored();
        notify(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0); work();
        assert(!gRoute.trial && gDp.evidence.stage == 2);
    }
    responding = true;
    for (unsigned flip = 0; flip < 2; ++flip) {
        attach(flip); work();
        assert(transfers == 23 && gDp.stage == 4 && gDp.auxClaimed && !gRoute.pending);
        assert(gDp.discovery.timeouts == 22 && gDp.discovery.probes == 15);
        assert(Serial::chip[0] == 2 && Serial::chip[3] == 0xf8);
        assert(Serial::chip[4] == (flip ? 0x94 : 0x54));
        const unsigned before = Serial::writes;
        wcdStatus("tried=1 result=1 held=1 reason=routed");
        assert(Serial::writes == before);
        notify(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0); work();
        assert(!gDp.auxClaimed && !gDp.stage);
        Serial::verifyRestored();
    }
    attach(); edidFails = true; work();
    assert(transfers == 23 && gDp.lastErr == -110 && !gDp.auxClaimed);
    Serial::verifyRestored();
}
"""


# Exercise the entire controller, including the sysctl handlers. Only the
# electrical interfaces and kernel services are simulated.
SINK = r"""
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <errno.h>
#include <assert.h>
#include "QcomAltmode.h"
#include "Tb710fuDpWcd.h"
namespace Serial {
@CHIP@
struct IOLock { bool held; };
static IOLock control, event;
static void IOLockLock(IOLock *l) { assert(!l->held); l->held = true; }
static void IOLockUnlock(IOLock *l) { assert(l->held); l->held = false; }
static void IOLockWakeup(IOLock *, bool *, bool) {}
static void IOLockSleep(IOLock *, bool *, int) { assert(false); }
static IOLock *IOLockAlloc() { return &event; }
static void IOLockFree(IOLock *) {}
static void IOSleep(unsigned) {}
static void IODelay(unsigned) {}
using wait_result_t = int;
using thread_t = void *;
enum { THREAD_UNINT, KERN_SUCCESS, OID_AUTO, CTLTYPE_STRING=1, CTLTYPE_INT=2, CTLFLAG_RD=4,
       CTLFLAG_RW=12, CTLFLAG_KERN=16, CTLFLAG_LOCKED=32, CTLFLAG_ANYBODY=64, CTLFLAG_OID2=128,
       SYSCTL_OID_VERSION=1 };
static int kernel_thread_start(void (*)(void *, int), void *, void **) { return KERN_SUCCESS; }
static void thread_deallocate(void *) {}
struct sysctl_req { int *newptr; };
struct sysctl_oid {
    int *oid_parent, oid_number, oid_kind, oid_arg2, oid_version;
    const char *oid_name, *oid_fmt;
    int (*oid_handler)(sysctl_oid *, void *, int, sysctl_req *);
};
static int sysctl__kern_children;
static char reply[2048];
static void sysctl_register_oid(sysctl_oid *) {}
static int sysctl_handle_string(sysctl_oid *, char *s, int n, sysctl_req *) {
    assert(!control.held && !event.held && int(strlen(s)) < n-1);
    strcpy(reply, s); return 0;
}
static int sysctl_handle_int(sysctl_oid *, int *p, int, sysctl_req *r) {
    if (r->newptr) *p = *r->newptr;
    return 0;
}
static uint32_t gLastUcsiStatus;
static uint32_t (*tb710fu_cdc_usb_session)();
static int (*tb710fu_cdc_yield_to_host)();
static void (*tb710fu_cdc_reclaim_from_host)();
static uint32_t regs[4096], frames;
struct MmioRegion { uint32_t *va; };
static bool mapMmio(MmioRegion &m, uint64_t, uint64_t) { m.va = regs; return true; }
static bool rejectScanout, failCr, badEdid;
namespace DpPhy {
static struct { bool rail, auxReady, pllReady, dpOnly4Lane; } gPhy;
static bool prepareAux(bool, bool) { return true; }
static void programAux(bool, bool) { gPhy.auxReady = true; }
static void readAuxConfig(uint32_t *out) { out[1] = 0x13; }
static void powerOff() { gPhy = {}; }
static bool configureLink(unsigned, unsigned, bool) { gPhy.pllReady = true; return true; }
static void setSwingPre(unsigned, unsigned, unsigned) {}
static bool configurePixelClock(unsigned, unsigned, unsigned &m, unsigned &n) { m = n = 1; return true; }
}
namespace DpScanout {
static struct { unsigned fbW, fbH; } gScanout;
static void stop() { frames = 0; }
static bool start(unsigned w,unsigned,unsigned,unsigned,unsigned h,unsigned,unsigned,unsigned,bool,bool) {
    if (rejectScanout) return false;
    gScanout = {w,h}; frames = 51; return true;
}
static unsigned frameCount() { return frames; }
}
#define strlcpy(dst,src,len) snprintf(dst,len,"%s",src)
@DP@
using namespace DpCtrl;
static void selectTrial(int code) {
    sysctl_req req{&code};
    assert(!dpTrialSysctl(&gDpTrialOid,nullptr,0,&req));
    assert(gRoute.pending);
    dpWorker(nullptr,0);
    assert(!gRoute.pending);
}
int main() {
    Serial::setup();
    Serial::se[GENI_CLK_CFG/4] = Serial::se[GENI_SCL_COUNTERS/4] = 0;
    Serial::branch[0x294/4] = 1;
    start();
    gDp.lock = &control;
    assert(!(gDpTrialOid.oid_kind & CTLFLAG_ANYBODY));
    int plan=72; sysctl_req req{&plan};
    assert(dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) == ENXIO);
    gRoute.hostReady = true;
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    plan = 89;
    assert(dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) == EINVAL);
    regs[kRegHwVersion/4] = 0x10050001;
    selectTrial(51);
    assert(gDp.evidence.stage == 3 && gDp.evidence.edid && !gDp.evidence.rate);
    assert(!gDp.auxClaimed && gDp.evidence.stopped);
    Serial::verifyRestored();
    const unsigned prior = Serial::writes;
    gRoute.hostReady = false;
    gRoute.noUsb = gRoute.deviceReady = true;
    tb710fu_cdc_usb_session = []() -> uint32_t { return 1; };
    selectTrial(22);
    assert(!gDp.evidence.busResult && gDp.evidence.error == -16 && Serial::writes == prior);
    dpBusSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"bus=untouched"));
    dpWcdStatusSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"tried=0 result=0 held=0 reason=none"));
    gRoute.hostReady = true;
    gRoute.noUsb = gRoute.deviceReady = false;
    badEdid = true;
    selectTrial(52);
    assert(gDp.evidence.error == -110 && gDp.evidence.caps[0] == 0x14 && !gDp.evidence.edid);
    dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply, "blocks=checksum/- offset=112 rc=16"));
    Serial::verifyRestored();
    badEdid = false; failCr = true;
    selectTrial(63);
    assert(gDp.evidence.stage == -4 && gDp.evidence.training[0].cr == 5);
    assert(gDp.evidence.training[2].error == -105 && gDp.evidence.hw == 0x10050001);
    Serial::verifyRestored();
    failCr = false;
    selectTrial(64);
    assert(gDp.evidence.stage == 4 && gDp.evidence.rate == 5400 && !gDp.evidence.display);
    assert(gDp.evidence.training[0].cr == 1 && gDp.evidence.training[0].eq == 1);
    assert(!gDp.auxClaimed && !frames);
    Serial::verifyRestored();
    selectTrial(72);
    assert(gDp.stage == 5 && gDp.bistActive && !gDp.scanoutActive && gDp.auxClaimed);
    assert(regs[(kP0 + kRegTpgMainCtrl)/4] == 0x100);
    selectTrial(81);
    assert(gDp.scanoutActive && !gDp.bistActive && gDp.evidence.frames == 51);
    assert(gDp.evidence.lanes == 2 && gDp.evidence.width == 640 && gDp.evidence.height == 480);
    dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"edid=1 mode=640x480") && strstr(reply,"cr=1,eq=1"));
    dpTraceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply, " R0/16/8") && strstr(reply," w50/1/8") && strstr(reply, " R202/6/8"));
    dpBusSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"bus=geni") && strstr(reply,"configured=1"));
    rejectScanout = true;
    selectTrial(84);
    assert(gDp.evidence.error == -121 && gDp.evidence.stopped && !gDp.auxClaimed);
    Serial::verifyRestored();
    rejectScanout = false;
    selectTrial(82);
    frames = 92;
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(!gDp.stage && !gDp.auxClaimed && !gRoute.trial && gDp.evidence.frames == 92);
    Serial::verifyRestored();
}
"""

WIRE = r"""
static uint8_t tx[20], rx[16];
static unsigned indexTx, indexRx, edidPos;
static uint32_t rd(uint32_t off) {
    if (off == kAux+kRegAuxData) return indexRx++ ? uint32_t(rx[indexRx-2]) << 8 : 0;
    if (off == kLink+kRegMainlinkReady) return 1;
    return regs[off/4];
}
static void wr(uint32_t off, uint32_t value) {
    if (off == kAhb + kRegIntrStatus) { regs[off/4] = 0; return; }
    regs[off/4] = value;
    if (off == kAux+kRegAuxData && value != 0x80000001u) {
        if (value & 0x80000000u) indexTx=0;
        assert(indexTx<sizeof(tx)); tx[indexTx++]=uint8_t(value>>8);
    }
    if (off != kAux+kRegAuxTransCtrl || !(value & 0x200)) return;
    indexRx = 0;
    memset(rx, 0, sizeof(rx));
    assert(Serial::chip[3] == 0xf8);
    const unsigned addr = (tx[1] << 8) | tx[2];
    if (value & 0x100) {
        assert(addr == 0x50);
        if (tx[0] & 0x10) {
            if (!edidPos) memset(rx+1,255,6);
            if (edidPos == 32) rx[3] = 0x20;
            if (edidPos == 112 && !badEdid) rx[15] = 0xe6;
        } else edidPos = tx[4];
    } else if (addr == 0) {
        rx[0] = 0x14; rx[1] = 0x14; rx[2] = 2;
    } else if (addr == 0x202 && !failCr) {
        rx[0] = 0x77; rx[2] = 1;
    }
    regs[kRegIntrStatus/4] = kIntrAuxDone;
}
"""

class WcdTransportTest(unittest.TestCase):
    def test_stages_to_scanout(self):
        dp = (route.PACKAGE / "Tb710fuOtg/Tb710fuDp.h").read_text(encoding="utf-8")
        dp = dp[dp.index("namespace DpCtrl {"):]
        dp = dp[:dp.index("static inline uint32_t rd(")] + WIRE + dp[dp.index("static void auxClearHwIrq()"):]
        # Execute one queued event at a time rather than sleeping in an XNU thread.
        dp = dp.replace("for (;;) {\n        IOLockLock(gRoute.lock);",
                        "for (int once=0; once<1; ++once) {\n        IOLockLock(gRoute.lock);")
        chip = bus.REPLAY.split("static void reject(", 1)[0]
        code = SINK.replace("@CHIP@", chip + DEVICE).replace("@DP@", dp)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sink.cpp"
            src.write_text(code, encoding="utf-8")
            exe = src.with_suffix(".exe")
            subprocess.run([*shlex.split(os.environ.get("CXX", "c++")), "-std=c++17",
                            "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                            "-Wno-unused-const-variable", "-I", str(bus.INPUT),
                            "-I", str(route.PACKAGE / "Tb710fuOtg"),
                            "-I", str(route.PACKAGE / "Tb710fuPower"),
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=12, stdout=subprocess.DEVNULL)

    def test_automatic_native_route(self):
        template = route.AuxRouteTest().render()
        chip = bus.REPLAY.split("static void reject(", 1)[0]
        chip = chip.replace("static bool current() { return active; }", "")
        chip = chip.replace("static bool active = true;", "")
        code = template[:template.index("// Mock only the transport")]
        code += '#include "Tb710fuDpWcd.h"\nnamespace Serial {\n' + chip + DEVICE + "static bool responding;\n"
        code += template[template.index("static void tb710fu_cdc_reclaim_from_host()"):
                         template.index("int main() {")]
        code = code.replace("        ++transfers;", """
        if (responding && transfers == 22 && Serial::chip[3] == 0xf8 &&
            Serial::chip[4] == (gDp.orientation ? 0x94 : 0x54) &&
            Serial::chip[7] == (gDp.orientation ? 0x84 : 0x48))
            status[transfers] = kIntrAuxDone;
        ++transfers;""")
        code += MAIN
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "wcd.cpp"
            source.write_text(code, encoding="utf-8")
            exe = source.with_suffix(".exe")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-fno-exceptions", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-function", "-Wno-unused-const-variable",
                            "-I", str(bus.INPUT), "-I", str(route.PACKAGE / "Tb710fuOtg"),
                            str(source), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=15, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
