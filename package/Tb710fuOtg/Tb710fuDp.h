/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * TB710FU (SM8650) USB-C DisplayPort Alt-Mode controller driver (mdss_dp0 @ 0x0af54000).
 * Stage 1-3: PMIC GLINK AltMode reception -> QMP Combo DP PHY + DISP_CC DPTX0 clocks ->
 * MDSS DP0 AUX (DPCD + EDID) -> Link Training (CR + EQ) -> Mainlink Timing + Hardware BIST.
 */
#pragma once

#include "Tb710fuDpPhy.h"
#include "Tb710fuDpScanout.h"
#include "Tb710fuDpWcd.h"

namespace DpCtrl {

constexpr uint64_t kDpBase = 0x0af54000ULL;
constexpr uint32_t kDpBytes = 0x4000u;

/* Sub-block offsets within 0x0af54000 */
constexpr uint32_t kAhb = 0x0000u;
constexpr uint32_t kAux = 0x0200u;
constexpr uint32_t kLink = 0x1000u;
constexpr uint32_t kP0 = 0x2000u;

/* AHB registers */
constexpr uint32_t kRegHwVersion = 0x00u;
constexpr uint32_t kRegSwReset = 0x10u;
constexpr uint32_t kRegPhyCtrl = 0x14u;
constexpr uint32_t kPhySwReset = 1u << 2;
constexpr uint32_t kPhyPllSwReset = 1u << 0;
constexpr uint32_t kRegClkCtrl = 0x18u;
constexpr uint32_t kRegIntrStatus = 0x20u;
constexpr uint32_t kRegIntrStatus2 = 0x24u;

/* AUX registers (relative to kAux) */
constexpr uint32_t kRegAuxCtrl = 0x30u;
constexpr uint32_t kRegAuxData = 0x34u;
constexpr uint32_t kRegAuxTransCtrl = 0x38u;
constexpr uint32_t kRegTimeoutCount = 0x3cu;
constexpr uint32_t kRegAuxLimits = 0x40u;
constexpr uint32_t kRegAuxPhyIntClr = 0x4cu;
constexpr uint32_t kRegAuxPhyIntSt = 0xbcu;

/* Link registers (relative to kLink) */
constexpr uint32_t kRegMainlinkCtrl = 0x00u;
constexpr uint32_t kRegStateCtrl = 0x04u;
constexpr uint32_t kRegConfigCtrl = 0x08u;
constexpr uint32_t kRegSwMvid = 0x10u;
constexpr uint32_t kRegSwNvid = 0x18u;
constexpr uint32_t kRegTotalHorVer = 0x1cu;
constexpr uint32_t kRegStartHorVer = 0x20u;
constexpr uint32_t kRegSyncWidthPol = 0x24u;
constexpr uint32_t kRegActiveHorVer = 0x28u;
constexpr uint32_t kRegMisc1Misc0 = 0x2cu;
constexpr uint32_t kRegValidBoundary = 0x30u;
constexpr uint32_t kRegValidBoundary2 = 0x34u;
constexpr uint32_t kRegLaneMapping = 0x38u;
constexpr uint32_t kRegMainlinkReady = 0x40u;
constexpr uint32_t kRegTu = 0x4cu;

/* P0 stream registers (relative to kP0) */
constexpr uint32_t kRegBistEnable = 0x00u;
constexpr uint32_t kRegTimingEngineEn = 0x10u;
constexpr uint32_t kRegIntfConfig = 0x14u;
constexpr uint32_t kRegIntfHsyncCtl = 0x18u;
constexpr uint32_t kRegIntfVsyncPerF0 = 0x1cu;
constexpr uint32_t kRegIntfVsyncPwF0 = 0x24u;
constexpr uint32_t kRegIntfDispVStartF0 = 0x2cu;
constexpr uint32_t kRegIntfDispVEndF0 = 0x34u;
constexpr uint32_t kRegIntfActVStartF0 = 0x3cu;
constexpr uint32_t kRegIntfActVEndF0 = 0x44u;
constexpr uint32_t kRegIntfDispHctl = 0x4cu;
constexpr uint32_t kRegIntfActHctl = 0x50u;
constexpr uint32_t kRegIntfPolCtl = 0x58u;
constexpr uint32_t kRegTpgMainCtrl = 0x60u;
constexpr uint32_t kRegTpgVideoCfg = 0x64u;

/* INTR_STATUS bits */
constexpr uint32_t kIntrAuxDone = 1u << 3;
constexpr uint32_t kIntrWrongAddr = 1u << 6;
constexpr uint32_t kIntrTimeout = 1u << 9;
constexpr uint32_t kIntrNackDefer = 1u << 12;
constexpr uint32_t kIntrWrongCnt = 1u << 15;
constexpr uint32_t kIntrI2cNack = 1u << 18;
constexpr uint32_t kIntrI2cDefer = 1u << 21;
constexpr uint32_t kIntrAuxErr = 1u << 27;
constexpr uint32_t kIntrAuxAll = kIntrAuxDone | kIntrWrongAddr | kIntrTimeout |
                                 kIntrNackDefer | kIntrWrongCnt | kIntrI2cNack |
                                 kIntrI2cDefer | kIntrAuxErr;

struct ModeTiming {
    uint32_t pclkKhz;
    uint32_t hActive, hBlank, hFront, hSync;
    uint32_t vActive, vBlank, vFront, vSync;
    uint32_t refreshHz;
    bool hSyncNeg, vSyncNeg;
    bool valid;
};

// One atomic sysctl value. The two low digits retain the original stages
// and routes. Higher digits are optional, cable-scoped test overrides.
struct TrialOptions {
    unsigned level, path, policy, speed, timing, lanes, block;
    explicit constexpr TrialOptions(unsigned plan) :
        level(plan / 10 % 10), path(plan % 10), policy(plan / 100 % 10),
        speed(plan / 1000 % 10), timing(plan / 10000 % 10),
        lanes(plan / 100000 % 10), block(plan / 1000000) {}
    unsigned chunk() const { return 16u >> block; }
    unsigned rate() const { return speed == 1 ? 1620u : speed == 2 ? 2700u : speed == 3 ? 5400u : 0u; }
};

// Last native DPCD discovery, protected by gDp.lock. Keep the snapshot through
// stopLocked(): a failed attempt powers down before a reader can inspect it.
struct AuxDiscovery {
    uint32_t sequence, notice, orientation;
    uint32_t reads, probes, silent, timeouts, irqOr, lastReadIrq, lastProbeIrq;
    int probeResult;
    uint32_t revision, zeroVersions;
    bool switchAttempted;
    int switchResult;
};

// One trial per hotplug/retrain. Keep the last completed evidence even
// when stopLocked tears down a failed link or the cable goes away.
struct LinkTrial {
    unsigned rate, lanes, cr, eq;
    int error;
    uint8_t status[6];
    const char *phyFailure;
};
struct Evidence {
    int stage, error;
    unsigned hw, phy, lanes, rate, frames, display, edid, width, height, hz;
    unsigned auxCtrl, auxPhy, phyCfg[4], events, dropped;
    uint8_t caps[16];
    LinkTrial training[3];
    const char *busResult, *edidResult[2], *videoFailure;
    unsigned edidPos;
    int edidRc;
    bool finished, stopped;
};
struct AuxEvent {
    uint32_t address, irq;
    uint8_t len, op;
};
constexpr unsigned kTraceRows = 48, kTracePages = 8;
static AuxEvent gTrace[kTraceRows * kTracePages];

struct State {
    MmioRegion dp;
    IOLock *lock;
    bool mapped;
    bool borrowedCdc;
    bool auxClaimed;
    bool bistWanted;
    bool bistActive;
    bool scanoutWanted;
    bool scanoutActive;

    /* AltMode state from PMIC GLINK */
    uint8_t port;
    uint8_t orientation; /* 0=normal, 1=reverse, 2=none */
    uint8_t muxCtrl;
    uint16_t svid;
    uint8_t pinAssignment;
    uint8_t hpdState;
    uint8_t hpdIrq;
    uint32_t altNotifyCount;

