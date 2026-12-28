"""Replay R17/R19 AUX discovery, WCD routing and display output with simulated hardware."""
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


# setup() models the earlier handoff. r19Bus() replaces the SE3 and pin
# inputs with R19 observations. WCD identity and sink responses are synthetic.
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
static void verifyRestored(unsigned originalPage = 2) {
    assert(chip[0] == originalPage && chip[3] == 0x98 && chip[4] == 0x14 && chip[5] == 1);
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
    Serial::r19Bus();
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
#include <initializer_list>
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
static void IOSleep(unsigned);
static void IODelay(unsigned);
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
static int readSelector;
static int sysctl_handle_int(sysctl_oid *, int *p, int, sysctl_req *r) {
    readSelector = *p;
    if (r->newptr) *p = *r->newptr;
    return 0;
}
static uint32_t gLastUcsiStatus;
static uint32_t (*tb710fu_cdc_usb_session)();
static int (*tb710fu_cdc_yield_to_host)();
static void (*tb710fu_cdc_reclaim_from_host)();
static uint32_t regs[4096], cc[0x9000/4], qmp[0x3000/4], dpu[0x8f000/4];
static bool rejectScanout, failCr, badEdid, fullHd, failEq, failVideo, stallFrame, splitReady;
static unsigned silentBeforeSwitch;
static unsigned maxTrainCode = 0x14, requestedCode;
static bool (*mirror)(uint32_t);
static int (*tb710fu_cdc_usb3_supply)(int);
struct MmioRegion { uint32_t *va; };
static bool mapMmio(MmioRegion &m, uint64_t addr, uint64_t size) {
    if (addr == 0xae01000) {
        assert(size == sizeof(dpu)); m.va = dpu;
    } else {
        assert(size <= sizeof(regs)); m.va = regs;
    }
    return true;
}
static void unmapMmio(MmioRegion &) {}
static void barrier() {
    // Clock controller acknowledges updates to AUX, link and pixel clocks.
    cc[0x81bc/4] = cc[0x8170/4] = cc[0x818c/4] = 0;
}
namespace Usb3Phy {
@USB@
}
#include "Tb710fuDpPhy.h"
static uint32_t (*tb710fu_gop_mirror_prepare)(uint32_t, uint32_t) = [](uint32_t w, uint32_t h) {
    assert((w == 640 && h == 480) || (w == 1280 && h == 720) || (w == 1920 && h == 1080));
    return rejectScanout ? 0u : 0x100000u;
};
static void (*tb710fu_gop_mirror_sink)(bool (*)(uint32_t)) = [](bool (*fn)(uint32_t)) { mirror = fn; };
@SCANOUT@
static void IOSleep(unsigned ms) {
    using namespace DpScanout;
    if (ms == 1 && dpu[kIntf0/4] == 1 && !stallFrame) {
        dpu[(kCtl2+kCtlFlush)/4] = 0;
        ++dpu[(kIntf0+kFrame)/4];
    }
}
static void IODelay(unsigned us) {
    using namespace DpPhy;
    if (us != 500 || !splitReady) return;
    auto &cmn = qmp[(kOffSerdes + kComCmnStatus)/4];
    auto &phy = qmp[(kOffDpPhy + kPhyStatus)/4];
    if (cmn == 1) cmn = 2;
    else if (phy == 1) phy = 2;
}
static void phySetup(bool reverse) {
    using namespace DpPhy;
    gPhy.mapped = true;
    gPhy.dispCc.va = cc;
    gPhy.qmp.va = qmp;
    qmp[kComPhyModeCtrl/4] = 1;
    qmp[kComResetOvrdCtrl/4] = 0xf;
    qmp[(kOffSerdes + kComCReadyStatus)/4] = 1;
    qmp[(kOffSerdes + kComCmnStatus)/4] = splitReady ? 1 : 3;
    qmp[(kOffDpPhy + kPhyStatus)/4] = splitReady ? 1 : 3;
    Usb3Phy::state.ready = true;
    Usb3Phy::state.reverse = reverse;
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
    Serial::r19Bus();
    phySetup(false);
    auto &frames = dpu[(DpScanout::kIntf0 + DpScanout::kFrame)/4];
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
    frames = 50;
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
    dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"video_fail=buffer"));
    Serial::verifyRestored();
    rejectScanout = false;
    selectTrial(82);
    frames = 92;
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(!gDp.stage && !gDp.auxClaimed && !gRoute.trial && gDp.evidence.frames == 92);
    Serial::verifyRestored();

    // R20: CC1, host, two lanes, pin 4, 7 long reads and 15 short
    // probes. Reproduce a held bus through detach before allowing recovery.
    fullHd = true;
    Serial::votes = 0x573c43ff;
    Serial::chip[0] = 0;
    Serial::requirePop = true;
    Serial::injectRead = Serial::readCount + 1;
    Serial::afterRead = {0,0,0,0,1};
    phySetup(false);
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    dpWorker(nullptr,0);
    assert(gDp.auxClaimed && gDp.evidence.error == -60 && gDp.evidence.stage == -3);
    assert(gDp.discovery.reads == 7 && gDp.discovery.probes == 15 && silentBeforeSwitch == 22);
    assert(!gDp.evidence.edid && !gDp.evidence.rate && !gDp.scanoutActive && !mirror);
    const unsigned issued = Serial::commands;
    dpBusSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"transfers=3 error=busy at=0 write=1") && strstr(reply,"issued=1 commands=2"));
    assert(strstr(reply,"first_busy=0/0/0/0/1") && strstr(reply,"recovery_state=0/0/0/0/1"));
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(gDp.auxClaimed && Serial::commands == issued);
    const unsigned heldSeq = gDp.discovery.sequence;
    selectTrial(90);
    assert(gDp.discovery.sequence == heldSeq + 1 && gDp.evidence.stopped);
    assert(gDp.auxClaimed && gDp.evidence.error == -16 && Serial::commands == issued);
    assert(!strcmp(gDp.evidence.busResult,"restore_pending"));
    assert(gDp.busSequence == heldSeq);
    dpBusSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"bus_seq=") && strstr(reply,"first_busy=0/0/0/0/1"));
    Serial::setTail({});
    // Let the real worker retry the pending release on the next attach.
    // Do not repair the driver state in the test.
    silentBeforeSwitch = 0;
    phySetup(false);
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    dpWorker(nullptr,0);
    assert(gDp.stage == 5 && gDp.scanoutActive && silentBeforeSwitch == 22);
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(!gDp.auxClaimed && !mirror);
    Serial::verifyRestored(0);
    // Automatic R19 path plus each R20 eligible residual on every
    // register read, including page changes, route verification and undo.
    for (uint32_t residual : {0u, GENI_M_RX_LAST, GENI_M_RX_WATERMARK, GENI_M_CMD_DONE})
    for (unsigned flip = 0; flip < 2; ++flip) {
        Serial::votes = residual ? 0x573c43ff : 0x473c43ff;
        Serial::chip[0] = residual ? 0 : 2;
        Serial::lateEveryRead = residual != 0;
        Serial::afterRead = {0,residual,0,0,0};
        Serial::tailAcks = Serial::readCount = Serial::injectRead = 0;
        silentBeforeSwitch = 0;
        frames = 50;
        splitReady = flip != 0;
        phySetup(flip);
        notify(0,flip,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
        dpWorker(nullptr,0);
        if (gDp.stage != 5) {
            dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
            fprintf(stderr, "Automatic output failed: %s\n", reply);
        }
        assert(!gDp.trial && gDp.stage == 5 && gDp.scanoutActive && gDp.auxClaimed);
        assert(silentBeforeSwitch == 22 && gDp.discovery.timeouts == 22 && gDp.discovery.probes == 15);
        assert(gDp.evidence.frames == 51 && gDp.evidence.lanes == 2);
        assert(cc[DpPhy::kDispCcDptx0Pixel0M/4] == 11 && (cc[DpPhy::kDispCcDptx0Pixel0Cbcr/4]&1));
        assert(mirror && mirror(0x200000) && !mirror(0x100000));
        assert(dpu[(DpScanout::kDma2 + DpScanout::kDmaAddress)/4] == 0x200000);
        assert(gDp.mode.hActive == 1920 && gDp.mode.vActive == 1080 && gDp.mode.refreshHz == 60);
        assert(gDp.evidence.training[0].cr == 1 && gDp.evidence.training[0].eq == 1);
        assert(gDp.evidence.events > 48 && !gDp.evidence.dropped);
        dpTraceSysctl(nullptr,nullptr,1,nullptr);
        assert(strstr(reply,"start=48") && strstr(reply," R202/6/8"));
        dpBusSysctl(nullptr,nullptr,0,nullptr);
        assert(strstr(reply,"irq=f status=0") && strstr(reply,"configured=1 used=71/a0301a"));
        assert(strstr(reply,"poll_irq=b mismatch=0/0/0"));
        if (residual) {
            assert(strstr(reply,"votes=573c43ff") && strstr(reply,"fail_at=-"));
            assert(Serial::tailAcks == Serial::readCount && Serial::tailAcks > 40);
        }
        dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
        assert(strstr(reply,"mode=1920x1080@60 blocks=ok/ok"));
        notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
        dpWorker(nullptr,0);
        assert(!gDp.auxClaimed && !gDp.stage && !DpScanout::frameCount() && !mirror);
        assert(Serial::masks == Serial::unmasks && !DpPhy::gPhy.dpGates);
        assert(qmp[0] == 1 && qmp[0x1c/4] == 15);
        if (residual) assert(Serial::tailAcks == Serial::readCount);
        Serial::verifyRestored(residual ? 0 : 2);
    }
    Serial::chip[0] = 2;
    Serial::lateEveryRead = Serial::requirePop = false;
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    splitReady = false;
    phySetup(false);
    for (unsigned reg : {DpPhy::kOffSerdes + DpPhy::kComCmnStatus, DpPhy::kOffDpPhy + DpPhy::kPhyStatus}) {
        for (uint32_t bad : {0u, 1u, 2u, UINT32_MAX}) {
            qmp[reg/4] = bad;
            selectTrial(61);
            assert(gDp.evidence.error == -101 && !gDp.auxClaimed && !mirror);
            assert(!gDp.evidence.training[0].cr && !DpPhy::gPhy.dpGates);
            dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
            assert(strstr(reply, reg == DpPhy::kOffSerdes + DpPhy::kComCmnStatus ?
                          "phy_fail=common" : "phy_fail=dp_ready"));
            Serial::verifyRestored();
        }
        qmp[reg/4] = 3;
    }
    failEq = true;
    selectTrial(61);
    assert(gDp.evidence.error == -109 && gDp.evidence.training[0].eq == 6);
    assert(!gDp.auxClaimed && !DpScanout::frameCount());
    Serial::verifyRestored();
    failEq = false;
    // With the switch still borrowed, fail the higher rates and require a
    // fresh mode choice, training and actual frame at the surviving rate.
    for (unsigned code : {0x0au, 0x06u}) {
        maxTrainCode = code;
        frames = 90;
        selectTrial(81);
        assert(gDp.scanoutActive && gDp.evidence.frames == 91);
        assert(gDp.trainedRateMbps == code * 270 && gDp.evidence.training[0].error == -105);
        assert(gDp.mode.hActive == (code == 0x0a ? 1920u : 640u));
        assert(gDp.evidence.training[code == 0x0a ? 1 : 2].eq == 1);
    }
    maxTrainCode = 0x14;
    selectTrial(51);
    Serial::verifyRestored();
    // Preserve every DPU word when an existing display owns a resource.
    using namespace DpScanout;
    auto occupied = [](const char *reason, unsigned reg, unsigned value,
                       unsigned other=0, unsigned bits=0) {
        static uint32_t saved[sizeof(dpu)/sizeof(*dpu)];
        const auto original = dpu[reg/4], otherOriginal = dpu[other/4];
        dpu[reg/4] = value;
        if (other) dpu[other/4] = bits;
        memcpy(saved,dpu,sizeof(dpu));
        selectTrial(81);
        assert(gDp.evidence.error == -121 && !mirror && !gDp.auxClaimed);
        assert(!strcmp(gDp.evidence.videoFailure,reason));
        assert(!memcmp(saved,dpu,sizeof(dpu)));
        dpu[reg/4] = original;
        if (other) dpu[other/4] = otherOriginal;
        Serial::verifyRestored();
    };
    occupied("intf0",kIntf0,1);
    occupied("dp_route",0x15000+kActive,1);
    occupied("dma2",0x15000+kFetch,4);
    occupied("ctl2",kCtl2+kActive,2);
    occupied("lm2",0x15000+kActive,2,0x15000+0x008,1);
    occupied("pp2",kIntf0+0x1000,1,kIntf0+0x1000+kMux,2);
    stallFrame = true;
    selectTrial(81);
    assert(gDp.evidence.error == -121 && !gDp.auxClaimed && !mirror && !dpu[DpScanout::kIntf0/4]);
    assert(!strcmp(gDp.evidence.videoFailure,"first_frame"));
    stallFrame = false;
    failVideo = true;
    selectTrial(81);
    assert(gDp.evidence.error == -123 && !gDp.auxClaimed && !DpScanout::frameCount() && !mirror);
    assert(!strcmp(gDp.evidence.videoFailure,"video_ready"));
    Serial::verifyRestored();
    failVideo = false;
    for (int invalid : {-1, 89, 91, 123, 144, 441, 4011, 2051, 600081, 3000081, 1000031, 2147483647}) {
        sysctl_req bad{&invalid};
        assert(dpTrialSysctl(&gDpTrialOid,nullptr,0,&bad) == EINVAL && !gRoute.pending);
    }
    fullHd = true;
    chunkTimeout = true;
    selectTrial(1000343);
    assert(gDp.evidence.stage == 2 && !gDp.auxClaimed);
    dpAuxDiagSysctl(nullptr,nullptr,0,nullptr);
    assert(!chunkTimeout && strstr(reply,"reads8=2 retries8=1") && strstr(reply,"timeout_only=1"));
    dpTraceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply," R0/8/8") && strstr(reply," R8/8/8"));
    rejectSecondChunk = true;
    selectTrial(2022181);
    assert(gDp.evidence.stage == -3 && gDp.evidence.error == -5 && !gDp.evidence.edid);
    assert(!gDp.evidence.caps[0] && !gDp.evidence.training[0].rate && !mirror && !gDp.auxClaimed);
    rejectSecondChunk = false;
    chunkTimeout = true;
    selectTrial(2000151);
    assert(gDp.evidence.stage == 3 && gDp.evidence.edid && !gDp.auxClaimed);
    dpAuxDiagSysctl(nullptr,nullptr,0,nullptr);
    assert(!chunkTimeout && strstr(reply,"reads4=2 retries4=1"));
    dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"blocks=ok/ok") && strstr(reply,"trial_api=2 policy=1 chunk=4"));
    badEdid = true;
    selectTrial(12171);
    assert(gDp.bistActive && gDp.evidence.rate == 2700 && !gDp.evidence.edid);
    dpEvidenceSysctl(nullptr,nullptr,0,nullptr);
    assert(strstr(reply,"blocks=skipped/-") && strstr(reply,"fixed_rate=2700 fixed_lanes=0 timing=1"));
    selectTrial(122383);
    assert(!gDp.bistActive && gDp.scanoutActive && mirror && gDp.auxClaimed);
    assert(gDp.evidence.width == 1280 && gDp.evidence.lanes == 1 && gDp.evidence.rate == 2700);
    const unsigned mirrorSeq = gDp.discovery.sequence;
    selectTrial(90);
    assert(gDp.discovery.sequence == mirrorSeq + 1 && gDp.busSequence == mirrorSeq);
    assert(!gDp.auxClaimed && !gDp.stage && !mirror && gDp.evidence.stopped);
    assert(!strcmp(gDp.evidence.busResult,"released"));
    Serial::verifyRestored();
    selectTrial(131081);
    assert(gDp.evidence.error == -112 && !gDp.auxClaimed && !mirror);
    badEdid = false;
    maxTrainCode = 0x0a;
    selectTrial(3081);
    assert(gDp.evidence.error == -105 && gDp.evidence.training[0].rate == 5400);
    assert(!gDp.evidence.training[1].rate && !gDp.auxClaimed && !mirror);
    maxTrainCode = 0x14;
    selectTrial(400081);
    assert(gDp.evidence.error == -111 && !gDp.auxClaimed && !mirror);
    const unsigned savedCommands = Serial::commands;
    selectTrial(45);
    assert(gDp.evidence.stage == 2 && !gDp.auxClaimed && savedCommands == Serial::commands);
    selectTrial(0);
    assert(gDp.scanoutActive && gDp.mode.hActive == 1920 && !gDp.trial);
    selectTrial(321);
    assert(!gDp.auxClaimed && !gDp.evidence.error && !mirror);
    plan = kOnConnect + 42;
    assert(dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) == ENXIO && !gRoute.nextTrial);
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(!gRoute.trial);
    const unsigned detached = Serial::writes;
    selectTrial(90);
    assert(Serial::writes == detached && !gDp.auxClaimed && !gDp.evidence.error);
    Serial::verifyRestored();
    for (int invalid : {0, 90, 1433, 9999999}) {
        plan = kOnConnect + invalid;
        assert(dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) == EINVAL && !gRoute.pending);
    }
    plan = kOnConnect + 42;
    assert(!dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) && gRoute.nextTrial == 42 && !gRoute.pending);
    selectTrial(0);
    assert(!gRoute.nextTrial && !gRoute.trial);
    plan = kOnConnect + 321;
    assert(!dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) && gRoute.nextTrial == 321);
    selectTrial(90);
    assert(!gRoute.nextTrial);
    const auto beforeArm = gDp.discovery.sequence;
    plan = kOnConnect + 1000343;
    assert(!dpTrialSysctl(&gDpTrialOid,nullptr,0,&req) && !gRoute.pending);
    sysctl_req get{nullptr};
    assert(!dpTrialSysctl(&gDpTrialOid,nullptr,0,&get) && readSelector == plan);
    assert(Serial::writes == detached && gDp.discovery.sequence == beforeArm);
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,0,0);
    dpWorker(nullptr,0);
    assert(gRoute.nextTrial == 1000343 && !gRoute.trial && Serial::writes == detached);
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    assert(gRoute.trial == 1000343 && !gRoute.nextTrial);
    dpWorker(nullptr,0);
    assert(gDp.trial == 1000343 && gDp.discovery.sequence == beforeArm + 1);
    assert(gDp.evidence.stage == 2 && !gDp.auxClaimed && !mirror && !gDp.evidence.error);
    notify(0,2,kAltmodeMuxNoConn,0,0,0,0);
    dpWorker(nullptr,0);
    assert(!gRoute.trial && !gRoute.nextTrial);
    notify(0,0,kAltmodeMuxUsb3Dp,QCOM_ALTMODE_DP_SVID,4,1,0);
    dpWorker(nullptr,0);
    assert(!gDp.trial && gDp.scanoutActive && gDp.mode.hActive == 1920);
    selectTrial(90);
    Serial::verifyRestored();
}
"""

WIRE = r"""
static uint8_t tx[20], rx[16];
static unsigned indexTx, indexRx, edidPos;
static bool chunkTimeout, rejectSecondChunk;
static uint32_t rd(uint32_t off) {
    if (off == kAux+kRegAuxData) return indexRx++ ? uint32_t(rx[indexRx-2]) << 8 : 0;
    if (off == kLink+kRegMainlinkReady) return !failVideo;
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
    const unsigned addr = (tx[1] << 8) | tx[2];
    const bool inherited = gDp.trial && (gDp.trial%10 == 0 || gDp.trial%10 == 5);
    if (!inherited && Serial::chip[3] == 0x98) {
        assert(!addr && (tx[0] & 0x10) && fullHd);
        ++silentBeforeSwitch;
        regs[kRegIntrStatus/4] = kIntrTimeout;
        return;
    }
    assert(inherited || Serial::chip[3] == 0xf8);
    assert(inherited || Serial::chip[7] == (gDp.orientation ? 0x84 : 0x48));
    assert(Serial::se[GENI_SE_IRQ_EN/4] == 15 && !Serial::se[GENI_SCL_COUNTERS/4]);
    if (!addr && chunkTimeout) {
        assert((tx[0] & 0x10) && (tx[3] == 7 || tx[3] == 3));
        chunkTimeout = false;
        regs[kRegIntrStatus/4] = kIntrTimeout;
        return;
    }
    if (addr == 4 && rejectSecondChunk) {
        assert(tx[3] == 3 && (tx[0] & 0x10));
        regs[kRegIntrStatus/4] = kIntrWrongCnt;
        return;
    }
    if (value & 0x100) {
        assert(addr == 0x50);
        if (tx[0] & 0x10) {
            uint8_t image[256] = {};
            memset(image+1,255,6);
            image[35] = 0x20;
            if (!badEdid) {
                image[126] = unsigned(fullHd);
                image[127] = fullHd ? 0xe5 : 0xe6;
            }
            if (fullHd) {
                // CTA video data block, VIC 16 (1920x1080 at 60 Hz).
                image[128] = 2; image[129] = 3; image[130] = 6; image[132] = 0x41;
                image[133] = 16; image[255] = 0xa4;
            }
            const unsigned len = unsigned(tx[3])+1;
            assert(len <= 16 && edidPos+len <= sizeof(image));
            memcpy(rx,image+edidPos,len);
        } else edidPos = tx[4];
    } else if (addr == 0) {
        rx[0] = 0x14; rx[1] = 0x14; rx[2] = 2;
    } else if (addr == 0x100 && !(tx[0] & 0x10)) {
        requestedCode = tx[4];
    } else if (addr == 0x202 && !failCr && requestedCode <= maxTrainCode) {
        rx[0] = failEq ? 0x11 : 0x77; rx[2] = 1;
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
        usb = (route.PACKAGE / "Tb710fuOtg/Tb710fuUsb3Phy.h").read_text(encoding="utf-8")
        scan = (route.PACKAGE / "Tb710fuOtg/Tb710fuDpScanout.h").read_text(encoding="utf-8")
        code = code.replace("@USB@", usb[usb.index("constexpr uint64_t kGccUsb"):usb.index("static bool waitBits(")])
        code = code.replace("@SCANOUT@", scan[scan.index("namespace DpScanout {"):])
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
