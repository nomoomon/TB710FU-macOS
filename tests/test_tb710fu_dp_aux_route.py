"""Replay native DP discovery, route notifications and teardown with fake MMIO."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


PACKAGE = Path(__file__).resolve().parents[1] / "package"

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
struct MmioRegion {};
struct IOLock { bool held; };
static void IOLockLock(IOLock *p) { assert(!p->held); p->held = true; }
static void IOLockUnlock(IOLock *p) { assert(p->held); p->held = false; }
static void IOLockWakeup(IOLock *, bool *, bool) {}
static IOLock hardware, events;
@STATE@
static IOLock *routeLock() { return &events; }
@ROUTE@
static unsigned transfers, polls, delays, claims, restores, returns, starts;
static unsigned revokeAt, irqAt;
static unsigned resets, unplugPoll;
static unsigned lateWaits, lateReply, lateDetach;
static bool needsReset, unplugOnTimeout, irqOnTimeout;
static unsigned sleeps, relockWaits, probes, headerSize, header[4];
static void (*duringWait)();
static uint32_t expectedGo;
static uint32_t auxControl;
static int result;
static bool restored, cancelClaim, stopped, edidFails, teardownOnly;
static uint32_t status[64];
static uint8_t revision[64];
static void cable(uint8_t orientation = 1, uint8_t hpd = 1, uint8_t irq = 0) {
    notify(0, orientation, kAltmodeMuxDp4Ln, QCOM_ALTMODE_DP_SVID, 3, hpd, irq);
}
static uint32_t (*tb710fu_cdc_usb_session)();
// Mock only the transport here. test_tb710fu_dp_wcd also links the real one.
static int tb710fu_dp_aux_claim(uint32_t reverse, bool (*current)()) {
    assert(hardware.held && !events.held && !gDp.auxClaimed && current());
    assert(reverse == gDp.orientation && transfers == 22 && probes == 15 && !claims);
    ++claims;
    if (cancelClaim) { cable(1, 0); assert(!current()); }
    return result;
}
static bool tb710fu_dp_aux_restore() {
    assert(hardware.held && !events.held && stopped && gDp.auxClaimed);
    ++restores;
    return restored;
}
static const char *tb710fu_dp_aux_status() { return "mock"; }
static int tb710fu_dp_aux_run(uint32_t, bool (*)(), unsigned, bool) { assert(false); return 0; }
static int tb710fu_dp_aux_run_policy(uint32_t, bool (*)(), unsigned, bool, unsigned) { assert(false); return 0; }
static void tb710fu_cdc_reclaim_from_host() {
    assert(stopped && (!claims || !result || restores));
    ++returns;
}
namespace DpPhy {
static struct { bool rail, auxReady, pllReady, dpOnly4Lane; } gPhy;
static void readAuxConfig(uint32_t *p) { p[1] = 0x13; }
static void powerOff() { assert(!gPhy.auxReady || stopped); gPhy = {}; }
}
namespace DpScanout {
static void stop() {}
static unsigned frameCount() { return 0; }
static struct { unsigned fbW, fbH; } gScanout;
}
struct sysctl_oid {};
struct sysctl_req { const char *gate; };
static int sysctl_handle_string(sysctl_oid *, char *buf, size_t n, sysctl_req *req) {
    assert(!hardware.held && !events.held && strlen(buf) < n-1);
    assert(strstr(buf, req->gate));
    if (strncmp(buf, "seq=", 4) && strncmp(buf, "transport=", 10))
        assert(strstr(buf, " link=(") && strstr(buf, " fb=0x0)"));
    return 0;
}
@STATUS@
@TRIAL@
static void wcdStatus(const char *expected) {
    sysctl_req req = {expected};
    assert(!dpWcdStatusSysctl(nullptr, nullptr, 0, &req));
}
static void snapshot(const char *gate) {
    sysctl_req req = {gate};
    assert(!dpStatusSysctl(nullptr, nullptr, 0, &req));
}
static void diagnostic(const char *expected) {
    sysctl_req req = {expected};
    assert(!dpAuxDiagSysctl(nullptr, nullptr, 0, &req));
}
static void auxClearHwIrq() {}
static void wr(uint32_t reg, uint32_t value) {
    assert(!stopped && hardware.held && !events.held);
    if (teardownOnly) assert(reg == kAux + kRegAuxCtrl && !value);
    if (reg == kAux + kRegAuxData && value != 0x80000001u) {
        if (value & 0x80000000u) headerSize = 0;
        if (headerSize < 4) header[headerSize++] = (value >> 8) & 0xff;
    }
    if (reg == kAux + kRegAuxCtrl && value) {
        assert(hardware.held && value == (auxControl ^ 2u));
        if (value & 2u) assert(routeCurrent() && (!status[transfers-1] || status[transfers-1] == kIntrTimeout));
        else ++resets;
        auxControl = value;
    }
    if (reg == kAux + kRegAuxCtrl && !value) stopped = true;
    if (reg == kAux + kRegAuxTransCtrl && (value & 0x200u)) {
        assert(value == expectedGo && transfers < 64 && headerSize == 4);
        if (header[3] == 0) {
            assert(value == 0x200u && header[0] == 0x10 && !header[1] && !header[2]);
            assert(++probes == sleeps);
        }
        if (needsReset) status[transfers] = resets ? kIntrAuxDone : kIntrTimeout;
        ++transfers;
    }
    if (reg == kAhb + kRegIntrStatus && value == (kIntrTimeout << 1)) {
        if (unplugOnTimeout) cable(1, 0);
        if (irqOnTimeout) cable(1, 1, 1);
    }
}
static uint32_t rd(uint32_t reg) {
    assert(!stopped && !teardownOnly && hardware.held && !events.held);
    if (reg == kAux + kRegAuxCtrl) return auxControl;
    if (reg == kAux + kRegAuxPhyIntSt) return 0;
    if (reg == kAux + kRegAuxData) return uint32_t(revision[transfers-1]) << 8;
    assert(reg == kAhb + kRegIntrStatus);
    return status[transfers-1];
}
[[maybe_unused]] static void IOSleep(unsigned ms) {
    if (ms == 100) {
        assert(!hardware.held && !events.held && !stopped && ++relockWaits <= 15);
        if (duringWait) duringWait();
        return;
    }
    if (ms == 5) {
        assert(hardware.held && !events.held && !stopped);
        ++lateWaits;
        if (lateWaits == lateReply) status[transfers-1] = kIntrAuxDone;
        if (lateWaits == lateDetach) cable(1, 0);
        return;
    }
    assert(ms == 150 && !hardware.held && !events.held && !stopped);
    assert(++sleeps <= (gDp.auxClaimed ? 30u : 15u));
    if (duringWait) duringWait();
}
static void IODelay(unsigned us) {
    if (us == 100) { if (++polls == unplugPoll) cable(1, 0); return; }
    if (us == 1100) { assert(auxControl == 0x83u); return; }
    assert(us == 1000);
    ++delays;
    if (delays == revokeAt) cable(1, 0);
    if (delays == irqAt) cable(1, 1, 1);
}
@READ@
@STABLE@
@STOP@
static void runBringupLocked(uint8_t lanes, bool hostReady) {
    assert(hardware.held && lanes == (hostReady ? 2 : 4));
    assert(gDp.auxClaimed == (gDp.trial >= 40 && gDp.trial % 10 != 0 && gDp.trial % 10 != 5));
    ++starts;
    [[maybe_unused]] const bool reverse = gDp.orientation == 1;
    gDp.mapped = true;
    gDp.borrowedCdc = !hostReady;
    DpPhy::gPhy.rail = DpPhy::gPhy.auxReady = true;
    stopped = false;
@DISCOVER@
    gDp.stage = edidFails ? -3 : 4;
    gDp.lastErr = edidFails ? -110 : 0;
}
static bool configureVideoOutput(const ModeTiming &, bool, bool) {
    gDp.lastErr = -121;
    return false;
}
static void work() {
    assert(gRoute.pending);
    do {
@WORK@
    } while (false);
}
static void reset() {
    assert(!hardware.held && !events.held && !gDp.auxClaimed);
    gDp = {}; gRoute = {}; DpPhy::gPhy = {};
    gDp.lock = &hardware; gRoute.lock = &events;
    gRoute.noUsb = gRoute.deviceReady = true;
    transfers = polls = delays = claims = restores = returns = starts = revokeAt = irqAt = 0;
    resets = unplugPoll = 0; auxControl = 0x81u;
    lateWaits = lateReply = lateDetach = 0;
    sleeps = relockWaits = probes = headerSize = 0; duringWait = nullptr;
    memset(revision, 0, sizeof(revision));
    needsReset = unplugOnTimeout = irqOnTimeout = false;
    expectedGo = 0x200u;
    restored = true; cancelClaim = stopped = edidFails = teardownOnly = false;
    result = 1;
    for (auto &s : status) s = kIntrTimeout;
}
// The work loop is serialized. At ACK enqueue we can still race a DP
// timeout, an already woken worker, or an independent disconnect.
namespace DpCtrl { using ::notify; using ::beginPan; }
static IOLock role, *gRoleLock = &role;
static uint32_t gLastUcsiStatus;
static unsigned acks, wakes;
static bool sending, reject;
static void (*atAck)();
static void IOLockWakeup(IOLock *lock, uint32_t *channel, bool) {
    assert(!sending && lock == &role && role.held && channel == &gLastUcsiStatus);
    ++wakes;
}
@BRIDGE@
static int tb710fu_power_link_send(void *, const uint8_t *ack, uint32_t len) {
    uint8_t expected[24];
    assert(!role.held && !events.held && !hardware.held);
    assert(len == altmode_ack_request(expected, 0) && !memcmp(expected, ack, len));
    ++acks;
    sending = true;
    if (atAck) atAck();
    sending = false;
    return reject ? -1 : 0;
}
static struct {
    bool wasUp, ucsiEnabled;
    QcomAltmode altmode;
    void *link;
} battery;
static void receive(unsigned orientation, bool irq = false, unsigned hooks = 7,
                    unsigned op = kAltmodeOpNotify, unsigned length = 32) {
    auto *self = &battery;
    auto tb710fu_dp_altmode_update = hooks & 1 ? ::tb710fu_dp_altmode_update : nullptr;
    auto tb710fu_dp_altmode_begin = hooks & 2 ? ::tb710fu_dp_altmode_begin : nullptr;
    auto tb710fu_dp_altmode_finish = hooks & 4 ? ::tb710fu_dp_altmode_finish : nullptr;
    uint8_t data[32] = {};
    altmode_put32(data, QCOM_ALTMODE_OWNER);
    altmode_put32(data + 8, (QCOM_ALTMODE_DP_SVID << 16) | op);
    data[13] = orientation; data[14] = kAltmodeMuxUsb3Dp;
    data[20] = 4 | 0x40 | (irq ? 0x80 : 0);
    do {
@INBOX@
    } while (false);
}
static void ackTests() {
    reset();
    battery.ucsiEnabled = true; receive(0);
    battery.wasUp = true; battery.ucsiEnabled = false; receive(0);
    battery.ucsiEnabled = true; receive(0, false, 7, kAltmodeOpNotify, 31);
    receive(0, false, 7, kAltmodeOpWriteReq);
    assert(!acks && !wakes && !gRoute.count && !battery.altmode.notifies);
    for (unsigned hooks = 0; hooks < 8; ++hooks) {
        reset(); acks = wakes = 0;
        receive(1, false, hooks);
        bool bound = (hooks & 1) || (hooks & 6) == 6;
        assert(acks == 1 && wakes == unsigned(bound) && gRoute.count == unsigned(bound));
        assert(gRoute.pending == bound && !gRoute.panPending);
    }
    // Replay the old, combined-only delivery order as a control. At the
    // actual enqueue boundary the old AUX orientation is still usable.
    reset(); acks = wakes = 0;
    gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    receive(0, false, 1); status[0] = kIntrAuxDone; work();
    atAck = [] { assert(routeCurrent() && !gRoute.orientation && wakes == 1); };
    receive(1, false, 1);
    assert(acks == 2 && wakes == 2 && gRoute.count == 2 && gRoute.orientation);
    atAck = nullptr;
    for (unsigned failure = 0; failure < 2; ++failure) {
        reset(); acks = wakes = 0; reject = failure;
        gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
        receive(0); status[0] = kIntrAuxDone; work();
        assert(routeCurrent() && starts == 1 && gDp.stage == 4);
        atAck = [] { assert(routeCurrent() && !gRoute.pending && wakes == 1); };
        receive(0);
        assert(!gRoute.pending && wakes == 2 && gRoute.count == 2);
        atAck = [] {
            assert(!routeCurrent() && wakes == 2 && !gRoute.orientation);
            // A worker already past its sleep must not consume a queued
            // scanout retry or run the replacement before the ACK.
            work();
            assert(gRoute.pending && starts == 1 && !hardware.held && !events.held);
        };
        setAvailable(gRoute.suspended, false, true, true);
        receive(1);
        assert(acks == 3 && wakes == 3 && gRoute.count == 3 && gRoute.orientation);
        assert(!gRoute.panPending && gRoute.retrain && !gRoute.retryScanout);
        status[1] = kIntrAuxDone; work();
        assert(gDp.orientation && starts == 2 && gDp.stage == 4);
        atAck = [] { assert(!routeCurrent() && !gRoute.pending && wakes == 3); };
        receive(1, true);
        assert(acks == 4 && wakes == 4 && gRoute.count == 4 && gRoute.irq && gRoute.retrain);
        atAck = nullptr;
    }
    reject = false;
    // A later notification or disconnect must win over a stale completion.
    auto pan = battery.altmode;
    auto old = tb710fu_dp_altmode_begin(&pan);
    auto newer = tb710fu_dp_altmode_begin(&pan);
    tb710fu_dp_altmode_finish(&pan, old);
    assert(gRoute.panPending && wakes == 4);
    tb710fu_dp_altmode_update(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0);
    tb710fu_dp_altmode_finish(&pan, newer);
    assert(!gRoute.panPending && !gRoute.hpd && wakes == 5 && gRoute.count == 5);

    // Let the actual 150 ms wait finish before the sender returns.
    reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    receive(0);
    static uint32_t serial;
    duringWait = [] {
        battery.altmode.orientation = 1;
        serial = tb710fu_dp_altmode_begin(&battery.altmode);
    };
    work();
    assert(transfers == 7 && !probes && gDp.lastErr == -19 && gRoute.panPending);
    assert(!gRoute.pending && !gRoute.orientation && starts == 1);
    tb710fu_dp_altmode_finish(&battery.altmode, serial);
    duringWait = nullptr; status[7] = kIntrAuxDone; work();
    assert(starts == 2 && transfers == 8 && gDp.orientation == 1 && gDp.stage == 4);
}
int main() {
    assert(validTrial(0) && validTrial(10) && validTrial(82) && !validTrial(15) && !validTrial(-1));
    ackTests();
    reset(); wcdStatus("transport=geni-se3 auto=1 seq=0 orient=0 tried=0 result=0 held=0 reason=none");
    // The powered adapter is slow to answer. Its first ACK has a zero REV,
    // the second has a valid REV, and only then can we read its whole block.
    reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, 0, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
    status[7] = status[8] = status[9] = kIntrAuxDone;
    revision[8] = 0x14;
    work();
    assert(sleeps == 2 && probes == 2 && transfers == 10 && gDp.stage == 4);
    diagnostic("orient=0 reads16=8 retries16=7 probes1=2 silent=0 timeout_only=7");
    diagnostic("irq_or=0x00000208 read_irq=0x00000008 probe_irq=0x00000008 probe_rc=1 rev=0x14 zero_rev=1");
    assert(header[3] == 15 && resets == 6 && !claims && !returns && starts == 1);
    reset(); cable(); status[21] = status[22] = kIntrAuxDone; revision[21] = 0x12; work();
    assert(sleeps == 15 && probes == 15 && transfers == 23 && gDp.stage == 4 && !claims);
    reset(); cable(); for (unsigned i = 7; i < 22; ++i) status[i] = kIntrAuxDone;
    work(); assert(sleeps == 15 && probes == 15 && transfers == 22 && !claims && gDp.lastErr == -60);
    diagnostic("probe_irq=0x00000008 probe_rc=1 rev=0x00 zero_rev=15");
    assert(!gRoute.pending && !gDp.discovery.switchAttempted);
    reset(); cable(); status[7] = 0; status[8] = kIntrAuxErr; work();
    assert(probes == 2 && polls == 500 && resets == 7 && gDp.lastErr == -5 && !claims);
    diagnostic("probes1=2 silent=1 timeout_only=7 irq_or=0x08000200");
    diagnostic("probe_irq=0x08000000 probe_rc=-5");
    reset(); cable(); status[7] |= kIntrAuxDone; work();
    assert(probes == 1 && transfers == 8 && gDp.lastErr == -60 && !claims);
    assert(!gRoute.pending && !gDp.discovery.switchAttempted);
    reset(); cable(); status[7] = kIntrAuxDone; revision[7] = 0x14; status[8] = kIntrWrongAddr;
    work(); assert(probes == 1 && transfers == 9 && gDp.lastErr == -5 && !claims);
    reset(); cable(); status[7] = kIntrAuxDone; revision[7] = 0x14; status[9] |= kIntrAuxDone;
    work(); assert(probes == 1 && transfers == 15 && resets == 11 && gDp.lastErr == -60 && !claims);

    // A pending detach, retrain or replacement must survive the old pass.
    reset(); cable(); duringWait = [] { cable(1, 0); }; work();
    assert(!probes && transfers == 7 && gDp.lastErr == -19 && gRoute.pending && gRoute.retrain);
    work(); assert(gDp.stage == 0 && starts == 1 && returns == 1);
    reset(); cable(); duringWait = [] { cable(1, 1, 1); }; work();
    assert(!probes && transfers == 7 && gDp.lastErr == -19 && gRoute.pending && gRoute.retrain);
    // Pin D stays connected. A flip alone invalidates the in-flight wait.
    reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, 0, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
    duringWait = [] {
        assert(gDp.hpdState && !gDp.orientation);
        atAck = [] { assert(!routeCurrent() && !gRoute.orientation && !gRoute.pending); };
        receive(1);
        atAck = nullptr;
        teardownOnly = true;
    };
    work();
    assert(stopped && sleeps == 1 && !probes && transfers == 7 && gDp.lastErr == -19);
    assert(gRoute.hpd && gRoute.orientation == 1 && gRoute.pending && gRoute.retrain);
    teardownOnly = false; duringWait = nullptr; status[7] = kIntrAuxDone; work();
    assert(starts == 2 && transfers == 8 && gDp.orientation == 1 && gDp.hpdState && gDp.stage == 4);
    diagnostic("seq=2 ");
    diagnostic("orient=1 reads16=1 retries16=0 probes1=0 silent=0 timeout_only=0");
    assert(!gRoute.pending && !gRoute.retrain && !stopped && !claims && !returns);
    reset(); cable(); duringWait = [] { cable(1, 0); cable(); }; work();
    assert(!probes && transfers == 7 && gRoute.pending && gRoute.retrain);
    status[7] = kIntrAuxDone; work();
    assert(starts == 2 && transfers == 8 && gDp.stage == 4 && !gRoute.pending);
    reset(); cable(); duringWait = [] { setAvailable(gRoute.deviceReady, false, false); }; work();
    assert(!probes && stopped && returns == 1 && !gDp.stage && !gDp.lastErr);
    reset(); cable(); duringWait = [] {
        setAvailable(gRoute.suspended, true, false);
        setAvailable(gRoute.suspended, false, true, true);
    }; work();
    assert(!probes && stopped && !gDp.stage && !gDp.lastErr && gRoute.pending && gRoute.retrain);
    status[7] = kIntrAuxDone; work(); assert(starts == 2 && gDp.stage == 4 && transfers == 8);
    reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, 0, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
    duringWait = [] { setAvailable(gRoute.hostReady, false, false); }; work();
    assert(!probes && stopped && transfers == 7 && !gDp.stage && !gDp.lastErr && !returns);
    // Same shared USB3 + DP route as the failed capability read. The sink
    // cannot reply until the controller has completed a reset pulse.
    reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, 0, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
    needsReset = true; work();
    assert(transfers == 2 && resets == 1 && delays == 1 && !polls && gDp.stage == 4);
    assert(auxControl == 0x81u && !claims && !returns);
    reset(); cable(); unplugOnTimeout = true; work();
    assert(transfers == 1 && !resets && !claims && gDp.lastErr == -19);
    reset(); cable(); irqOnTimeout = true; work();
    assert(transfers == 1 && !resets && !claims && gDp.lastErr == -19);
    reset(); cable(); status[0] = kIntrAuxDone; work();
    IOLockLock(&hardware);
    uint8_t buf[16] = {};
    assert(auxDpcdRead(0x202, buf, 6) == -11 && !resets);
    assert(auxTransferOnce(true, false, 0, buf, 16, false, false) == -60 && !resets);
    expectedGo = 0x300u;
    assert(auxTransferOnce(false, true, 0x50, buf, 16, false, false) == -60 && !resets);
    IOLockUnlock(&hardware);
    reset(); gRoute.suspended = true;
    gRoute.deviceReady = gRoute.noUsb = false;
    notify(0, 0, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
    snapshot("gate=(host=0 device=0 nousb=0 sleep=1 pending=1 lanes=2)");
    work(); assert(!starts && !transfers);
    setAvailable(gRoute.hostReady, true, true); work(); assert(!starts);
    snapshot("gate=(host=1 device=0 nousb=0 sleep=1 pending=0 lanes=2)");
    status[0] = kIntrAuxDone;
    setAvailable(gRoute.suspended, false, true, true); work();
    assert(starts == 1 && transfers == 1 && !returns);
    notify(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0); work();
    assert(!gDp.stage && !returns && !DpPhy::gPhy.rail);
    snapshot("gate=(host=1 device=0 nousb=0 sleep=0 pending=0 lanes=0)");
    notify(0, 1, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 6, 1, 0);
    status[1] = kIntrAuxDone; work();
    assert(starts == 2 && transfers == 2 && gDp.orientation == 1);
    setAvailable(gRoute.hostReady, false, false);
    assert(!gDp.stage && !returns);
    reset(); cable(2); work(); assert(!starts && !claims);
    reset(); cable(1, 0); work(); assert(!starts && !claims);
    reset(); cable(); status[0] = 0; status[1] = kIntrAuxDone; work();
    assert(transfers == 2 && delays == 1 && polls == 500 && resets == 1);
    assert(lateWaits == 40);
    assert(auxControl == 0x81u && gDp.stage == 4 && !claims);
    reset(); cable(); status[0] = 0; lateReply = 12; work();
    assert(transfers == 1 && lateWaits == 12 && polls == 500 && !resets && gDp.stage == 4);
    diagnostic("reads16=1 retries16=0 probes1=0 silent=0 timeout_only=0 irq_or=0x00000008");
    reset(); cable(); status[0] = 0; lateDetach = 2; work();
    assert(transfers == 1 && lateWaits == 2 && !resets && !claims && gRoute.pending);
    reset(); cable(); status[0] = kIntrAuxDone; work();
    gDp.stage = 5; gDp.scanoutActive = gDp.scanoutWanted = true; gDp.trainedLanes = 4;
    gDp.dpcd[0] = 0x14;
    status[1] = kIntrAuxDone; revision[1] = 0x77;
    cable(1, 1, 1); work();
    assert(starts == 1 && transfers == 2 && header[1] == 2 && header[3] == 7 && gDp.stage == 5 && !stopped);
    assert(!relockWaits);
    status[2] = status[3] = status[4] = kIntrAuxDone; revision[4] = 0x77;
    cable(1, 1, 1); work();  // present, equalization recovers at 200 ms
    assert(starts == 1 && transfers == 5 && relockWaits == 2 && gDp.stage == 5 && !stopped);
    gDp.dpcd[5] = 1;
    status[5] = status[6] = kIntrAuxDone; revision[5] = 0x77;
    cable(1, 1, 1); work();  // downstream port changed
    assert(starts == 2 && transfers == 7 && relockWaits == 2 && gDp.stage == 4);
    reset(); cable(); status[0] = kIntrAuxDone; work();
    gDp.stage = 5; gDp.scanoutActive = gDp.scanoutWanted = true; gDp.trainedLanes = 2;
    status[16] = kIntrAuxDone; revision[16] = 0x77;
    cable(1, 1, 1); work();  // hub disappears for 1.5 seconds
    assert(starts == 1 && transfers == 17 && relockWaits == 15 && !stopped);
    relockWaits = 0; duringWait = [] { cable(1, 0); };
    cable(1, 1, 1); work();
    assert(relockWaits == 1 && starts == 1 && transfers == 18 && gRoute.pending);
    work(); assert(stopped && !gDp.stage && !gRoute.pending && transfers == 18);
    reset(); cable(); status[0] = kIntrAuxDone; work();
    gDp.stage = 5; gDp.scanoutActive = gDp.scanoutWanted = true; gDp.trainedLanes = 4;
    status[1] = status[2] = status[3] = status[4] = kIntrAuxDone;
    cable(1, 1, 1); work();  // never relocks, reprobe once
    assert(starts == 2 && transfers == 5 && relockWaits == 2 && gDp.stage == 4);
    reset(); cable(); status[0] = 0; unplugPoll = 499; work();
    assert(transfers == 1 && !resets && !claims && !restores);
    reset(); cable(); status[1] = kIntrAuxDone; work();
    assert(transfers == 2 && resets == 1 && gDp.stage == 4);
    reset(); cable(); status[0] = kIntrAuxDone; work();
    assert(transfers == 1 && !delays && !claims && gDp.stage == 4);
    cable(); assert(!gRoute.pending); cable(1, 0); work(); assert(!restores);
    diagnostic("seq=1 cnt=1 orient=1 reads16=1 retries16=0 probes1=0");
    const uint32_t replies[] = {kIntrNackDefer, kIntrI2cDefer, kIntrI2cNack, kIntrAuxErr,
                          kIntrWrongAddr, kIntrWrongCnt, kIntrAuxDone};
    for (uint32_t flag : replies) {
        reset(); cable(); status[3] |= flag; work();
        assert(!claims && !restores && resets == 5 && transfers == 7 && gDp.lastErr == -60);
        reset(); cable(); status[3] = flag; work();
        assert(!claims && !restores && resets == ((flag == kIntrNackDefer || flag == kIntrI2cDefer) ? 5u : 3u));
    }
    // No interrupt is different from a hardware timeout. Only a pure
    // timeout on every transfer should ever touch the board switch.
    reset(); cable(); memset(status, 0, sizeof(status)); work();
    assert(!claims && !restores && stopped && transfers == 22 && gDp.lastErr == -60);
    diagnostic("reads16=7 retries16=6 probes1=15 silent=22 timeout_only=0 irq_or=0x00000000");
    reset(); cable(); status[20] = 0; work();
    assert(!claims && !restores && transfers == 22);
    reset(); cable(); duringWait = [] { cable(); }; work();
    assert(!claims && !gRoute.pending && !gDp.discovery.switchAttempted);
    for (unsigned reverse = 0; reverse < 2; ++reverse) {
        reset(); gRoute.hostReady = true; gRoute.noUsb = gRoute.deviceReady = false;
        notify(0, reverse, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
        status[22] = kIntrAuxDone; work();
        assert(starts == 1 && transfers == 23 && claims == 1 && !restores);
        assert(gDp.auxClaimed && gDp.stage == 4 && !gRoute.pending);
        diagnostic("reads16=8 retries16=7 probes1=15 silent=0 timeout_only=22");
        wcdStatus("tried=1 result=1 held=1 reason=mock");
        if (reverse) setAvailable(gRoute.suspended, true, false);
        else { cable(0, 0); work(); }
        assert(!gDp.auxClaimed && restores == 1 && stopped);
    }
    reset(); cable(); revokeAt = 7; work(); assert(!claims && !restores);
    reset(); cable(); irqAt = 7; work(); assert(!claims && !restores);
    reset(); cable(); cancelClaim = true; work();
    assert(claims == 1 && transfers == 22 && restores == 1 && returns == 1);
    reset(); cable(); result = 0; work();
    assert(claims == 1 && !restores && transfers == 22 && gDp.lastErr == -60);
    reset(); cable(); result = -1; restored = false; work();
    assert(gDp.auxClaimed && restores == 1 && transfers == 22 && returns == 1);
    cable(); assert(!gRoute.pending);
    cable(1, 1, 1); work();
    assert(gDp.auxClaimed && restores == 2 && starts == 1 && claims == 1);
    restored = true; cable(1, 0); work(); assert(!gDp.auxClaimed && restores == 3);
    reset(); cable(); work();
    assert(transfers == 44 && probes == 30 && delays == 14 && resets == 12);
    assert(claims == 1 && restores == 1 && gDp.lastErr == -60);
    // A newly routed hub misses the immediate burst and responds only at
    // the final probe. It must keep the same lease and read all 16 bytes.
    reset(); cable(); status[43] = status[44] = kIntrAuxDone; revision[43] = 0x14; work();
    assert(transfers == 45 && probes == 30 && sleeps == 30 && header[3] == 15);
    assert(gDp.stage == 4 && claims == 1 && !restores && gDp.auxClaimed);
    cable(1, 0); work(); assert(restores == 1 && !gDp.auxClaimed);
    // An identical high HPD after the verified switch has no pending worker.
    // Do not abandon the only discovery on a route that is still present.
    reset(); cable(); duringWait = [] { if (claims) cable(); };
    status[29] = status[30] = kIntrAuxDone; revision[29] = 0x14; work();
    assert(transfers == 31 && probes == 16 && !gRoute.pending && gDp.stage == 4);
    assert(claims == 1 && !restores && gDp.auxClaimed);
    cable(1, 0); work(); assert(restores == 1 && !gDp.auxClaimed);
    reset(); cable(); duringWait = [] { if (claims) { cable(1, 0); cable(); } }; work();
    assert(transfers == 29 && gDp.lastErr == -19 && restores == 1 && gRoute.pending);
    reset(); cable(); duringWait = [] { if (claims) cable(1, 0); }; work();
    assert(transfers == 29 && probes == 15 && sleeps == 16 && gDp.lastErr == -19);
    assert(claims == 1 && restores == 1 && !gDp.auxClaimed && gRoute.pending);
    reset(); cable(); status[22] = 0; work();
    assert(transfers == 29 && probes == 15 && claims == 1 && restores == 1);
    reset(); cable(); status[22] = kIntrAuxErr; work();
    assert(transfers == 23 && restores == 1 && gDp.lastErr == -5);
    reset(); cable(); status[22] = kIntrAuxDone; edidFails = true; work();
    assert(transfers == 23 && restores == 1 && gDp.lastErr == -110);
    reset(); cable(0); status[22] = kIntrAuxDone; work();
    assert(!polls && transfers == 23 && resets == 6 && claims == 1 && !restores && gDp.auxClaimed);
    cable(0); assert(!gRoute.pending);
    gDp.scanoutWanted = true; gDp.lastErr = -121;
    setAvailable(gRoute.suspended, false, true, true); work();
    assert(gDp.stage == 4 && gDp.auxClaimed && !restores && starts == 1);
    setAvailable(gRoute.suspended, true, false);
    assert(!gDp.auxClaimed && restores == 1 && returns == 1);
    reset(); cable(); status[22] = status[23] = kIntrAuxDone; work();
    cable(1, 1, 1); work();
    assert(starts == 2 && transfers == 24 && restores == 1 && claims == 1 && !gDp.auxClaimed);
    reset(); cable(); status[22] = kIntrAuxDone; work();
    cable(1, 0); work(); assert(restores == 1 && returns == 1 && !gDp.auxClaimed);
}
"""


