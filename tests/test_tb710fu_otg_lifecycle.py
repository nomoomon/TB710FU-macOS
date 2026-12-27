"""Replay the OTG worker's lifecycle and UCSI/PAN handoff with fake IOKit/MMIO."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / "package"

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <assert.h>
#include <string.h>
@PAN@
struct IOLock { bool held; };
static IOLock role, events, *gRoleLock = &role;
static void IOLockLock(IOLock *p) { assert(!p->held); p->held = true; }
static void IOLockUnlock(IOLock *p) { assert(p->held); p->held = false; }
enum { kRoleDevice, kRoleHost, kRoleBlocked, kMillisecondScale, THREAD_UNINT, THREAD_AWAKENED };
static uint32_t gLastUcsiStatus, gSsGuard;
static void *waiting;
static void IOLockWakeup(IOLock *p, void *channel, bool) {
    assert(p->held);
    if (waiting == channel) waiting = nullptr;
}
static void (*onMuxWait)();
static unsigned muxWaits;
static void IOLockSleep(IOLock *p, void *channel, int) {
    assert(p == &events && !role.held && onMuxWait && !waiting && ++muxWaits <= 3);
    waiting = channel;
    IOLockUnlock(p);
    onMuxWait();
    assert(!waiting);
    IOLockLock(p);
}
namespace DpCtrl {
@ROUTE@
static IOLock *routeLock() { return &events; }
@NOTIFY@
static void setHostReady(bool value) { assert(!role.held); gRoute.hostReady = value; }
static void setDeviceReady(bool value) { assert(!role.held); gRoute.deviceReady = value; }
}
static int gRoleWanted, gRoleApplied, gOtgMode = 1;
static bool gCableDetached, gDpReservedHost;
static unsigned gInactiveSamples;
@UCSI@
static constexpr uint32_t usb = 1u << 21, alt = 1u << 22;
static void plug(uint32_t flags, unsigned partner = 2) {
    tb710fu_otg_ucsi_update(1, !!(flags & usb), partner, (partner << 29) | (1u << 19) | flags);
}
static void pan(unsigned pin, unsigned orientation = 1, unsigned hpd = 0) {
    const bool shared = pin == 4 || pin == 6;
    tb710fu_dp_altmode_update(0, orientation, shared ? kAltmodeMuxUsb3Dp : kAltmodeMuxDp4Ln,
                              QCOM_ALTMODE_DP_SVID, pin, hpd, 0);
}
static unsigned waits, action, deadlines;
static QcomAltmode incoming;
static uint32_t ticket;
static void begin(unsigned pin) {
    incoming = {};
    incoming.pin_assignment = pin;
    incoming.mux_ctrl = pin == 4 ? kAltmodeMuxUsb3Dp : kAltmodeMuxDp4Ln;
    incoming.svid = QCOM_ALTMODE_DP_SVID;
    ticket = tb710fu_dp_altmode_begin(&incoming);
}
static void finish() { tb710fu_dp_altmode_finish(&incoming, ticket); }
static void clock_interval_to_deadline(unsigned ms, int, uint64_t *deadline) {
    assert(ms == 100 && role.held); *deadline = ++deadlines;
}
static int IOLockSleepDeadline(IOLock *p, void *channel, uint64_t deadline, int) {
    assert(channel == &gLastUcsiStatus && deadline == 1 && ++waits <= 3);
    IOLockUnlock(p);
    if (action == 1) tb710fu_otg_ucsi_update(0, 0, 0, 0);
    if (action == 2) plug(usb, 1);
    if (action == 3 && waits == 1) pan(3, 2);
    else if (action == 3) pan(5);
    if (action == 9) finish();
    else if (action >= 4) pan(action);
    IOLockLock(p);
    return action ? THREAD_AWAKENED : 0;
}
@SETTLE@
static int gUsb3Requested = 8;
static void barrier() {}
namespace Usb3Phy {
static struct { bool ready, reverse, combo; unsigned starts; } state;
static bool start(uint32_t *, bool invert, bool combo) {
    assert(!events.held && !role.held && !DpCtrl::gRoute.panPending);
    state.ready = true;
    state.reverse = invert; // simulated GPIO is normal
    state.combo = combo;
    ++state.starts;
    return true;
}
}
static bool compatible(bool reverse, bool dpOnly4Lane) {
    @SHARE@
    return true;
}
struct Mapping { uint32_t va[0x300 / 4]; };
static unsigned unmapped;
static void unmapMmio(Mapping &) { assert(!events.held && !role.held); ++unmapped; }
static int startMux(bool host, bool *withdrawn = nullptr) {
    Mapping gbl = {}, scratch = {};
    uint32_t *qs = nullptr;
    @SELECT@
    return gDpReservedHost ? 4 : dpLanes;
}
static int selectMux(unsigned event) {
    action = event; waits = deadlines = 0;
    IOLockLock(gRoleLock); settleInitialMuxLocked(); IOLockUnlock(gRoleLock);
    const bool host = gRoleWanted == kRoleHost;
    if (!host) return -1;
    bool withdrawn = false;
    const int lanes = gRoleApplied == kRoleHost ? 0 : startMux(host, gOtgMode == 1 ? &withdrawn : nullptr);
    return withdrawn ? -1 : lanes;
}
static void attach(uint32_t flags, unsigned partner = 2) {
    muxWaits = unmapped = 0; onMuxWait = nullptr;
    Usb3Phy::state = {};
    gRoleWanted = gRoleApplied = kRoleDevice;
    gCableDetached = false;
    DpCtrl::gRoute = {}; DpCtrl::gRoute.lock = &events;
    plug(flags, partner);
}
namespace Handoff {
static bool replug;
static int restoreResult, gOtgStage;
static int restoreDevice(bool repeater, bool controller) {
    assert(repeater && controller && !events.held && !role.held && unmapped == 2);
    if (replug) plug(usb | alt, 4);
    return restoreResult;
}
static int hostStartFailed(int, bool, bool) { assert(false); return -1; }
static bool switchDwc3Role(bool host, bool *withdrawn) {
    startMux(host, withdrawn);
    return !withdrawn || !*withdrawn;
}
static int enterHostMode(bool &withdrawn) {
    @ENTER@
    return kRoleHost;
}
static bool hostControllerActive() { return true; }
static void run() {
    const int targetRole = gRoleWanted;
    @HOSTWORK@
}
}
static void pendingTests() {
    const auto &phy = Usb3Phy::state;
    for (unsigned next = 3; next <= 4; ++next) {
        const unsigned old = 7 - next;
        const int expected = next == 3 ? 4 : 2;
        const unsigned functions[] = {usb | alt, 0u};
        for (unsigned flags : functions) {
            attach(flags); pan(old); begin(next);
            const auto &route = DpCtrl::gRoute;
            // The old raw sample still describes the opposite assignment.
            assert(altmode_dp_lanes(route.svid, route.orientation, route.mux, route.pin) == 6 - expected);
            assert(!DpCtrl::assignedLanes() && !DpCtrl::muxKnown());
            assert(selectMux(9) == expected && waits == 1 && deadlines == 1 && !muxWaits);
            assert(phy.starts == unsigned(expected == 2) && phy.combo == (expected == 2));
        }
        // The observation expires while the ACK is still being queued.
        attach(usb | alt); pan(old); begin(next); onMuxWait = finish;
        assert(selectMux(0) == expected && waits == 1 && deadlines == 1 && muxWaits == 1);
        assert(phy.starts == unsigned(expected == 2) && phy.combo == (expected == 2));
        // Or the PAN arrives after observation but before the final sample.
        attach(usb | alt); pan(old); deadlines = waits = 0;
        IOLockLock(gRoleLock); settleInitialMuxLocked(); IOLockUnlock(gRoleLock);
        assert(!waits && deadlines == 1);
        begin(next); onMuxWait = finish; Handoff::run();
        assert(gRoleApplied == kRoleHost && muxWaits == 1 && deadlines == 1);
        assert(gDpReservedHost == (expected == 4) && phy.starts == unsigned(expected == 2));
    }
    // A new enqueue got in before the first wake ran. A late completion
    // from the first one cannot release the second wait.
    attach(usb | alt); pan(4); begin(3);
    onMuxWait = [] {
        if (muxWaits == 1) {
            auto stale = incoming; auto serial = ticket;
            finish(); begin(4); tb710fu_dp_altmode_finish(&stale, serial);
            assert(DpCtrl::gRoute.panPending);
        } else finish();
    };
    assert(selectMux(0) == 2 && muxWaits == 2 && phy.combo && phy.starts == 1);
    attach(usb | alt); pan(3); begin(4);
    onMuxWait = [] { tb710fu_dp_altmode_update(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0); };
    assert(selectMux(0) == 0 && muxWaits == 1 && !gDpReservedHost && phy.combo);
    finish(); assert(!DpCtrl::muxKnown() && phy.starts == 1);
    for (unsigned i = 0; i < 4; ++i) {
        attach(usb | alt); pan(4); begin(3);
        Handoff::replug = i >= 2;
        Handoff::restoreResult = i == 3 ? -35 : 5;
        if (i == 1) onMuxWait = [] { plug(usb, 1); };
        else onMuxWait = [] { tb710fu_otg_ucsi_update(0, 0, 0, 0); };
        Handoff::run();
        assert(muxWaits == 1 && !phy.starts && Handoff::gOtgStage == Handoff::restoreResult);
        assert(gRoleApplied == (i == 3 ? kRoleBlocked : kRoleDevice));
        assert(gRoleWanted == (i == 2 ? kRoleHost : gRoleApplied));
        finish();
    }
    attach(usb | alt); pan(3); begin(4);
    onMuxWait = [] { plug(usb | alt, 4); finish(); };
    assert(selectMux(0) == 2 && muxWaits == 1 && phy.combo);
    // Force mode has no confirmed UFP. A missing UCSI report is not a
    // withdrawal, even when we must synchronize a local PAN enqueue.
    gOtgMode = 2;
    attach(0); gLastUcsiStatus = 0; gRoleWanted = kRoleHost;
    Handoff::run();
    assert(gRoleApplied == kRoleHost && phy.starts == 1 && !phy.combo);
    attach(0); gLastUcsiStatus = 0; gRoleWanted = kRoleHost;
    pan(3); begin(4); onMuxWait = finish;
    Handoff::run();
    assert(gRoleApplied == kRoleHost && muxWaits == 1 && phy.starts == 1 && phy.combo);
    gOtgMode = 1;
}
static void comboTests() {
    const auto &phy = Usb3Phy::state;
    for (unsigned pin = 3; pin <= 6; ++pin) {
        attach(usb | alt, pin > 4 ? 4 : 2);
        assert(selectMux(0) == 0 && waits == 1 && deadlines == 1);
        assert(phy.starts == 1 && phy.combo && !phy.reverse);
        gRoleApplied = kRoleHost;
        pan(pin, 0);
        const bool four = DpCtrl::assignedLanes() == 4;
        assert(four == (pin == 3 || pin == 5));
        pan(pin, 0, 1);
        assert(DpCtrl::gRoute.hpd && DpCtrl::assignedLanes() == (four ? 4 : 2));
        assert(compatible(false, four) == !four && !compatible(true, four));
        pan(pin, 0, 0);
        assert(!DpCtrl::gRoute.hpd && DpCtrl::assignedLanes() == (four ? 4 : 2));
        assert(!gDpReservedHost && phy.starts == 1);
    }
    attach(usb | alt); assert(selectMux(4) == 2 && phy.combo);
    attach(usb | alt); assert(selectMux(5) == 4 && !phy.starts);
    attach(usb); assert(selectMux(0) == 0 && phy.ready && !phy.combo);
    attach(0); assert(selectMux(0) == 0 && phy.ready && !phy.combo);
    attach(alt); assert(selectMux(0) == 4 && !phy.starts);
    attach(usb | alt); assert(selectMux(1) == -1 && !phy.starts);
    attach(usb | alt); assert(selectMux(2) == -1 && !phy.starts);
    // Status may change after the settle window, before the PHY starts.
    for (unsigned partner = 0; partner < 8; ++partner) {
        attach(usb | alt, partner);
        startMux(true);
        assert(phy.combo == (partner == 2 || partner == 4));
    }
    attach(usb | alt); gLastUcsiStatus &= ~(1u << 19);
    startMux(true); assert(!phy.combo);
    attach(usb | alt); startMux(false); assert(!phy.starts);
    gOtgMode = 2;
    attach(usb | alt); gRoleWanted = kRoleHost; // forced by otgWorker, not UCSI
    assert(selectMux(0) == 0 && phy.ready && !phy.combo && !deadlines);
    gOtgMode = 1;
    gUsb3Requested = 0;
    attach(usb | alt); assert(selectMux(0) == 0 && !phy.starts);
    gUsb3Requested = 2;
    attach(usb); assert(selectMux(0) == 0 && phy.reverse && !phy.combo);
    gUsb3Requested = 5;
    attach(usb); assert(selectMux(0) == 0 && phy.combo);
}
static void muxTests() {
    attach(usb); assert(selectMux(0) == 0 && !waits);
    attach(alt); assert(selectMux(0) == 4 && !waits);
    attach(0); assert(selectMux(0) == 0 && waits == 1);
    attach(usb | alt); assert(selectMux(5) == 4 && waits == 1);
    attach(usb | alt, 4); assert(selectMux(4) == 2 && waits == 1);
    attach(usb | alt); pan(3, 0); assert(selectMux(0) == 4 && !waits);
    attach(usb | alt); pan(6); assert(selectMux(0) == 2 && !waits);
    attach(usb | alt); assert(selectMux(0) == 0 && waits == 1);
    pan(3); assert(!gDpReservedHost); // late PAN cannot take over a running PIPE
    attach(usb | alt); tb710fu_dp_altmode_update(0, 1, kAltmodeMuxUsb3Only, 0, 0, 0, 0);
    assert(selectMux(3) == 4 && waits == 2 && deadlines == 1);
    attach(usb | alt); assert(selectMux(1) == -1 && gCableDetached);
    attach(usb | alt); assert(selectMux(2) == -1 && !gCableDetached);
    attach(usb | alt); gRoleApplied = kRoleHost; assert(selectMux(5) == 0 && !deadlines);
    attach(usb | alt); gOtgMode = 2; assert(selectMux(5) == 0 && !deadlines);
    gOtgMode = 1;
}
struct OSObject {
    int refs = 1;
    void retain() { ++refs; }
    void release() { assert(refs > 0); --refs; }
};
using IORegistryEntry = OSObject;
struct OSDictionary : OSObject {};
struct OSIterator : OSObject { int pos = 0; OSObject *getNextObject(); };
static const int gIOServicePlane = 1;
static unsigned drains, restores, terms;
struct IOService : OSObject {
    IOService *parent = nullptr;
    bool dead = false, stopOnPower = false;
    unsigned busy = 0, idle = 0, power = 0, priv = 0;
    static OSDictionary *serviceMatching(const char *) { static OSDictionary d; d.retain(); return &d; }
    static OSIterator *getMatchingServices(OSDictionary *) {
        static OSIterator it; it.retain(); it.pos = 0; return &it;
    }
    IOService *getProvider() { return parent; }
    IORegistryEntry *copyParentEntry(int) { if (parent) parent->retain(); return parent; }
    bool isInactive() { return dead; }
    void setIdleTimerPeriod(int) { ++idle; }
    unsigned getPowerState() { return power ? 3 : 0; }
    void changePowerStateTo(int) { ++power; if (stopOnPower) dead = true; }
    void changePowerStateToPriv(int) { ++priv; }
    unsigned getBusyState() { return busy; }
    int getRetainCount() { return refs; }
    bool terminate() { ++terms; dead = true; parent = nullptr; return true; }
    unsigned getInstanceCount() { return 1; }
};
static IOService nub, ctrl, hub, foreign, ports[6], *gHostCtrl = &ctrl, *gHostNub = &nub, *gXhciMeta = &ctrl;
OSObject *OSIterator::getNextObject() { return pos < 6 ? &ports[pos++] : nullptr; }
#define OSDynamicCast(t,o) static_cast<t *>(o)
#define OSSafeReleaseNULL(o) do { if (o) (o)->release(); (o) = nullptr; } while (0)
@PIN@
static uint32_t regs[400], *op = regs + 8;
static struct { uint32_t *va; } gXhciRegs = {regs};
struct Tb710fuUsbHostNub { static void route(void *) { ++drains; } };
static bool hostNubIdle() { return !ctrl.parent && !ctrl.busy; }
static int restoreDevice(bool, bool) { assert(!gHostCtrl && drains); ++restores; return 5; }
static unsigned sleeps, detachAt, replugAt;
static void IOSleep(int) {
    ++sleeps;
    if (sleeps == detachAt) { ctrl.busy = 0; ctrl.parent = nullptr; }
    if (sleeps == replugAt) plug(usb);
}
@LEAVE@
static int gOtgStage;
static void workerExit() {
    const int targetRole = gRoleWanted;
    assert(targetRole == kRoleDevice && gRoleApplied == kRoleHost);
    @EXIT@
}
static void updateHostTelemetry() { assert(!role.held); }
static unsigned idleSamples, enumerationTicks, samples, telemetryTicks;
static bool workerTick() {
    const bool host = true;
    IOLockLock(gRoleLock);
    bool normal = false;
    do {
        @TICK@
            normal = true;
        }
    } while (false);
    IOLockUnlock(gRoleLock);
    return normal;
}
static void portTests() {
    ctrl.parent = &nub; hub.parent = &ctrl;
    ports[0].parent = &ctrl; ports[1].parent = &hub;
    ports[2].parent = &foreign; ports[3].parent = &hub; ports[3].dead = true;
    ports[4].parent = &ctrl; ports[4].stopOnPower = true;
    pinUsbPortsOn();
    assert(ports[0].priv == 1 && ports[1].priv == 1);
    assert(!ports[2].idle && !ports[3].idle && !ports[4].priv && !ports[5].idle);
    hub.dead = true; ports[1].power = 0; pinUsbPortsOn(); assert(!ports[1].power);
    ctrl.dead = true; ports[0].power = 0; pinUsbPortsOn(); assert(!ports[0].power);
    assert(ctrl.refs == 1 && hub.refs == 1 && foreign.refs == 1);
    for (auto &p : ports) assert(p.refs == 1);
}
static void lifecycleTests() {
    ctrl.parent = &nub; regs[0] = 32; op[0] = op[1] = 1;
    uint32_t &p1 = op[0x400 / 4], &p2 = op[0x410 / 4];
    attach(usb); gRoleApplied = kRoleHost;
    // A host error bit alone is not evidence of IOService termination.
    op[1] |= 1u << 2;
    assert(workerTick() && gRoleWanted == kRoleHost && !drains && !terms);
    ctrl.dead = true; gSsGuard = 1; DpCtrl::gRoute.hostReady = true;
    assert(!workerTick() && !gSsGuard && !DpCtrl::gRoute.hostReady);
    tb710fu_otg_ucsi_update(0, 0, 0, 0);
    p1 = 1; workerTick(); workerTick(); assert(gRoleWanted == kRoleHost);
    p1 = 0; p2 = 2; workerTick(); workerTick(); assert(gRoleWanted == kRoleHost);
    p2 = 0; Usb3Phy::state.ready = true; workerTick(); workerTick(); assert(gRoleWanted == kRoleHost);
    p2 = 0x0e0002b0; workerTick(); plug(usb); workerTick(); assert(gRoleWanted == kRoleHost);
    tb710fu_otg_ucsi_update(0, 0, 0, 0);
    workerTick(); plug(usb); tb710fu_otg_ucsi_update(0, 0, 0, 0);
    workerTick(); assert(gRoleWanted == kRoleHost); workerTick(); assert(gRoleWanted == kRoleDevice);
    sleeps = 0; replugAt = 3;
    workerExit();
    assert(gOtgStage == 20 && !terms && !drains && !restores && ctrl.refs == 1);
    assert(gRoleApplied == kRoleHost && gRoleWanted == kRoleHost && !DpCtrl::gRoute.hostReady);
}
// Separate processes for a delayed detach and a timeout. A blocked handoff
// cannot be retried by simply calling leaveHostMode again.
static void detachTest(bool timeout) {
    ctrl.parent = &nub; regs[0] = 32; op[0] = op[1] = 1;
    attach(usb); gRoleApplied = kRoleHost;
    ctrl.dead = true; ctrl.busy = 1;
    tb710fu_otg_ucsi_update(0, 0, 0, 0);
    workerTick(); assert(gRoleWanted == kRoleHost); workerTick(); assert(gRoleWanted == kRoleDevice);
    detachAt = timeout ? 0 : 16;
    workerExit();
    if (timeout) {
        assert(gOtgStage == -32 && gRoleApplied == kRoleBlocked && gRoleWanted == kRoleBlocked);
        assert(!terms && !drains && !restores && ctrl.refs == 1 && op[0] == 1);
        assert(gHostCtrl == &ctrl && !DpCtrl::gRoute.deviceReady && !DpCtrl::gRoute.hostReady);
        ctrl.busy = 0; ctrl.parent = nullptr;
        plug(usb); tb710fu_otg_ucsi_update(0, 0, 0, 0); plug(usb);
        assert(gRoleApplied == kRoleBlocked && gRoleWanted == kRoleBlocked && gOtgStage == -32);
        assert(gHostCtrl == &ctrl && ctrl.refs == 1 && !terms && !drains && !restores);
        return;
    }
    assert(gOtgStage == 5 && !terms && drains == 1 && restores == 1 && !ctrl.refs);
    assert(gRoleApplied == kRoleDevice && gRoleWanted == kRoleDevice && DpCtrl::gRoute.deviceReady);
    assert(!op[0] && !gHostCtrl);
    plug(usb); assert(gRoleWanted == kRoleHost);
    ctrl = {}; ctrl.parent = &nub; gHostCtrl = &ctrl; gRoleWanted = kRoleDevice;
    assert(leaveHostMode() == 5 && terms == 1 && drains == 2 && restores == 2 && !ctrl.refs);
}
int main(int argc, char **argv) {
    assert(argc == 2);
    if (!strcmp(argv[1], "mux")) muxTests();
    if (!strcmp(argv[1], "combo")) comboTests();
    if (!strcmp(argv[1], "pending")) pendingTests();
    if (!strcmp(argv[1], "ports")) portTests();
    if (!strcmp(argv[1], "lifecycle")) lifecycleTests();
    if (!strcmp(argv[1], "delayed")) detachTest(false);
    if (!strcmp(argv[1], "blocked")) detachTest(true);
}
"""