    /* Hardware & link state */
    uint32_t hwVersion;
    int stage; /* 0=idle, 1=aux, 2=dpcd, 3=edid, 4=trained, 5=video/bist, <0=error */
    int lastErr;
    AuxDiscovery discovery;
    unsigned trial;
    uint32_t busSequence; // last switch transaction, separate from a release-only receipt
    Evidence evidence;
    uint8_t dpcd[16];
    uint8_t edid[128];
    bool edidValid;
    char monitorName[16];
    ModeTiming mode;
    uint32_t trainedRateMbps;
    uint32_t trainedLanes;
    uint8_t swingLvl;
    uint8_t preLvl;
};

static State gDp = {};

// GLINK can report a cable before the OTG thread exists. Keep the latest
// route separate from hardware state: a slow AUX transfer must not block
// other PMIC messages, including UCSI and charge telemetry.
struct Route {
    IOLock *lock;
    uint8_t port, orientation, mux, pin, hpd, irq;
    uint16_t svid;
    uint32_t count;
    uint32_t panSerial;
    unsigned trial;
    unsigned nextTrial; // consumed on the next HPD-high with a usable DP lane map
    bool panPending;
    bool pending, retrain, hostReady, suspended, deviceReady, noUsb, retryScanout;
    bool checkActiveLink;
};
static Route gRoute = {};

static IOLock *routeLock() {
    IOLock *lock = __atomic_load_n(&gRoute.lock, __ATOMIC_ACQUIRE);
    if (lock) return lock;
    IOLock *fresh = IOLockAlloc();
    if (!fresh) return nullptr;
    if (__atomic_compare_exchange_n(&gRoute.lock, &lock, fresh, false,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return fresh;
    IOLockFree(fresh);
    return lock;
}

static void queueLocked(bool retrain, bool retryScanout = false) {
    gRoute.retrain |= retrain;
    if (retrain) gRoute.checkActiveLink = false;
    // Never replace a pending hotplug or user request with a probe retry.
    if (!gRoute.pending || !retryScanout) gRoute.retryScanout = retryScanout;
    gRoute.pending = true;
    IOLockWakeup(gRoute.lock, &gRoute.pending, false);
}

static uint8_t assignedLanes() {
    IOLock *lock = routeLock();
    if (!lock) return 0;
    IOLockLock(lock);
    const uint8_t lanes = gRoute.panPending ? 0u :
        altmode_dp_lanes(gRoute.svid, gRoute.orientation, gRoute.mux, gRoute.pin);
    IOLockUnlock(lock);
    return lanes;
}

static bool muxKnown() {
    IOLock *lock = routeLock();
    if (!lock) return false;
    IOLockLock(lock);
    const bool known = !gRoute.panPending && gRoute.mux != kAltmodeMuxNoConn;
    IOLockUnlock(lock);
    return known;
}

static bool hostPartner(uint32_t status) {
    const uint32_t partner = status >> 29;
    return (status & (1u << 19)) && (partner == 2u || partner == 4u);
}

// Called without the role or hardware lock, once at PIPE selection. Wait
// only for an in-progress GLINK enqueue, never for a PAN or firmware reply.
// notify() checks the serial before releasing this wait. Recheck both inputs
// under the route lock in case another PAN started before the wake ran.
static bool initialHostMux(bool automatic, uint32_t &status, uint8_t &lanes) {
    IOLock *lock = routeLock();
    if (lock) IOLockLock(lock);
    for (;;) {
        status = __atomic_load_n(&gLastUcsiStatus, __ATOMIC_ACQUIRE);
        if (automatic && !hostPartner(status)) {
            if (lock) IOLockUnlock(lock);
            return false;
        }
        if (!lock || !gRoute.panPending) break;
        IOLockSleep(lock, &gRoute.panPending, THREAD_UNINT);
    }
    lanes = lock ? altmode_dp_lanes(gRoute.svid, gRoute.orientation, gRoute.mux, gRoute.pin) : 0u;
    if (lock) IOLockUnlock(lock);
    return true;
}

static void connector(bool connected, bool usb) {
    IOLock *lock = routeLock();
    if (!lock) return;
    IOLockLock(lock);
    const bool noUsb = connected && !usb;
    if (noUsb != gRoute.noUsb) {
        gRoute.noUsb = noUsb;
        if (!gRoute.hostReady && gRoute.hpd) queueLocked(true);
    }
    if (gRoute.panPending) IOLockWakeup(lock, &gRoute.panPending, false);
    IOLockUnlock(lock);
}

static bool routeChangedLocked(uint8_t port, uint8_t orientation, uint8_t mux, uint16_t svid,
                               uint8_t pin, uint8_t hpd) {
    return port != gRoute.port || orientation != gRoute.orientation ||
        mux != gRoute.mux || svid != gRoute.svid || pin != gRoute.pin || hpd != gRoute.hpd;
}

// Cancel an old AUX pass before GLINK queues the ACK. Keep the replacement
// mux private to the sender until the enqueue attempt finishes.
static uint32_t beginPan(const QcomAltmode &pan) {
    IOLock *lock = routeLock();
    if (!lock) return 0;
    IOLockLock(lock);
    const uint32_t serial = ++gRoute.panSerial;
    gRoute.panPending |= pan.hpd_irq || routeChangedLocked(pan.port, pan.orientation,
        pan.mux_ctrl, pan.svid, pan.pin_assignment, pan.hpd_state);
    IOLockUnlock(lock);
    return serial;
}

static bool notify(uint8_t port, uint8_t orientation, uint8_t mux, uint16_t svid,
                   uint8_t pin, uint8_t hpd, uint8_t irq, const uint32_t *serial = nullptr) {
    IOLock *lock = routeLock();
    if (!lock) return false;
    IOLockLock(lock);
    // A newer PAN or a direct disconnect supersedes a late completion.
    if (serial && *serial != gRoute.panSerial) {
        IOLockUnlock(lock);
        return false;
    }
    ++gRoute.panSerial;
    const bool moved = routeChangedLocked(port, orientation, mux, svid, pin, hpd);
    const bool changed = gRoute.panPending || moved;
    // A manual trial belongs only to the cable for which it was requested.
    if (moved) {
        gRoute.trial = 0;
        if (gRoute.nextTrial && hpd && altmode_dp_lanes(svid, orientation, mux, pin)) {
            gRoute.trial = gRoute.nextTrial;
            gRoute.nextTrial = 0;
        }
    }
    // Only an isolated IRQ on the very same route can keep the active stream.
    // Never coalesce a plug change, sleep or a requested retrain into it.
    const bool pulse = irq && hpd && !moved && !gRoute.pending;
    gRoute.port = port;
    gRoute.orientation = orientation;
    gRoute.mux = mux;
    gRoute.svid = svid;
    gRoute.pin = pin;
    gRoute.hpd = hpd;
    gRoute.irq = irq;
    ++gRoute.count;
    if (gRoute.panPending) {
        gRoute.panPending = false;
        IOLockWakeup(lock, &gRoute.panPending, false);
    }
    if (changed || irq) queueLocked(true);
    if (pulse) gRoute.checkActiveLink = true;
    IOLockUnlock(lock);
    return true;
}

static void requestOutput(bool retrain) {
    IOLockLock(gRoute.lock);
    queueLocked(retrain);
    IOLockUnlock(gRoute.lock);
}

static bool routeCurrent() {
    IOLockLock(gRoute.lock);
    const bool current = (gRoute.hostReady || (gRoute.deviceReady && gRoute.noUsb)) &&
                         !gRoute.suspended && !gRoute.retrain && !gRoute.panPending;
    IOLockUnlock(gRoute.lock);
    return current;
}

// Switching SBU needs a stronger check than an ordinary FIFO transfer. A
// replacement or pending port notification invalidates the entire attempt.
static bool auxRouteCurrent() {
    IOLockLock(gRoute.lock);
    const bool current = gRoute.hpd && gRoute.count == gDp.discovery.notice &&
                         !gRoute.suspended && !gRoute.retrain && !gRoute.panPending &&
                         (gRoute.hostReady || (gRoute.deviceReady && gRoute.noUsb));
    IOLockUnlock(gRoute.lock);
    return current;
}
static struct sysctl_oid gDpTrialOid, gDpEvidenceOid, gDpBusOid, gDpTraceOid[kTracePages];
static struct sysctl_oid gDpStatusOid;
static struct sysctl_oid gDpAuxDiagOid;
static struct sysctl_oid gDpWcdStatusOid;
static struct sysctl_oid gDpBistOid;
static struct sysctl_oid gDpRetrainOid;
static struct sysctl_oid gDpScanoutOid;

static inline uint32_t rd(uint32_t off) { return gDp.dp.va[off / 4u]; }
static inline void wr(uint32_t off, uint32_t v) { gDp.dp.va[off / 4u] = v; barrier(); }

static void auxClearHwIrq() {
    (void)rd(kAux + kRegAuxPhyIntSt);
    wr(kAux + kRegAuxPhyIntClr, 0x1fu);
    wr(kAux + kRegAuxPhyIntClr, 0x9fu);
    wr(kAux + kRegAuxPhyIntClr, 0x00u);
    /* Ack any latched AUX bits in REG_DP_INTR_STATUS (ack bit is status bit << 1) */
    const uint32_t st = rd(kAhb + kRegIntrStatus) & kIntrAuxAll;
    if (st) wr(kAhb + kRegIntrStatus, st << 1);
}

static bool initAux(bool reverse, bool dpOnly4Lane, bool phyFirst = false) {
    if (!DpPhy::prepareAux(reverse, dpOnly4Lane)) return false;
    gDp.hwVersion = rd(kAhb + kRegHwVersion);
    auto pulse = [&]() {
        // msm_dp_ctrl_phy_init pulses the DP PHY and its PLL before QMP AUX
        // programming. This is DP0's AHB register, separate from USB's GCC reset.
        wr(kAhb + kRegPhyCtrl, kPhySwReset | kPhyPllSwReset);
        IODelay(1000);
        wr(kAhb + kRegPhyCtrl, 0u);
        DpPhy::programAux(reverse, dpOnly4Lane);
    };
    if (phyFirst) pulse();
    wr(kAhb + kRegSwReset, 1u);
    IODelay(1000);
    wr(kAhb + kRegSwReset, 0u);

    wr(kAux + kRegAuxCtrl, 0x02u);
    IODelay(1100);
    wr(kAux + kRegAuxCtrl, 0x00u);
    wr(kAux + kRegTimeoutCount, 0xffffu);
    wr(kAux + kRegAuxLimits, 0xffffu);
    wr(kAux + kRegAuxCtrl, 0x01u);

    if (!phyFirst) pulse();
    auxClearHwIrq();
    return true;
}

static int auxTransferOnce(bool native, bool isRead, uint32_t addr, uint8_t *buf, uint32_t size,
                           bool noSendAddr, bool noSendStop, bool *timeoutsOnly = nullptr,
                           bool retryDiscovery = false) {
    if (!gDp.mapped || size == 0u || size > 16u) return -22;
    if (!routeCurrent()) return -19;
    uint8_t hdr[4];
    hdr[0] = (uint8_t)(((addr >> 16) & 0x0fu) | (isRead ? 0x10u : 0x00u));
    hdr[1] = (uint8_t)((addr >> 8) & 0xffu);
    hdr[2] = (uint8_t)(addr & 0xffu);
    hdr[3] = (uint8_t)((size - 1u) & 0xffu);

    const uint32_t txLen = isRead ? 0u : size;
    for (uint32_t i = 0; i < 4u + txLen; ++i) {
        const uint8_t b = (i < 4u) ? hdr[i] : buf[i - 4u];
        uint32_t reg = ((uint32_t)b << 8) & 0xff00u;
        if (i == 0u) reg |= 0x80000000u; /* INDEX_WRITE, index=0 */
        wr(kAux + kRegAuxData, reg);
    }

    wr(kAux + kRegAuxTransCtrl, 0u);
    auxClearHwIrq();

    uint32_t ctrl = 0x200u; /* GO */
    if (!native) {
        ctrl |= 0x100u; /* I2C */
        if (noSendAddr) ctrl |= 0x400u;
        if (noSendStop) ctrl |= 0x800u;
    }
    wr(kAux + kRegAuxTransCtrl, ctrl);

    uint32_t st = 0u;
    for (unsigned i = 0; i < 500u; ++i) {
        st = rd(kAhb + kRegIntrStatus) & kIntrAuxAll;
        if (st) break;
        IODelay(100);
    }
    // OnePlus DpSource and msm_dp_aux_cmd_fifo_tx allow a 250 ms reply.
    // Keep the existing fast path, then yield during the remaining discovery
    // window. Never extend an actual timeout interrupt or wait on a lost route.
    if (!st && native && isRead && !addr && (size == 16u || size == 8u || size == 4u)) {
        for (unsigned ms = 50; !st && ms < 250 && routeCurrent(); ms += 5) {
            IOSleep(5);
            st = rd(kAhb + kRegIntrStatus) & kIntrAuxAll;
        }
    }
    wr(kAux + kRegAuxTransCtrl, ctrl & ~0x200u);
    if (!gDp.evidence.finished) {
        auto &e = gDp.evidence;
        if (e.events < kTraceRows * kTracePages) {
            gTrace[e.events++] = {addr, st, uint8_t(size), uint8_t((native ? 2 : 0) | (isRead ? 1 : 0))};
        } else ++e.dropped;
    }
    if (st) wr(kAhb + kRegIntrStatus, st << 1);

    // Reuse the polled status. Do not count EDID, training, or link checks.
    if (gDp.stage == 1 && native && isRead && addr == 0 &&
        (size == 16 || size == 8 || size == 4 || size == 1)) {
        auto &d = gDp.discovery;
        if (size != 1) {
            ++d.reads;
            d.lastReadIrq = st;
        } else {
            ++d.probes;
            d.lastProbeIrq = st;
        }
        d.irqOr |= st;
        if (!st) ++d.silent;
        if (st == kIntrTimeout) ++d.timeouts;
    }

    // A simultaneous reply/error still disqualifies the switch even if timeout wins.
    if (timeoutsOnly && (st & ~kIntrTimeout)) *timeoutsOnly = false;
    if (!st || (retryDiscovery && st == kIntrTimeout)) {
        // Recover a silent FIFO, or a pure hardware timeout before another
        // capability read. Leave mixed replies and the shared USB PHY alone.
        if (routeCurrent()) {
            const uint32_t control = rd(kAux + kRegAuxCtrl);
            wr(kAux + kRegAuxCtrl, control | 0x02u);
            IODelay(1100);
            wr(kAux + kRegAuxCtrl, control & ~0x02u);
        }
        return -60;
    }
    if (st & kIntrTimeout) return -60;
    if (st & (kIntrAuxErr | kIntrWrongAddr | kIntrWrongCnt)) {
        auxClearHwIrq();
        return -5;
    }
    if (st & (kIntrNackDefer | kIntrI2cDefer)) return -11; /* retryable DEFER */
    if (st & kIntrI2cNack) return -6;
    if (!(st & kIntrAuxDone)) return -5;

    if (isRead) {
        wr(kAux + kRegAuxData, 0x80000001u); /* INDEX_WRITE | READ */
        (void)rd(kAux + kRegAuxData);        /* discard first dummy read */
        for (uint32_t i = 0; i < size; ++i) {
            const uint32_t d = rd(kAux + kRegAuxData);
            buf[i] = (uint8_t)((d >> 8) & 0xffu);
        }
    }
    return (int)size;
}

static int auxDpcdRead(uint32_t addr, uint8_t *buf, uint32_t size, int *lastResult = nullptr,
                       bool *timeoutsOnly = nullptr) {
    if (timeoutsOnly) *timeoutsOnly = true;
    constexpr int attempts = 7;
    for (int retry = 0; retry < attempts; ++retry) {
        const bool retryDiscovery = addr == 0u && (size == 16u || size == 8u || size == 4u) &&
                                    retry + 1 < attempts;
        const int rc = auxTransferOnce(true, true, addr, buf, size, false, false,
                                       timeoutsOnly, retryDiscovery);
        if (timeoutsOnly && rc != -60) *timeoutsOnly = false;
        // Discovery needs the last transfer result even when retries collapse to -11.
        if (lastResult) *lastResult = rc;
        if (rc >= 0) return rc;
        if (rc != -11 && rc != -60) return rc;
        IODelay(1000);
    }
    return -11;
}

static int auxDpcdWrite(uint32_t addr, const uint8_t *buf, uint32_t size) {
    uint8_t tmp[16];
    if (size > sizeof(tmp)) return -22;
    memcpy(tmp, buf, size);
    for (int retry = 0; retry < 7; ++retry) {
        const int rc = auxTransferOnce(true, false, addr, tmp, size, false, false);
        if (rc >= 0) return rc;
        if (rc != -11 && rc != -60) return rc;
        IODelay(1000);
    }
    return -11;
}

static bool readEdidBlock(uint8_t offset, uint8_t out[128], unsigned chunk = 16) {
    auto &e = gDp.evidence;
    auto &result = e.edidResult[offset ? 1 : 0];
    result = "transfer";
    // DpSource::readEdid restarts at the requested offset after an AUX
    // failure. A timeout may have advanced the adapter's I2C read pointer.
    for (uint32_t pos = 0; pos < 128u; pos += chunk) {
        uint8_t start = static_cast<uint8_t>(offset + pos);
        e.edidPos = start;
        int rc = -1;
        for (int retry = 0; retry < 7; ++retry) {
            rc = auxTransferOnce(false, false, 0x50u, &start, 1u, false, true);
            if (rc == 1) rc = auxTransferOnce(false, true, 0x50u, out + pos, chunk, false, false);
            e.edidRc = rc;
            if (rc == int(chunk)) break;
            if (rc == -19) return false;
            IODelay(1000);
        }
        if (rc != int(chunk)) return false;
    }
    static constexpr uint8_t kHdr[8] = {0x00, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00};
    if (!offset && memcmp(out, kHdr, 8) != 0) {
        result = "header";
        return false;
    }
    uint8_t sum = 0;
    for (int i = 0; i < 128; ++i) sum = (uint8_t)(sum + out[i]);
    result = sum ? "checksum" : "ok";
    return sum == 0u;
}

// The board mirror has two 1080p buffers. Only select progressive RGB
// timings advertised by this sink and transportable over the trained link.
static void considerMode(ModeTiming &best, const ModeTiming &m, uint32_t limitKhz) {
    if (!m.valid || !m.pclkKhz || m.pclkKhz > limitKhz ||
        m.hActive < 640u || m.hActive > 1920u || m.vActive < 480u || m.vActive > 1080u ||
        !m.hSync || !m.vSync || m.hBlank < m.hFront + m.hSync ||
        m.vBlank < m.vFront + m.vSync) return;
    const uint32_t pixels = m.hActive * m.vActive;
    const uint32_t previous = best.hActive * best.vActive;
    if (!best.valid || pixels > previous ||
        (pixels == previous && m.refreshHz > best.refreshHz)) best = m;
}

static void considerDescriptor(ModeTiming &best, const uint8_t *d, uint32_t limitKhz) {
    if ((d[17] & 0x80u) || (d[17] & 0x18u) != 0x18u) return;
    ModeTiming m = {};
    const uint32_t pclk10k = (uint32_t)d[0] | ((uint32_t)d[1] << 8);
    if (pclk10k > 0u) {
        m.pclkKhz = pclk10k * 10u;
        m.hActive = (uint32_t)d[2] | (((uint32_t)d[4] & 0xf0u) << 4);
        m.hBlank = (uint32_t)d[3] | (((uint32_t)d[4] & 0x0fu) << 8);
        m.vActive = (uint32_t)d[5] | (((uint32_t)d[7] & 0xf0u) << 4);
        m.vBlank = (uint32_t)d[6] | (((uint32_t)d[7] & 0x0fu) << 8);
        m.hFront = (uint32_t)d[8] | (((uint32_t)d[11] & 0xc0u) << 2);
        m.hSync = (uint32_t)d[9] | (((uint32_t)d[11] & 0x30u) << 4);
        m.vFront = ((uint32_t)d[10] >> 4) | (((uint32_t)d[11] & 0x0cu) << 2);
        m.vSync = ((uint32_t)d[10] & 0x0fu) | (((uint32_t)d[11] & 0x03u) << 4);
        m.hSyncNeg = (d[17] & 0x02u) == 0u;
        m.vSyncNeg = (d[17] & 0x04u) == 0u;
        const uint64_t totalPx = (uint64_t)(m.hActive + m.hBlank) * (uint64_t)(m.vActive + m.vBlank);
        if (totalPx) {
            m.refreshHz = (uint32_t)(((uint64_t)m.pclkKhz * 1000ULL + totalPx / 2ULL) / totalPx);
            m.valid = true;
            considerMode(best, m, limitKhz);
        }
    }
}

// Standard CTA timings shared with explicit, nonpersistent test modes.
static constexpr ModeTiming vga = {25175, 640,160,16,96, 480,45,10,2, 60,true,true,true};
static constexpr ModeTiming hd = {74250, 1280,370,110,40, 720,30,5,5, 60,false,false,true};
static constexpr ModeTiming full = {148500, 1920,280,88,44, 1080,45,4,5, 60,false,false,true};

static void parseEdid(const uint8_t e[128], const uint8_t *cta, uint32_t limitKhz,
                      ModeTiming &m, char nameOut[16]) {
    m = {};
    strlcpy(nameOut, "DP-Monitor", 16);

    /* Monitor name descriptor in bytes 54..125 */
    for (int off = 54; off <= 108; off += 18) {
        if (e[off] == 0 && e[off + 1] == 0 && e[off + 2] == 0 && e[off + 3] == 0xfc) {
            int j = 0;
            for (int k = 0; k < 13 && j < 15; ++k) {
                char c = (char)e[off + 5 + k];
                if (c == '\n' || c == '\r' || c == '\0') break;
                if (c >= 32 && c < 127) nameOut[j++] = c;
            }
            while (j > 0 && nameOut[j - 1] == ' ') --j;
            if (j > 0) nameOut[j] = '\0';
        }
    }

    for (unsigned off = 54; off <= 108; off += 18)
        considerDescriptor(m, e + off, limitKhz);
    // CTA-861 RGB modes, in the same field order as a detailed timing.
    if (e[35] & 0x20u) considerMode(m, vga, limitKhz);
    if (!cta || cta[0] != 2u || cta[2] < 4u || cta[2] > 127u) return;
    const unsigned start = cta[2];
    for (unsigned off = 4; off < start;) {
        const uint8_t header = cta[off++];
        const unsigned end = off + (header & 31u);
        if (end > start) return;
        if ((header >> 5) == 2u) {
            for (unsigned i = off; i < end; ++i) {
                switch (cta[i] & 0x7fu) {
                case 1: considerMode(m, vga, limitKhz); break;
                case 4: considerMode(m, hd, limitKhz); break;
                case 16: considerMode(m, full, limitKhz); break;
                }
            }
        }
        off = end;
    }
    for (unsigned off = start; off + 18u <= 127u; off += 18u)
        considerDescriptor(m, cta + off, limitKhz);
}

static bool crDone(const uint8_t st[6], uint32_t lanes) {
    for (uint32_t i = 0; i < lanes; ++i) {
        const uint8_t b = (st[i / 2u] >> ((i & 1u) * 4u)) & 0x0fu;
        if ((b & 0x01u) == 0u) return false;
    }
    return true;
}

static bool eqDone(const uint8_t st[6], uint32_t lanes) {
    if ((st[2] & 0x01u) == 0u) return false; /* INTERLANE_ALIGN_DONE */
    for (uint32_t i = 0; i < lanes; ++i) {
        const uint8_t b = (st[i / 2u] >> ((i & 1u) * 4u)) & 0x0fu;
        if ((b & 0x07u) != 0x07u) return false;
    }
    return true;
}

static void extractAdjust(const uint8_t st[6], uint32_t lanes, uint8_t &vOut, uint8_t &pOut) {
    uint8_t v = 0u, p = 0u;
    for (uint32_t i = 0; i < lanes; ++i) {
        const uint8_t adj = (st[4u + (i / 2u)] >> ((i & 1u) * 4u)) & 0x0fu;
        const uint8_t lv = adj & 0x03u;
        const uint8_t lp = (adj >> 2) & 0x03u;
        if (lv > v) v = lv;
        if (lp > p) p = lp;
    }
    if (v + p > 3u) p = (uint8_t)(3u - v);
    vOut = v;
    pOut = p;
}

// DPCD TRAINING_AUX_RD_INTERVAL is in units of 4 ms. Bit 7 advertises
// extended capabilities and must not be counted as part of the delay.
static unsigned trainingDelayUs(const uint8_t caps[16], bool recovery) {
    const unsigned interval = caps[14] & 0x7fu;
    if (interval > 4u) return recovery ? 1000u : 4000u;
    if (recovery && caps[0] >= 0x14u) return 100u;
    return interval ? interval * 4000u : (recovery ? 100u : 400u);
}

static bool trainLink(uint32_t linkRateMbps, uint32_t lanes, bool reverse, bool enhanced, bool tps3) {
    auto &attempt = gDp.evidence.training[linkRateMbps == 5400 ? 0 : linkRateMbps == 2700 ? 1 : 2];
    attempt.rate = linkRateMbps;
    attempt.lanes = lanes;
    if ((!DpPhy::gPhy.auxReady && !initAux(reverse, lanes == 4u, gDp.trial % 10 >= 3)) ||
        !DpPhy::configureLink(linkRateMbps, lanes, reverse)) {
        attempt.phyFailure = DpPhy::gPhy.auxReady ? DpPhy::gPhy.linkStep : "aux";
        gDp.lastErr = -101;
        return false;
    }

    /* Reset & enable DP mainlink controller */
    wr(kLink + kRegMainlinkCtrl, 0x02u);
    IODelay(1000);
    wr(kLink + kRegMainlinkCtrl, 0x00u);
    wr(kLink + kRegLaneMapping, 0xe4u); /* 0->0, 1->1, 2->2, 3->3 */

    // MSM DP_CONFIGURATION_CTRL: LCLK/4, RGB8, progressive, static MVID,
    // synchronous clock. The MSA and the DPU must describe the same stream.
    uint32_t cfg = (2u << 13) | ((lanes - 1u) << 4) | (1u << 8) | 7u;
    if (enhanced) cfg |= 0x40u;
    wr(kLink + kRegConfigCtrl, cfg);
    wr(kLink + kRegMainlinkCtrl, (1u << 25) | 1u); /* frame boundary, enable */

    /* Wake sink (SET_POWER = D0) */
    const uint8_t d0 = 0x01u;
    (void)auxDpcdWrite(0x00600u, &d0, 1u);
    IODelay(2000);

    /* Write LINK_BW_SET & LANE_COUNT_SET */
    uint8_t linkCfg[2];
    linkCfg[0] = (uint8_t)(linkRateMbps / 270u); /* 0x06=1.62, 0x0a=2.7, 0x14=5.4, 0x1e=8.1 */
    linkCfg[1] = (uint8_t)(lanes | (enhanced ? 0x80u : 0x00u));
    if (auxDpcdWrite(0x00100u, linkCfg, 2u) < 0) {
        gDp.lastErr = -102;
        return false;
    }

    /* Stage 1: Clock Recovery (TPS1) */
    wr(kLink + kRegStateCtrl, 0x01u); /* TPS1 */
    uint8_t v = 0u, p = 0u;
    uint8_t st[6] = {};
    bool okCr = false;
    for (int iter = 0; iter < 5; ++iter) {
        DpPhy::setSwingPre(linkRateMbps, v, p);
        uint8_t train[5];
        train[0] = 0x21u; /* SCRAMBLING_DISABLE | TPS1 */
        const uint8_t laneByte = (uint8_t)(v | (v == 3u ? 0x04u : 0u) | (p << 3) | (p == 3u ? 0x20u : 0u));
        for (uint32_t i = 0; i < lanes; ++i) train[1u + i] = laneByte;
        if (auxDpcdWrite(0x00102u, train, 1u + lanes) < 0) {
            gDp.lastErr = -103;
            return false;
        }
        IODelay(trainingDelayUs(gDp.dpcd, true));
        if (auxDpcdRead(0x00202u, st, 6u) < 0) {
            gDp.lastErr = -104;
            return false;
        }
        ++attempt.cr;
        memcpy(attempt.status, st, sizeof(st));
        if (crDone(st, lanes)) {
            okCr = true;
            break;
        }
        extractAdjust(st, lanes, v, p);
    }
    if (!okCr) {
        gDp.lastErr = -105;
        return false;
    }

    /* Stage 2: Channel Equalization (TPS2 or TPS3) */
    const uint32_t eqPatHw = (tps3 && linkRateMbps >= 5400u) ? 0x04u : 0x02u;
    const uint8_t eqPatDpcd = (tps3 && linkRateMbps >= 5400u) ? 0x23u : 0x22u;
    wr(kLink + kRegStateCtrl, eqPatHw);
    bool okEq = false;
    for (int iter = 0; iter < 6; ++iter) {
        DpPhy::setSwingPre(linkRateMbps, v, p);
        uint8_t train[5];
        train[0] = eqPatDpcd;
        const uint8_t laneByte = (uint8_t)(v | (v == 3u ? 0x04u : 0u) | (p << 3) | (p == 3u ? 0x20u : 0u));
        for (uint32_t i = 0; i < lanes; ++i) train[1u + i] = laneByte;
        if (auxDpcdWrite(0x00102u, train, 1u + lanes) < 0) {
            gDp.lastErr = -106;
            return false;
        }
        IODelay(trainingDelayUs(gDp.dpcd, false));
        if (auxDpcdRead(0x00202u, st, 6u) < 0) {
            gDp.lastErr = -107;
            return false;
        }
        ++attempt.eq;
        memcpy(attempt.status, st, sizeof(st));
        if (!crDone(st, lanes)) {
            gDp.lastErr = -108;
            return false;
        }
        if (eqDone(st, lanes)) {
            okEq = true;
            break;
        }
        extractAdjust(st, lanes, v, p);
    }
    if (!okEq) {
        gDp.lastErr = -109;
        return false;
    }

    /* End training: send normal idle / video mode */
    const uint8_t patOff = 0x00u;
    if (auxDpcdWrite(0x00102u, &patOff, 1u) < 0) {
        gDp.lastErr = -113;
        return false;
    }
    wr(kLink + kRegStateCtrl, 0x00u);
    wr(kLink + kRegStateCtrl, 0x100u); /* PUSH_IDLE */

    gDp.trainedRateMbps = linkRateMbps;
    gDp.trainedLanes = lanes;
    gDp.swingLvl = v;
    gDp.preLvl = p;
    return true;
}

// Non-DSC RGB888, without boundary modulation. Minimize excess valid
// symbols over the legal 32..64 TU sizes. The second half of VALID_BOUNDARY
// is the initial FIFO delay in link clocks, not another symbol count.
static bool programTransferUnit(const ModeTiming &m, uint32_t linkKhz, uint32_t lanes) {
    const uint64_t capacity = (uint64_t)linkKhz * lanes;
    const uint64_t demand = (uint64_t)m.pclkKhz * 3u;
    if (!demand || demand > capacity) return false;
    uint64_t excess = capacity;
    uint32_t unit = 0, valid = 0;
    for (uint32_t size = 32u; size <= 64u; ++size) {
        const uint64_t need = demand * size;
        const uint32_t count = (uint32_t)((need + capacity - 1u) / capacity);
        const uint64_t error = count * capacity - need;
        if (error < excess) {
            excess = error;
            unit = size;
            valid = count;
        }
    }
    if (!valid) return false;
    const uint64_t units = (m.hActive * 3u) / valid + 1u;
    const uint64_t extraPixels = (units * excess + 3u * capacity - 1u) / (3u * capacity);
    const uint64_t delay = unit - valid + (extraPixels * linkKhz + m.pclkKhz - 1u) / m.pclkKhz +
                           (4u * linkKhz + m.pclkKhz - 1u) / m.pclkKhz;
    if (delay > 1023u || delay * m.pclkKhz > (uint64_t)m.hBlank * linkKhz) return false;
    wr(kLink + kRegTu, unit - 1u);
    wr(kLink + kRegValidBoundary, valid | ((uint32_t)delay << 16));
    wr(kLink + kRegValidBoundary2, 0u);
    return true;
}

static bool configureVideoOutput(const ModeTiming &m, bool enableBist, bool enableScanout) {
    if (!m.valid || gDp.trainedRateMbps == 0u || gDp.trainedLanes == 0u) return false;
    if (!routeCurrent()) return false;
    gDp.evidence.videoFailure = nullptr;
    uint32_t mvid = 0, nvid = 0;
    if (!DpPhy::configurePixelClock(m.pclkKhz, gDp.trainedRateMbps, mvid, nvid)) {
        gDp.evidence.videoFailure = "pixel_clock";
        gDp.lastErr = -120;
        return false;
    }

    const uint32_t hTotal = m.hActive + m.hBlank;
    const uint32_t vTotal = m.vActive + m.vBlank;
    const uint32_t hStart = m.hBlank - m.hFront;
    const uint32_t vStart = m.vBlank - m.vFront;

    /* Program DP link MSA timing registers */
    wr(kLink + kRegTotalHorVer, hTotal | (vTotal << 16));
    wr(kLink + kRegStartHorVer, hStart | (vStart << 16));
    const uint32_t pol = (m.hSyncNeg ? 0x8000u : 0u) | (m.vSyncNeg ? 0x80000000u : 0u);
    wr(kLink + kRegSyncWidthPol, m.hSync | (m.vSync << 16) | pol);
    wr(kLink + kRegActiveHorVer, m.hActive | (m.vActive << 16));
    wr(kLink + kRegMisc1Misc0, (1u << 5) | 0x01u); /* 8bpc RGB synchronous clock */

    const uint32_t lclkKhz = gDp.trainedRateMbps * 100u; /* symbol rate in kHz (Mbps * 1000 / 10) */
    wr(kLink + kRegSwMvid, mvid);
    wr(kLink + kRegSwNvid, nvid);

    if (!programTransferUnit(m, lclkKhz, gDp.trainedLanes)) {
        gDp.evidence.videoFailure = "transfer_unit";
        gDp.lastErr = -122;
        return false;
    }

    /* Reset P0 TPG/BIST before switching output mode */
    wr(kP0 + kRegTimingEngineEn, 0u);
    wr(kP0 + kRegTpgMainCtrl, 0u);
    wr(kP0 + kRegBistEnable, 0u);

    if (enableBist) {
        DpScanout::stop();
        gDp.scanoutActive = false;
        wr(kP0 + kRegIntfHsyncCtl, (hTotal << 16) | m.hSync);
        wr(kP0 + kRegIntfVsyncPerF0, vTotal * hTotal);
        wr(kP0 + kRegIntfVsyncPwF0, m.vSync * hTotal);
        wr(kP0 + kRegIntfDispVStartF0, vStart * hTotal);
        wr(kP0 + kRegIntfDispVEndF0, (vStart + m.vActive) * hTotal - 1u);
        wr(kP0 + kRegIntfActVStartF0, 0u);
        wr(kP0 + kRegIntfActVEndF0, 0u);
        wr(kP0 + kRegIntfDispHctl, ((hStart + m.hActive - 1u) << 16) | hStart);
        wr(kP0 + kRegIntfActHctl, 0u);
        wr(kP0 + kRegIntfPolCtl, (m.hSyncNeg ? 1u : 0u) | (m.vSyncNeg ? 2u : 0u));
        wr(kP0 + kRegIntfConfig, 0u);
        wr(kP0 + kRegTpgVideoCfg, 0x05u); /* BPP_8BIT | RGB */
        wr(kP0 + kRegBistEnable, 0x01u);
        wr(kP0 + kRegTimingEngineEn, 0x01u);
        wr(kP0 + kRegTpgMainCtrl, 0x100u); /* CHECKERED_RECT_PATTERN */
    } else if (enableScanout) {
        gDp.bistActive = false;
        if (!DpScanout::start(m.hActive, m.hBlank, m.hFront, m.hSync,
                              m.vActive, m.vBlank, m.vFront, m.vSync,
                              m.hSyncNeg, m.vSyncNeg)) {
            wr(kLink + kRegStateCtrl, 0x100u); /* PUSH_IDLE */
            gDp.scanoutActive = false;
            gDp.stage = 4;
            gDp.evidence.videoFailure = DpScanout::gScanout.failure;
            gDp.lastErr = -121;
            return false;
        }
    } else {
        DpScanout::stop();
        wr(kLink + kRegStateCtrl, 0x100u); /* PUSH_IDLE */
        gDp.bistActive = false;
        gDp.scanoutActive = false;
        gDp.stage = 4;
        return true;
    }
    wr(kLink + kRegStateCtrl, 0x80u); /* SEND_VIDEO */
    // DPU frame progress precedes SEND_VIDEO. Allow the transmitter its
    // own video-ready window (MSM WAIT_FOR_VIDEO_READY_TIMEOUT = HZ/2).
    for (unsigned i = 0; i < 500u && routeCurrent(); ++i) {
        const uint32_t status = rd(kLink + kRegMainlinkReady);
        if (status != UINT32_MAX && (status & 1u)) {
            gDp.bistActive = enableBist;
            gDp.scanoutActive = !enableBist;
            gDp.stage = 5;
            gDp.lastErr = 0;
            return true;
        }
        IOSleep(1);
    }
    DpScanout::stop();
    wr(kP0 + kRegTpgMainCtrl, 0u);
    wr(kP0 + kRegTimingEngineEn, 0u);
    wr(kP0 + kRegBistEnable, 0u);
    wr(kLink + kRegStateCtrl, 0x100u);
    gDp.bistActive = gDp.scanoutActive = false;
    gDp.stage = 4;
    gDp.evidence.videoFailure = "video_ready";
    gDp.lastErr = -123;
    return false;
}

static bool validTrial(int plan) {
    if (!plan || plan == 10 || plan == 90) return true;
    if (plan < 0) return false;
    const TrialOptions t(plan);
    if (t.level < 2 || t.level > 8 || t.path > 5 || t.policy > 3 ||
        t.speed > 3 || t.timing > 3 || t.block > 2 ||
        (t.lanes && t.lanes != 1 && t.lanes != 2 && t.lanes != 4)) return false;
    if (t.policy && t.path != 1 && t.path != 3) return false;
    if (t.level < 6 && (t.speed || t.timing || t.lanes)) return false;
    if (t.level < 4) return !t.block && (t.path == 1 || t.path == 2);
    return true;
}

static void resetTrial(unsigned plan) {
    const uint32_t sequence = gDp.discovery.sequence + 1u;
    gDp.trial = plan;
    gDp.evidence = {};
    gDp.discovery = {};
    auto &d = gDp.discovery;
    d.sequence = sequence;
    d.notice = gDp.altNotifyCount;
    d.orientation = gDp.orientation;
}

// Path 5 also leaves SBU alone but tries the PHY-first reset order.
static bool beginTrial(unsigned plan, bool hostReady) {
    resetTrial(plan);
    auto &d = gDp.discovery;
    const TrialOptions t(plan);
    const unsigned level = t.level, path = t.path;
    if (!plan || ((path == 0 || path == 5) && level >= 4)) return true;
    if (!auxRouteCurrent()) {
        gDp.stage = -2;
        gDp.lastErr = -19;
        return false;
    }
    // A manual switch trial runs before the normal PHY/CDC handoff.
    // Apply the same live USB-session check before touching the switch.
    if (level >= 2 && !hostReady && (!tb710fu_cdc_usb_session || tb710fu_cdc_usb_session())) {
        gDp.stage = -2;
        gDp.lastErr = -16;
        return false;
    }
    d.switchAttempted = level >= 3;
    const unsigned depth = level < 3 ? level : 3;
    gDp.busSequence = d.sequence;
    d.switchResult = t.policy ?
        tb710fu_dp_aux_run_policy(gDp.orientation == 1, auxRouteCurrent, depth, false, t.policy) :
        tb710fu_dp_aux_run(gDp.orientation == 1, auxRouteCurrent, depth, path == 2 || path == 4);
    gDp.evidence.busResult = tb710fu_dp_aux_status();
    gDp.auxClaimed = d.switchResult == 1 || d.switchResult < 0;
    if (d.switchResult != (level < 3 ? 2 : 1) || !routeCurrent()) {
        gDp.stage = -2;
        gDp.lastErr = -19;
        return false;
    }
    return level > 3;
}

// Do not combine data from different attempts after a short read.
static int readCaps(uint32_t base, uint8_t *dst, int *last = nullptr, bool *timeouts = nullptr) {
    const unsigned chunk = TrialOptions(gDp.trial).chunk();
    if (chunk == 16) return auxDpcdRead(base, dst, 16, last, timeouts);
    uint8_t tmp[16] = {};
    for (unsigned pos = 0; pos < 16; pos += chunk) {
        int rc = auxDpcdRead(base + pos, tmp + pos, chunk, last, timeouts);
        if (rc != int(chunk)) return rc < 0 ? rc : -5;
    }
    memcpy(dst, tmp, sizeof(tmp));
    return 16;
}

static void recordTrial() {
    auto &e = gDp.evidence;
    if (!gDp.discovery.sequence || e.stopped) return;
    e.stage = gDp.stage;
    e.error = gDp.lastErr;
    e.hw = gDp.hwVersion;
    e.phy = unsigned(DpPhy::gPhy.auxReady) | (unsigned(DpPhy::gPhy.pllReady) << 1);
    if (gDp.mapped && DpPhy::gPhy.auxReady && routeCurrent()) {
        e.auxCtrl = rd(kAux + kRegAuxCtrl);
        e.auxPhy = rd(kAux + kRegAuxPhyIntSt);
        DpPhy::readAuxConfig(e.phyCfg);
    }
    e.lanes = gDp.trainedLanes;
    e.rate = gDp.trainedRateMbps;
    e.display = unsigned(gDp.bistActive) | (unsigned(gDp.scanoutActive) << 1);
    e.frames = DpScanout::frameCount();
    e.edid = unsigned(gDp.edidValid);
    e.width = gDp.mode.hActive;
    e.height = gDp.mode.vActive;
    e.hz = gDp.mode.refreshHz;
    memcpy(e.caps, gDp.dpcd, sizeof(e.caps));
    e.finished = true;
}

static void stopLocked() {
    recordTrial();
    gDp.evidence.stopped = true;
    DpScanout::stop();
    // A failed map, rail vote or AUX setup does not authorize controller I/O.
    if (gDp.mapped && DpPhy::gPhy.auxReady) {
        if (gDp.bistActive || gDp.scanoutActive) {
            wr(kP0 + kRegTpgMainCtrl, 0u);
            wr(kP0 + kRegTimingEngineEn, 0u);
            wr(kP0 + kRegBistEnable, 0u);
        }
        if (DpPhy::gPhy.pllReady) wr(kLink + kRegMainlinkCtrl, 0u);
        wr(kAux + kRegAuxCtrl, 0u);
    }
    DpPhy::powerOff();
    if (gDp.auxClaimed) gDp.auxClaimed = !tb710fu_dp_aux_restore();
    if (gDp.borrowedCdc) {
        tb710fu_cdc_reclaim_from_host();
        gDp.borrowedCdc = false;
    }
    gDp.stage = gDp.lastErr = 0;
    gDp.hwVersion = 0;
    gDp.edidValid = gDp.bistActive = gDp.scanoutActive = false;
    gDp.trainedRateMbps = gDp.trainedLanes = 0;
    gDp.swingLvl = gDp.preLvl = 0;
    gDp.mode = {};
    memset(gDp.dpcd, 0, sizeof(gDp.dpcd));
    strlcpy(gDp.monitorName, "none", sizeof(gDp.monitorName));
}

// Hold the hardware lock across a synchronous stop, never the event lock.
// In particular the shared PHY must be quiescent before CDC can reclaim it.
static void setAvailable(bool &flag, bool value, bool available, bool unblank = false) {
    IOLock *lock = routeLock();
    if (!lock) return;
    IOLockLock(lock);
    if (flag == value) {
        // GOP may finish probing after a boot-attached monitor trained.
        // A repeated unblank can retry stage 4 without retraining stage 5.
        if (unblank && gRoute.hpd) queueLocked(false, true);
        IOLockUnlock(lock);
        return;
    }
    flag = value;
    IOLock *hardware = gDp.lock;
    if (available && gRoute.hpd) queueLocked(true);
    IOLockUnlock(lock);
    if (!available && hardware) {
        IOLockLock(hardware);
        if (gDp.stage || DpPhy::gPhy.rail || gDp.auxClaimed) stopLocked();
        IOLockUnlock(hardware);
    }
}

static void setHostReady(bool ready) { setAvailable(gRoute.hostReady, ready, ready); }
static void setDeviceReady(bool ready) { setAvailable(gRoute.deviceReady, ready, ready); }
static void setDisplayPower(bool on) { setAvailable(gRoute.suspended, !on, on, on); }

static void runBringupLocked(uint8_t lanes, bool hostReady) {
    if (!gDp.mapped) {
        if (!mapMmio(gDp.dp, kDpBase, kDpBytes)) {
            gDp.stage = -1;
            gDp.lastErr = -12;
            return;
        }
        gDp.mapped = true;
    }

    const bool reverse = (gDp.orientation == 1u);
    const bool dpOnly4Lane = lanes == 4u;
    if (!hostReady) {
        // An adapter with no USB function may never trigger the host path.
        // Borrow the CDC pause only for a confirmed non-data partner, and
        // never take it from an active session. No USB or PD role swap.
        if (!tb710fu_cdc_usb_session || tb710fu_cdc_usb_session() ||
            !tb710fu_cdc_yield_to_host || !tb710fu_cdc_reclaim_from_host) {
            gDp.stage = -2;
            gDp.lastErr = -16;
            return;
        }
        gDp.borrowedCdc = true;
        if (!tb710fu_cdc_yield_to_host() || !routeCurrent()) {
            gDp.stage = -2;
            gDp.lastErr = -19;
            return;
        }
    }
    if (!initAux(reverse, dpOnly4Lane, gDp.trial % 10 >= 3)) {
        gDp.stage = -2;
        gDp.lastErr = -19;
        return;
    }
    gDp.stage = 1;

    int dpcdResult = 0;
    bool timeoutsOnly = false;
    int discovery = readCaps(0, gDp.dpcd, &dpcdResult, &timeoutsOnly);
    // A hub can assert HPD before its upstream AUX port responds. As on
    // Xiaomi PianoDp, allow a bounded settle window on the actual path.
    // Before switching SBU the same wait only tested the inherited route.
    // A repeated identical HPD-high does not queue another worker. Check the
    // stricter notice serial for switch writes only, not for DPCD reads.
    auto waitForSink = [&]() {
        for (unsigned round = 0; round < 15u; ++round) {
            if (!routeCurrent()) {
                dpcdResult = -19;
                break;
            }
            // Only dpWorker starts a link. Let a synchronous stop tear it
            // down while asleep, without consuming the next route's events.
            IOLockUnlock(gDp.lock);
            IOSleep(150);
            IOLockLock(gDp.lock);
            if (gDp.stage != 1 || !DpPhy::gPhy.auxReady) return false;
            if (!routeCurrent()) {
                dpcdResult = -19;
                break;
            }

            uint8_t revision = 0;
            bool probeTimeout = true;
            const int rc = auxTransferOnce(true, true, 0u, &revision, 1u, false, false, &probeTimeout);
            gDp.discovery.probeResult = rc;
            gDp.discovery.revision = revision;
            if (rc == 1 && !revision) ++gDp.discovery.zeroVersions;
            if (rc == -60 && probeTimeout) continue;
            timeoutsOnly = false; // A reply, even REV=0, rules out switching the AUX route.
            if (rc < 0) {
                dpcdResult = rc;
                break;
            }
            if (rc != 1 || !revision) continue;
            discovery = readCaps(0, gDp.dpcd, &dpcdResult);
            break;
        }
        return true;
    };
    if (discovery < 0 && timeoutsOnly && !waitForSink()) return;
    // One native SE3 lease per failed discovery. A silent controller, an
    // AUX reply, or a stale cable must never cause us to reroute SBU.
    auto &sample = gDp.discovery;
    if (!gDp.trial && discovery < 0 && dpcdResult == -60 && timeoutsOnly && !gDp.auxClaimed &&
        sample.reads && sample.probes && sample.timeouts == sample.reads + sample.probes &&
        auxRouteCurrent()) {
        sample.switchAttempted = true;
        gDp.busSequence = sample.sequence;
        sample.switchResult = tb710fu_dp_aux_claim(reverse, auxRouteCurrent);
        gDp.evidence.busResult = tb710fu_dp_aux_status();
        // A failed transfer may still have changed hardware. Retain ownership
        // until the switch and any borrowed FIFO settings have been restored.
        gDp.auxClaimed = sample.switchResult != 0;
        if (sample.switchResult == 1 && routeCurrent()) {
            discovery = readCaps(0, gDp.dpcd, &dpcdResult, &timeoutsOnly);
            if (discovery < 0 && timeoutsOnly && !sample.silent && !waitForSink()) return;
        }
    }
    if (discovery < 0) {
        gDp.stage = -3;
        gDp.lastErr = dpcdResult;
        printf("TB710FU DP: DPCD read failed (hw=0x%08x)\n", gDp.hwVersion);
        return;
    }
    gDp.stage = 2;

    if (gDp.dpcd[14] & 0x80u) {
        uint8_t extended[16] = {};
        if (readCaps(0x02200u, extended) == 16 && extended[0] >= gDp.dpcd[0])
            memcpy(gDp.dpcd, extended, sizeof(extended));
        if (!routeCurrent()) return;
    }
    const TrialOptions trial(gDp.trial);
    if (trial.level == 4) return;
    uint8_t extension[128] = {};
    bool haveCta = false;
    if (trial.timing) {
        // A manual fixed-timing experiment still needs valid live DPCD,
        // training and enough link bandwidth. Never invent EDID success.
        gDp.edidValid = false;
        gDp.evidence.edidResult[0] = "skipped";
        if (!gDp.dpcd[0] || gDp.dpcd[0] == 0xff || !routeCurrent()) {
            gDp.stage = -3;
            gDp.lastErr = -19;
            return;
        }
    } else {
        gDp.edidValid = readEdidBlock(0u, gDp.edid, trial.chunk());
        if (!gDp.edidValid) {
            gDp.stage = -3;
            gDp.lastErr = -110;
            return;
        }
        haveCta = gDp.edid[126] && readEdidBlock(128u, extension, trial.chunk());
    }
    gDp.stage = 3;
    if (trial.level == 5) return;

    uint32_t maxLanes = gDp.dpcd[2] & 0x1fu;
    if (maxLanes != 1u && maxLanes != 2u && maxLanes != 4u) {
        gDp.stage = -4;
        gDp.lastErr = -111;
        return;
    }
    if (maxLanes > lanes) maxLanes = lanes;
    if (trial.lanes > maxLanes) {
        gDp.stage = -4;
        gDp.lastErr = -111;
        return;
    }
    if (trial.lanes) maxLanes = trial.lanes;
    const bool enhanced = (gDp.dpcd[2] & 0x80u) != 0u;
    const bool tps3 = (gDp.dpcd[2] & 0x40u) != 0u;
    const uint32_t maxRate = (uint32_t)gDp.dpcd[1] * 270u;
    static constexpr uint32_t rates[] = {5400u, 2700u, 1620u};
    bool trained = false;
    gDp.lastErr = -112;
    for (uint32_t rate : rates) {
        if (rate > maxRate || (trial.rate() && trial.rate() != rate)) continue;
        // 8b/10b mainlink with three RGB bytes per pixel.
        const uint32_t limitKhz = rate * 100u * maxLanes / 3u;
        if (trial.timing) {
            gDp.mode = {};
            considerMode(gDp.mode, trial.timing == 1 ? vga : trial.timing == 2 ? hd : full, limitKhz);
        } else {
            parseEdid(gDp.edid, haveCta ? extension : nullptr, limitKhz, gDp.mode, gDp.monitorName);
        }
        if (!gDp.mode.valid) break;
        if (trainLink(rate, maxLanes, reverse, enhanced, tps3)) {
            trained = true;
            break;
        }
        gDp.evidence.training[rate == 5400 ? 0 : rate == 2700 ? 1 : 2].error = gDp.lastErr;
    }
    if (!trained) {
        gDp.stage = -4;
        printf("TB710FU DP: link training failed err=%d (dpcd=%02x.%02x.%02x)\n",
               gDp.lastErr, gDp.dpcd[0], gDp.dpcd[1], gDp.dpcd[2]);
        return;
    }

    gDp.stage = 4;
    gDp.lastErr = 0;
    printf("TB710FU DP: trained %ux%uMbps '%s' %ux%u@%uHz (edid=%d)\n",
           gDp.trainedLanes, gDp.trainedRateMbps, gDp.monitorName,
           gDp.mode.hActive, gDp.mode.vActive, gDp.mode.refreshHz, gDp.edidValid ? 1 : 0);

    if (gDp.trial) {
        if (trial.level >= 7)
            (void)configureVideoOutput(gDp.mode, trial.level == 7, trial.level == 8);
    } else if (gDp.bistWanted || gDp.scanoutWanted) {
        (void)configureVideoOutput(gDp.mode, gDp.bistWanted, gDp.scanoutWanted);
    }
}

// OnePlus DpHotplug::settled checks DPCD 0x200 before tearing down a live
// output. Re-read the display through normal bring-up on a downstream change.
static bool activeLinkStable() {
    // OnePlus DpHotplug::settled: a short HPD IRQ from a dock can precede
    // lane lock or the return of its downstream sink. Keep the existing
    // stream and the borrowed AUX route during that interval.
    constexpr unsigned stepMs = 100, relockMs = 200, missingMs = 1500;
    for (unsigned waited = 0; ; waited += stepMs) {
        if (gDp.stage != 5 || !gDp.scanoutActive || !gDp.scanoutWanted || gDp.bistWanted ||
            !gDp.trainedLanes || !routeCurrent()) return false;
        uint8_t sink[8] = {};
        // One status snapshot per poll. Avoid multiplying the wait window
        // by the seven attempts used for initial capability discovery.
        const int rc = auxTransferOnce(true, true, 0x00200u, sink, sizeof(sink), false, false);
        if (!routeCurrent()) return false;
        bool present = rc == 8;
        if (present && gDp.dpcd[0] >= 0x11u && (gDp.dpcd[5] & 1u)) {
            if (sink[4] & 0x40u) return false;  // A downstream port actually changed.
            const unsigned countMask = gDp.dpcd[0] >= 0x12u ? 0xbfu : 0x3fu;
            present = (sink[0] & countMask) != 0;
        }
        if (present && eqDone(sink + 2, gDp.trainedLanes)) return true;
        if (waited >= (present ? relockMs : missingMs)) return false;
        IOLockUnlock(gDp.lock);
        IOSleep(stepMs);
        IOLockLock(gDp.lock);
    }
}

static void dpWorker(void *, wait_result_t) {
    for (;;) {
        IOLockLock(gRoute.lock);
        while (!gRoute.pending || gRoute.panPending)
            IOLockSleep(gRoute.lock, &gRoute.pending, THREAD_UNINT);
        IOLockUnlock(gRoute.lock);

        IOLockLock(gDp.lock);
        IOLockLock(gRoute.lock);
        // An ACK may have started while we waited for the hardware lock.
        if (gRoute.panPending) {
            IOLockUnlock(gRoute.lock);
            IOLockUnlock(gDp.lock);
            continue;
        }
        gDp.port = gRoute.port;
        gDp.orientation = gRoute.orientation;
        gDp.muxCtrl = gRoute.mux;
        gDp.svid = gRoute.svid;
        gDp.pinAssignment = gRoute.pin;
        gDp.hpdState = gRoute.hpd;
        gDp.hpdIrq = gRoute.irq;
        gDp.altNotifyCount = gRoute.count;
        const unsigned trial = gRoute.trial;
        const bool retrain = gRoute.retrain;
        const bool checkActiveLink = gRoute.checkActiveLink;
        gRoute.checkActiveLink = false;
        const bool retryScanout = gRoute.retryScanout;
        const bool hostReady = gRoute.hostReady;
        const bool ready = (hostReady || (gRoute.deviceReady && gRoute.noUsb)) && !gRoute.suspended;
        gRoute.pending = gRoute.retrain = gRoute.retryScanout = false;
        IOLockUnlock(gRoute.lock);

        const uint8_t lanes = altmode_dp_lanes(gDp.svid, gDp.orientation, gDp.muxCtrl, gDp.pinAssignment);
        if (trial == 90) {
            // Administrative stop, also usable after unplug. Never start a
            // link or borrow a new bus while returning the previous lease.
            if (gDp.stage || DpPhy::gPhy.rail || gDp.auxClaimed) stopLocked();
            resetTrial(trial);
            gDp.evidence.busResult = gDp.auxClaimed ? "restore_pending" : "released";
            gDp.lastErr = gDp.auxClaimed ? -16 : 0;
            recordTrial();
            gDp.evidence.stopped = true;
        } else if (!ready || !gDp.hpdState || !lanes) {
            if (gDp.stage || DpPhy::gPhy.rail || gDp.auxClaimed) stopLocked();
        } else if (checkActiveLink && (activeLinkStable() || !routeCurrent())) {
            // Keep a stable stream. A concurrent detach or new route owns
            // the next pass and must not be started with the old lane map.
            IOLockUnlock(gDp.lock);
            continue;
        } else if (retryScanout) {
            if ((!trial || TrialOptions(trial).level == 8) && gDp.stage == 4 && gDp.lastErr == -121 && gDp.scanoutWanted &&
                !gDp.scanoutActive && !gDp.bistWanted) {
                (void)configureVideoOutput(gDp.mode, false, true);
                recordTrial();
            }
        } else if (retrain || gDp.stage < 4) {
            if (gDp.stage || DpPhy::gPhy.rail || gDp.auxClaimed) stopLocked();
            if (gDp.auxClaimed) {
                // A command blocked by the previous lease still needs a
                // fresh receipt. Never label stale bus data a new transfer.
                resetTrial(trial);
                gDp.evidence.busResult = "restore_pending";
                gDp.lastErr = -16;
                recordTrial();
                gDp.evidence.stopped = true;
                IOLockUnlock(gDp.lock);
                continue;
            }
            if (beginTrial(trial, hostReady)) runBringupLocked(lanes, hostReady);
            recordTrial();
            if (gDp.stage < 0 || (trial && (TrialOptions(trial).level <= 6 || gDp.lastErr)) ||
                (gDp.auxClaimed && !routeCurrent())) {
                const int stage = gDp.stage, error = gDp.lastErr;
                stopLocked();
                if (stage < 0) gDp.stage = stage;
                gDp.lastErr = error;
            }
        } else if (!trial && (gDp.bistWanted != gDp.bistActive ||
                   (!gDp.bistWanted && gDp.scanoutWanted != gDp.scanoutActive))) {
            (void)configureVideoOutput(gDp.mode, gDp.bistWanted, gDp.scanoutWanted);
            recordTrial();
        }
        IOLockUnlock(gDp.lock);
    }
}

static int dpStatusSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    char buf[576];
    IOLockLock(gDp.lock);
    // Same lock order as dpWorker. Distinguish its last processed PAN
    // (alt) from a pending notification and the current ownership gates.
    IOLockLock(gRoute.lock);
    const bool host = gRoute.hostReady, device = gRoute.deviceReady, noUsb = gRoute.noUsb;
    const bool asleep = gRoute.suspended, pending = gRoute.pending;
    const uint8_t lanes = altmode_dp_lanes(gRoute.svid, gRoute.orientation, gRoute.mux, gRoute.pin);
    IOLockUnlock(gRoute.lock);
    snprintf(buf, sizeof(buf),
             "stage=%d err=%d hw=0x%08x alt=(cnt=%u port=%u orient=%u mux=%u svid=0x%04x pin=%u hpd=%u irq=%u) "
             "gate=(host=%d device=%d nousb=%d sleep=%d pending=%d lanes=%u) "
             "phy=(aux=%d pll=%d dp4=%d) dpcd=(%02x,%02x,%02x) "
             "edid=(ok=%d name=%s mode=%ux%u@%u pclk=%ukHz) "
             "link=(%ux%uMbps sw=%u pre=%u) bist=%d scanout=(en=%d active=%d frames=%u fb=%ux%u)",
             gDp.stage, gDp.lastErr, gDp.hwVersion,
             gDp.altNotifyCount, gDp.port, gDp.orientation, gDp.muxCtrl, gDp.svid,
             gDp.pinAssignment, gDp.hpdState, gDp.hpdIrq,
             host, device, noUsb, asleep, pending, lanes,
             DpPhy::gPhy.auxReady ? 1 : 0, DpPhy::gPhy.pllReady ? 1 : 0, DpPhy::gPhy.dpOnly4Lane ? 1 : 0,
             gDp.dpcd[0], gDp.dpcd[1], gDp.dpcd[2],
             gDp.edidValid ? 1 : 0, gDp.monitorName[0] ? gDp.monitorName : "none",
             gDp.mode.hActive, gDp.mode.vActive, gDp.mode.refreshHz, gDp.mode.pclkKhz,
             gDp.trainedLanes, gDp.trainedRateMbps, gDp.swingLvl, gDp.preLvl,
             gDp.bistActive ? 1 : 0,
             gDp.scanoutWanted ? 1 : 0, gDp.scanoutActive ? 1 : 0,
             DpScanout::frameCount(), DpScanout::gScanout.fbW, DpScanout::gScanout.fbH);
    IOLockUnlock(gDp.lock);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

static int dpAuxDiagSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    IOLockLock(gDp.lock);
    const AuxDiscovery d = gDp.discovery;
    const unsigned chunk = TrialOptions(gDp.trial).chunk();
    IOLockUnlock(gDp.lock);
    char buf[320];
    snprintf(buf, sizeof(buf),
             "seq=%u cnt=%u orient=%u reads%u=%u retries%u=%u probes1=%u silent=%u timeout_only=%u "
             "irq_or=0x%08x read_irq=0x%08x probe_irq=0x%08x probe_rc=%d rev=0x%02x zero_rev=%u",
             d.sequence, d.notice, d.orientation, chunk, d.reads, chunk, d.reads ? d.reads - 1u : 0u, d.probes,
             d.silent, d.timeouts, d.irqOr, d.lastReadIrq, d.lastProbeIrq, d.probeResult, d.revision, d.zeroVersions);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

static int dpScanoutSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = gDp.scanoutWanted ? 1 : 0;
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    IOLockLock(gDp.lock);
    gDp.scanoutWanted = (val != 0);
    requestOutput(false);
    IOLockUnlock(gDp.lock);
    return 0;
}

static int dpBistSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = gDp.bistWanted ? 1 : 0;
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    IOLockLock(gDp.lock);
    gDp.bistWanted = (val != 0);
    requestOutput(false);
    IOLockUnlock(gDp.lock);
    return 0;
}

static int dpRetrainSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    int val = 0;
    const int err = sysctl_handle_int(oid, &val, 0, req);
    if (err || !req->newptr) return err;
    if (val != 0) {
        requestOutput(true);
    }
    return 0;
}