class AuxRouteTest(unittest.TestCase):
    def render(self):
        dp = (PACKAGE / "Tb710fuOtg/Tb710fuDp.h").read_text(encoding="utf-8")
        self.assertIn('gDpAuxDiagOid.oid_name = "tb710fu_dp_aux_diag"', dp)
        flags = dp.split("gDpAuxDiagOid.oid_kind = ", 1)[1].split(";", 1)[0]
        self.assertIn("CTLFLAG_RD", flags)
        self.assertNotIn("CTLFLAG_WR", flags)
        self.assertNotIn("CTLFLAG_RW", flags)
        self.assertIn('gDpWcdStatusOid.oid_name = "tb710fu_dp_wcd_status"', dp)
        self.assertNotIn("tb710fu_dp_wcd_try", dp)
        self.assertNotIn("TB710FU_WCD_AUX_VERIFIED", dp)
        flags = dp.split("gDpWcdStatusOid.oid_kind = ", 1)[1].split(";", 1)[0]
        self.assertIn("CTLFLAG_RD", flags)
        self.assertNotIn("CTLFLAG_RW", flags)
        pan = PACKAGE / "Tb710fuPower/QcomAltmode.h"

        def part(start, end):
            pos = dp.index(start)
            return dp[pos:dp.index(end, pos)]

        otg = (PACKAGE / "Tb710fuOtg/Tb710fuOtg.cpp").read_text(encoding="utf-8")
        battery = (PACKAGE / "Tb710fuPower/Tb710fuBattery.cpp").read_text(encoding="utf-8")
        code = HARNESS.replace("@STATE@", f'#include "{pan.as_posix()}"\n' +
                               part("constexpr uint32_t kAhb", "static IOLock *routeLock()"))
        code = code.replace("@BRIDGE@", otg[otg.index("static void wakeAltmodeRole()"):
                                            otg.index('extern "C" void tb710fu_dp_display_power(')])
        code = code.replace("@INBOX@", battery[battery.index("if (length >= 12 && altmode_get32(data)"):
                                               battery.index("const int result = tb710fu_battmgr_receive")])
        code = code.replace("@ROUTE@", part("static void queueLocked(", "static uint8_t assignedLanes(") +
                            part("static bool routeChangedLocked(", "static void requestOutput(") +
                            part("static bool routeCurrent()", "static struct sysctl_oid"))
        code = code.replace("@READ@", part("static int auxTransferOnce(", "static int auxDpcdWrite("))
        code = code.replace("@STABLE@", part("static bool eqDone(", "static void extractAdjust(") +
                            part("static bool activeLinkStable(", "static void dpWorker("))
        code = code.replace("@STATUS@", part("static int dpStatusSysctl(", "static int dpScanoutSysctl("))
        code = code.replace("@TRIAL@", part("static int dpWcdStatusSysctl(", "// Keep the preselection marker"))
        code = code.replace("@STOP@", part("static bool validTrial(", "static void setHostReady(")
                            .replace('strlcpy(gDp.monitorName, "none", sizeof(gDp.monitorName));',
                                     'strcpy(gDp.monitorName, "none");'))
        code = code.replace("@DISCOVER@", part("gDp.stage = 1;", "uint8_t extension["))
        worker = part("static void dpWorker(", "static int dpStatusSysctl(")
        code = code.replace("@WORK@", worker[worker.index("IOLockLock(gDp.lock);"):
                            worker.rindex("IOLockUnlock(gDp.lock);") + len("IOLockUnlock(gDp.lock);")])
        return code

    def test_route_and_lifetime(self):
        code = self.render()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "route.cpp"
            src.write_text(code, encoding="utf-8")
            exe = src.with_suffix(".exe")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-const-variable", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, stdout=subprocess.DEVNULL, timeout=15)


if __name__ == "__main__":
    unittest.main()