def harness(otg, dp, pan):
    def part(src, start, end):
        pos = src.index(start)
        return src[pos:src.index(end, pos)]

    code = HARNESS.replace("@PAN@", part(pan, "#define QCOM_ALTMODE_DP_SVID", "static inline void altmode_put32"))
    code = code.replace("@ROUTE@", part(dp, "struct Route {", "static IOLock *routeLock()"))
    code = code.replace("@NOTIFY@", part(dp, "static void queueLocked(", "static void requestOutput("))
    code = code.replace("@UCSI@", part(otg, 'extern "C" void tb710fu_otg_ucsi_update(',
                                     'extern "C" void tb710fu_dp_display_power('))
    code = code.replace("@SETTLE@", part(otg, "static void settleInitialMuxLocked()", "static void otgWorker"))
    code = code.replace("@SELECT@", part(otg, "const int usb3Mode = host ?", "if (!host && Usb3Phy::state.suspendAfterStart)"))
    code = code.replace("@ENTER@", part(otg, "if (!switchDwc3Role(true,", "gOtgStage = 14;"))
    code = code.replace("@HOSTWORK@", part(otg, "if (targetRole == kRoleHost && gRoleApplied != kRoleHost) {",
                                          " else if (targetRole == kRoleDevice && gRoleApplied == kRoleHost)"))
    phy = (PACKAGE / "Tb710fuOtg/Tb710fuDpPhy.h").read_text(encoding="utf-8")
    code = code.replace("@SHARE@", part(phy, "const bool sharing = Usb3Phy::state.ready;", "if (!ensureMapped())"))
    code = code.replace("@PIN@", part(otg.split("static MmioRegion gGicDist = {};", 1)[1],
                                      "\n", "static void updateHostTelemetry()"))
    code = code.replace("@LEAVE@", part(otg, "static bool waitForPortDisconnect(", "// v19 hardware:"))
    code = code.replace("@EXIT@", part(otg, "if (targetRole == kRoleDevice && gRoleApplied == kRoleHost) {",
                                       "\n        updateHostTelemetry();"))
    return code.replace("@TICK@", part(otg, "if (gRoleWanted == gRoleApplied) {", "if (host && gDpReservedHost"))


class OtgLifecycleTest(unittest.TestCase):
    def test_otg(self):
        code = harness(*[(PACKAGE / path).read_text(encoding="utf-8") for path in (
            "Tb710fuOtg/Tb710fuOtg.cpp", "Tb710fuOtg/Tb710fuDp.h", "Tb710fuPower/QcomAltmode.h")])
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "otg.cpp"
            src.write_text(code, encoding="utf-8")
            exe = src.with_suffix(".exe")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            for scene in ("mux", "combo", "pending", "ports", "lifecycle", "delayed", "blocked"):
                with self.subTest(scene=scene):
                    subprocess.run([str(exe), scene], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