static int dpWcdStatusSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    char buf[224];
    IOLockLock(gDp.lock);
    const auto &d = gDp.discovery;
    snprintf(buf, sizeof(buf),
             "transport=%s auto=%u seq=%u orient=%u tried=%u result=%d held=%u reason=%s",
             gDp.trial == 90 ? "release" : gDp.trial % 10 == 2 || gDp.trial % 10 == 4 ? "gpio" :
             (TrialOptions(gDp.trial).level >= 4 && (gDp.trial % 10 == 0 || gDp.trial % 10 == 5)) ?
                 "inherited" : "geni-se3", unsigned(!gDp.trial),
             d.sequence, d.orientation, unsigned(d.switchAttempted), d.switchResult,
             unsigned(gDp.auxClaimed), !gDp.evidence.busResult ? "none" :
                 gDp.trial == 90 ? gDp.evidence.busResult : tb710fu_dp_aux_status());
    IOLockUnlock(gDp.lock);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

// Keep the preselection marker out of the worker and TrialOptions. A
// preselection is visible in the selector, never in a completed receipt.
static constexpr int kOnConnect = 10000000;
static int dpTrialSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    IOLockLock(gRoute.lock);
    int plan = gRoute.nextTrial ? kOnConnect + int(gRoute.nextTrial) : int(gRoute.trial);
    const unsigned notice = gRoute.count;
    IOLockUnlock(gRoute.lock);
    int err = sysctl_handle_int(oid, &plan, 0, req);
    if (err || !req->newptr) return err;
    const bool arm = plan >= kOnConnect;
    if (arm) plan -= kOnConnect;
    if (!validTrial(plan) || (arm && (!plan || plan == 90))) return EINVAL;
    IOLockLock(gRoute.lock);
    if (arm) {
        if (gRoute.hpd || gRoute.count != notice || gRoute.panPending || gRoute.suspended || gRoute.pending) {
            err = ENXIO;
        } else {
            // No MMIO and no worker wakeup until a real cable is reported.
            gRoute.trial = 0;
            gRoute.nextTrial = unsigned(plan);
        }
    } else if (plan == 90 && (gRoute.count != notice || gRoute.panPending || gRoute.suspended)) {
        err = ENXIO;
    } else if (plan && plan != 90 && (!gRoute.hpd || gRoute.count != notice || gRoute.panPending || gRoute.suspended ||
                 !altmode_dp_lanes(gRoute.svid, gRoute.orientation, gRoute.mux, gRoute.pin))) {
        err = ENXIO;
    } else {
        gRoute.nextTrial = 0;
        gRoute.trial = unsigned(plan);
        queueLocked(true);
    }
    IOLockUnlock(gRoute.lock);
    return err;
}

static int dpBusSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    char buf[1536];
    IOLockLock(gDp.lock);
    const unsigned seq = gDp.discovery.sequence;
    const int n = snprintf(buf, sizeof(buf), "seq=%u bus_seq=%u ", seq, gDp.busSequence);
    if (gDp.evidence.busResult && gDp.busSequence)
        tb710fu_dp_aux_report(buf + n, unsigned(sizeof(buf) - n));
    else snprintf(buf + n, sizeof(buf) - n, "bus=untouched");
    IOLockUnlock(gDp.lock);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

static int dpEvidenceSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req) {
    char buf[1152];
    IOLockLock(gDp.lock);
    const auto &e = gDp.evidence;
    const auto &d = gDp.discovery;
    const auto *c = e.caps;
    const TrialOptions trial(gDp.trial);
    int used = snprintf(buf, sizeof(buf),
        "seq=%u cnt=%u orient=%u plan=%u done=%u stopped=%u stage=%d err=%d bus=%s held=%u "
        "hw=%x phy=%x ctrl=%x phy_irq=%x pd_cfg1_cfg2_mask=%x/%x/%x/%x "
        "caps=%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x "
        "edid=%u mode=%ux%u@%u blocks=%s/%s offset=%u rc=%d "
        "link=%ux%u bist=%u scanout=%u frames=%u events=%u dropped=%u video_fail=%s "
        "trial_api=2 policy=%u chunk=%u fixed_rate=%u fixed_lanes=%u timing=%u",
        d.sequence, d.notice, d.orientation, gDp.trial, unsigned(e.finished), unsigned(e.stopped),
        e.stage, e.error, e.busResult ? e.busResult : "untouched", unsigned(gDp.auxClaimed),
        e.hw, e.phy, e.auxCtrl, e.auxPhy, e.phyCfg[0], e.phyCfg[1], e.phyCfg[2], e.phyCfg[3],
        c[0],c[1],c[2],c[3],c[4],c[5],c[6],c[7],c[8],c[9],c[10],c[11],c[12],c[13],c[14],c[15],
        e.edid, e.width, e.height, e.hz, e.edidResult[0] ? e.edidResult[0] : "-",
        e.edidResult[1] ? e.edidResult[1] : "-", e.edidPos, e.edidRc,
        e.lanes, e.rate, e.display & 1u, e.display >> 1,
        e.frames, e.events, e.dropped, e.videoFailure ? e.videoFailure : "-",
        trial.policy, trial.chunk(), trial.rate(), trial.lanes, trial.timing);
    for (const auto &t : e.training) {
        if (!t.rate || unsigned(used) >= sizeof(buf)) continue;
        used += snprintf(buf + used, sizeof(buf) - used,
            " rate=%ux%u,cr=%u,eq=%u,st=%02x%02x%02x%02x%02x%02x,err=%d,phy_fail=%s",
            t.lanes, t.rate, t.cr, t.eq, t.status[0], t.status[1], t.status[2],
            t.status[3], t.status[4], t.status[5], t.error, t.phyFailure ? t.phyFailure : "-");
    }
    IOLockUnlock(gDp.lock);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

static int dpTraceSysctl(struct sysctl_oid *oid, void *, int page, struct sysctl_req *req) {
    // One event per AUX request, in wire order. No EDID payloads.
    char buf[1152];
    IOLockLock(gDp.lock);
    const unsigned start = unsigned(page) * kTraceRows;
    int used = snprintf(buf, sizeof(buf), "seq=%u start=%u", gDp.discovery.sequence, start);
    for (unsigned i = start; i < start + kTraceRows && i < gDp.evidence.events; ++i) {
        const auto &x = gTrace[i];
        if (unsigned(used) >= sizeof(buf)) break;
        used += snprintf(buf + used, sizeof(buf) - used, " %c%x/%u/%x",
                         "wrWR"[x.op], x.address, x.len, x.irq);
    }
    IOLockUnlock(gDp.lock);
    return sysctl_handle_string(oid, buf, sizeof(buf), req);
}

static void start() {
    IOLock *lock = routeLock();
    if (!lock) return;
    IOLockLock(lock);
    if (gDp.lock || !(gDp.lock = IOLockAlloc())) {
        IOLockUnlock(lock);
        return;
    }
    strlcpy(gDp.monitorName, "none", sizeof(gDp.monitorName));
    gDp.scanoutWanted = true;
    IOLockUnlock(lock);
    thread_t th = nullptr;
    if (kernel_thread_start(dpWorker, nullptr, &th) != KERN_SUCCESS) {
        printf("TB710FU DP: controller thread unavailable\n");
        return;
    }
    thread_deallocate(th);

    gDpStatusOid.oid_parent = &sysctl__kern_children;
    gDpStatusOid.oid_number = OID_AUTO;
    gDpStatusOid.oid_kind = int(CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpStatusOid.oid_name = "tb710fu_dp_status";
    gDpStatusOid.oid_handler = dpStatusSysctl;
    gDpStatusOid.oid_fmt = "A";
    gDpStatusOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpStatusOid);

    gDpAuxDiagOid.oid_parent = &sysctl__kern_children;
    gDpAuxDiagOid.oid_number = OID_AUTO;
    gDpAuxDiagOid.oid_kind = int(CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpAuxDiagOid.oid_name = "tb710fu_dp_aux_diag";
    gDpAuxDiagOid.oid_handler = dpAuxDiagSysctl;
    gDpAuxDiagOid.oid_fmt = "A";
    gDpAuxDiagOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpAuxDiagOid);

    gDpWcdStatusOid.oid_parent = &sysctl__kern_children;
    gDpWcdStatusOid.oid_number = OID_AUTO;
    gDpWcdStatusOid.oid_kind = int(CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpWcdStatusOid.oid_name = "tb710fu_dp_wcd_status";
    gDpWcdStatusOid.oid_handler = dpWcdStatusSysctl;
    gDpWcdStatusOid.oid_fmt = "A";
    gDpWcdStatusOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpWcdStatusOid);

    // Trial selection changes routing. Keep writes privileged, expose
    // snapshots as read-only data, and serialize all MMIO in dpWorker.
    auto publish = [](struct sysctl_oid &entry, const char *name, auto handler, int page, bool trial) {
        entry.oid_parent = &sysctl__kern_children;
        entry.oid_number = OID_AUTO;
        entry.oid_kind = int((trial ? CTLTYPE_INT | CTLFLAG_RW : CTLTYPE_STRING | CTLFLAG_RD) |
                             CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
        entry.oid_name = name;
        entry.oid_arg2 = page;
        entry.oid_handler = handler;
        entry.oid_fmt = trial ? "I" : "A";
        entry.oid_version = SYSCTL_OID_VERSION;
        sysctl_register_oid(&entry);
    };
    publish(gDpTrialOid, "tb710fu_dp_trial", dpTrialSysctl, 0, true);
    publish(gDpEvidenceOid, "tb710fu_dp_evidence", dpEvidenceSysctl, 0, false);
    publish(gDpBusOid, "tb710fu_dp_bus", dpBusSysctl, 0, false);
    static const char *const names[kTracePages] = {
        "tb710fu_dp_trace0", "tb710fu_dp_trace1", "tb710fu_dp_trace2", "tb710fu_dp_trace3",
        "tb710fu_dp_trace4", "tb710fu_dp_trace5", "tb710fu_dp_trace6", "tb710fu_dp_trace7"
    };
    for (unsigned i = 0; i < kTracePages; ++i)
        publish(gDpTraceOid[i], names[i], dpTraceSysctl, int(i), false);

    gDpBistOid.oid_parent = &sysctl__kern_children;
    gDpBistOid.oid_number = OID_AUTO;
    gDpBistOid.oid_kind = int(CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpBistOid.oid_name = "tb710fu_dp_bist";
    gDpBistOid.oid_handler = dpBistSysctl;
    gDpBistOid.oid_fmt = "I";
    gDpBistOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpBistOid);

    gDpRetrainOid.oid_parent = &sysctl__kern_children;
    gDpRetrainOid.oid_number = OID_AUTO;
    gDpRetrainOid.oid_kind = int(CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpRetrainOid.oid_name = "tb710fu_dp_retrain";
    gDpRetrainOid.oid_handler = dpRetrainSysctl;
    gDpRetrainOid.oid_fmt = "I";
    gDpRetrainOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpRetrainOid);

    gDpScanoutOid.oid_parent = &sysctl__kern_children;
    gDpScanoutOid.oid_number = OID_AUTO;
    gDpScanoutOid.oid_kind = int(CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_ANYBODY | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_OID2);
    gDpScanoutOid.oid_name = "tb710fu_dp_scanout";
    gDpScanoutOid.oid_handler = dpScanoutSysctl;
    gDpScanoutOid.oid_fmt = "I";
    gDpScanoutOid.oid_version = SYSCTL_OID_VERSION;
    sysctl_register_oid(&gDpScanoutOid);

    printf("TB710FU DP: Alt-Mode controller ready (kern.tb710fu_dp_status)\n");
}

} // namespace DpCtrl
