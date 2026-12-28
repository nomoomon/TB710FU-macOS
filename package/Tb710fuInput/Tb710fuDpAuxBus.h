// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "GeniI2c.h"
#include "Tb710fuDpAuxSwitch.h"

// InputProbe supplies the board MMIO and shared vote reader. Only the DP
// worker enters, serialized by its hardware lock. Never change GCC votes,
// reset a serial engine, touch an active bus or change the USB data path.
namespace Tb710fuDpAuxBus {
constexpr uint32_t kVotes = TB710FU_GCC_WRAP1_COMMON | (1u << 25);
constexpr uint32_t kClkSel = 0x7cu;
constexpr uint32_t kConfig[] = {
    GENI_TX_PACK0, GENI_TX_PACK1, GENI_RX_PACK0, GENI_RX_PACK1,
    GENI_BYTE_GRAN, GENI_TX_WATERMARK, GENI_TX_LEN, GENI_RX_LEN, GENI_M_IRQ_EN,
    GENI_CLK_CFG, GENI_SCL_COUNTERS, kClkSel, GENI_SE_IRQ_EN
};
constexpr unsigned kCount = sizeof(kConfig) / sizeof(kConfig[0]);
// The IRQ gate is always restored last, after the polled engine is idle.
constexpr unsigned kClk = kCount - 4, kSclTiming = kCount - 3, kSel = kCount - 2, kIrq = kCount - 1;
constexpr uint32_t kFifoIrqs = 0x0fu;
static Tb710fuDpAux::State state;
static bool switchPending, switchGpio;
// 0 automatic timing, 1 longer settle, 2 also consume early RX, 3 also
// space out transfers. Restore the switch with the same transport policy.
static unsigned switchPolicy;
static const char *reason;
static bool blocked(const char *why) {
    if (!reason) reason = why;
    return false;
}
static struct {
    bool pending;
    uint32_t before[kCount], expected[kCount];
} config;

// Keep a copy across teardown. Do not sample an RX FIFO, acknowledge an
// interrupt or perform any hardware accesses from a diagnostic sysctl.
struct Engine {
    uint32_t fw, iface, sel, clk, scl, dma, gsi, irq, status, mi, si, tx, rx;
};
// Raw status words only. In particular, never pop an RX word for diagnostics.
struct Snapshot {
    uint32_t status, mi, si, tx, rx;
    static Snapshot from(const Engine &e) { return {e.status, e.mi, e.si, e.tx, e.rx}; }
};
constexpr uint8_t switchRegs[] = {0x38,0x39,0x3a,0x3b,0x13,0x19,0x06,0x03,0x04,0x07};
static struct {
    Engine before;
    uint32_t votes, branch, dfs, src, pins[2], io[2], irq[2], timing, activeClk, activeScl;
    uint32_t count, fault, failedReg, failedDir, page, seen, first[10], last[10];
    uint32_t mismatch, expected, observed, pollIrq, lastRead, lastValue;
    Snapshot firstRead, firstBusy, failed, recovery;
    uint32_t issued, commands, completed, readAt, busyAt, clears, cleared, waits;
    unsigned policy, earlyReads, gaps;
    const char *busyWhere, *failureWhere, *recoveryWhy;
    const char *failure;
    bool sampled, gpio, released, restored;
} diag;
static struct {
    unsigned mask;
    uint32_t cfg[2], io[2], input[2], irq[2];
} lease;

struct Session {
    Region wrap, branch, pins, se;
    GeniI2c geni;
    unsigned delays;
    unsigned policy;
    uint32_t savedRxStatus, savedRxWord;
    uint32_t inheritedIrq;
    uint32_t tailMask; // valid only between this session's successful command and the next start
    bool (*routeCurrent)();
    bool gpio, cleanup, lost, undoing;

    bool open() {
        if (!map_region(TB710FU_GCC_WRAP1_CBCR_BASE, 0x1000u, wrap) ||
            !map_region(TB710FU_GCC_SE_CBCR_BASE, 0x1000u, branch) ||
            !map_region(TB710FU_TLMM_BASE + 44u * TB710FU_TLMM_GPIO_STRIDE,
                        2u * TB710FU_TLMM_GPIO_STRIDE, pins)) return blocked("map");
        if (!cleanup) {
            diag.votes = tb710fu_qup1_vote_update(0, 0);
            diag.branch = rd32(branch, 0x284u);
            for (unsigned i = 0; i < 2; ++i) {
                diag.pins[i] = pin(i, 0);
                diag.io[i] = pin(i, 1);
                diag.irq[i] = pin(i, 2);
            }
        }
        if (!clocks()) return false;
        if (!map_region(0xa8c000u, TB710FU_I2C_SE_BYTES, se)) return blocked("map_se3");
        if (!cleanup) {
            diag.src = source(diag.dfs);
            diag.before = sample();
            diag.sampled = true;
            inheritedIrq = diag.before.irq;
        } else {
            inheritedIrq = config.pending ? config.before[kIrq] : rd32(se, GENI_SE_IRQ_EN);
        }
        return true;
    }
    ~Session() {
        if (se.keep) se.keep->release();
        if (pins.keep) pins.keep->release();
        if (branch.keep) branch.keep->release();
        if (wrap.keep) wrap.keep->release();
    }
    bool clocks() const {
        const uint32_t votes = tb710fu_qup1_vote_update(0, 0);
        if (votes == UINT32_MAX || (votes & kVotes) != kVotes ||
            (rd32(branch, 0x284u) & TB710FU_GCC_BRANCH_OFF)) return blocked("se3_clock");
        constexpr uint32_t offsets[] = {0x154u, 0x144u, 0x13cu, 0x140u};
        for (auto offset : offsets)
            if (rd32(wrap, offset) & TB710FU_GCC_BRANCH_OFF) return blocked("wrap_clock");
        return true;
    }
    uint32_t pin(unsigned line, unsigned word) const {
        return rd32(pins, line * TB710FU_TLMM_GPIO_STRIDE + word * 4u);
    }
    void pinPut(unsigned line, unsigned word, uint32_t v) {
        wr32(pins, line * TB710FU_TLMM_GPIO_STRIDE + word * 4u, v);
    }
    // SM8650 GCC WRAP1_S3 CMD_RCGR 0x18290. A DFS engine uses the
    // selected performance level, not the legacy CFG register.
    uint32_t source(uint32_t &dfs) const {
        dfs = rd32(branch, 0x2a4u);
        const uint32_t level = (dfs >> 1) & 15u;
        if (dfs == UINT32_MAX || (rd32(branch, 0x290u) & 1u)) return UINT32_MAX;
        if (!(dfs & 1u)) return rd32(branch, 0x294u);
        return level < 8 ? rd32(branch, 0x2acu + level * 4u) : UINT32_MAX;
    }
    Engine sample() const {
        Engine e{};
        e.fw = rd32(se, GENI_FW_REVISION);
        e.iface = rd32(se, GENI_IF_DISABLE);
        e.sel = rd32(se, kClkSel);
        e.clk = rd32(se, GENI_CLK_CFG);
        e.scl = rd32(se, GENI_SCL_COUNTERS);
        e.dma = rd32(se, GENI_DMA_MODE);
        e.gsi = rd32(se, TB710FU_GENI_GSI_EVENT_EN);
        e.irq = rd32(se, GENI_SE_IRQ_EN);
        e.status = rd32(se, TB710FU_GENI_STATUS);
        e.mi = rd32(se, GENI_M_IRQ_STATUS);
        e.si = rd32(se, TB710FU_GENI_S_IRQ_STATUS);
        if (((e.fw >> 8) & 0xffu) == GENI_PROTO_I2C && !(e.iface & 1u) && !e.dma && !e.gsi) {
            e.tx = rd32(se, GENI_TX_FIFO_STATUS);
            e.rx = rd32(se, GENI_RX_FIFO_STATUS);
        }
        return e;
    }
    bool valid(const Engine &e, bool needTiming) const {
        if (((e.fw >> 8) & 0xffu) != GENI_PROTO_I2C || (e.iface & 1u)) return blocked("not_fifo_i2c");
        // Linux geni_se_init() enables all four outputs even for FIFO
        // mode. This is a gate, not pending status. Only accept the two
        // known idle handoffs. Never take a partially configured IRQ path.
        if (e.dma || e.gsi || (inheritedIrq && inheritedIrq != kFifoIrqs))
            return blocked("dma_or_irq");
        const uint32_t gate = config.pending ? config.expected[kIrq] : inheritedIrq;
        if (e.irq != gate) return mismatch(kIrq, gate, e.irq, "irq_changed");
        if (e.clk == UINT32_MAX || e.scl == UINT32_MAX || e.sel == UINT32_MAX)
            return blocked("unreadable");
        if (needTiming && (!(e.clk & 1u) || !e.scl)) return blocked("timing");
        return true;
    }
    static bool occupied(const Engine &e) {
        return (e.status & 0x1001u) || e.si || GENI_TX_FIFO_WORDS(e.tx) || GENI_RX_FIFO_WORDS(e.rx);
    }
    void noteBusy(const Engine &e, const char *where) const {
        if (diag.busyWhere) return;
        diag.busyWhere = where;
        diag.busyAt = diag.count;
        diag.firstBusy = Snapshot::from(e);
    }
    bool fail(const Engine &e, const char *where, const char *why, bool releasing = false) const {
        if (!diag.failureWhere) {
            diag.failureWhere = where;
            diag.failed = Snapshot::from(e);
        }
        if (cleanup || undoing || releasing) {
            diag.recoveryWhy = why;
            diag.recovery = Snapshot::from(e);
        }
        return blocked(why);
    }
    bool idle(bool needTiming) const {
        if (!clocks()) return false;
        const Engine e = sample();
        if (!valid(e, needTiming)) return false;
        if (!occupied(e) && !e.mi) return true;
        noteBusy(e, "entry");
        return fail(e, "entry", "busy");
    }
    bool pinsReady() const {
        for (unsigned i = 0; i < 2; ++i) {
            const uint32_t cfg = pin(i, 0), io = pin(i, 1);
            if (((cfg >> TB710FU_TLMM_MUX_SHIFT) & TB710FU_TLMM_MUX_MASK) != 1u ||
                (cfg & (1u << 9)) || (pin(i, 2) & 1u) ||
                io == UINT32_MAX || !(io & 1u)) return blocked("pins");
        }
        return true;
    }
    bool ready(bool needTiming = true) const {
        return idle(needTiming) && pinsReady();
    }
    bool takePins(bool (*current)()) {
        if (!ready(false)) return false;
        for (unsigned i = 0; i < 2; ++i) {
            lease.cfg[i] = pin(i, 0);
            lease.io[i] = pin(i, 1);
            lease.irq[i] = pin(i, 2);
            if ((lease.cfg[i] & (3u << 11)) == (1u << 11)) return blocked("egpio");
            lease.input[i] = (lease.cfg[i] & ~0x3cu) | 3u;
        }
        // No automatic GPIO takeover. Only a requested trial can borrow
        // the two lines after verifying an idle, polled I2C controller.
        for (unsigned n = 0; n < 40; ++n) {
            IODelay(5);
            if (!ready(false)) return false;
            for (unsigned i = 0; i < 2; ++i)
                if (pin(i, 0) != lease.cfg[i] || pin(i, 1) != lease.io[i] ||
                    pin(i, 2) != lease.irq[i]) return blocked("pin_changed");
        }
        for (unsigned i = 0; i < 2; ++i) {
            if ((current && !current()) || !idle(false) || pin(i, 0) != lease.cfg[i] ||
                pin(i, 1) != lease.io[i] || pin(i, 2) != lease.irq[i]) return blocked("bus_changed");
            lease.mask |= 1u << i;
            pinPut(i, 0, lease.input[i]);
            if (pin(i, 0) != lease.input[i]) return blocked("mux");
            pinPut(i, 1, 0); // preload low with output disabled
            if (!owned(i)) return blocked("latch");
        }
        IODelay(5);
        return (high(0) && high(1)) || blocked("line_low");
    }
    bool releasePins() {
        for (int i = 1; i >= 0; --i) {
            if (!(lease.mask & (1u << i))) continue;
            if ((pin(i, 0) & ~kOutput) == lease.input[i]) {
                pinPut(i, 0, lease.input[i]);
                if (pin(i, 0) != lease.input[i]) continue;
                pinPut(i, 1, lease.io[i] & 2u);
                pinPut(i, 0, lease.cfg[i]);
            }
            if (pin(i, 0) == lease.cfg[i] && !((pin(i, 1) ^ lease.io[i]) & 2u))
                lease.mask &= ~(1u << i);
        }
        return !lease.mask || blocked("pin_restore");
    }
    static constexpr unsigned kSda = 0, kScl = 1, kAddr = 0x0e, kOutput = 1u << 9;
    bool high(unsigned line) const { return pin(line, 1) & 1u; }
    bool owned(unsigned line) const {
        return (pin(line, 0) & ~kOutput) == lease.input[line] &&
               !(pin(line, 1) & 2u) && pin(line, 2) == lease.irq[line];
    }
    // Open drain: never drive a high level. No bus clear or forced STOP
    // after arbitration loss. A NACK on our own transaction still gets STOP.
    bool drive(unsigned line, bool releaseLine) {
        if (!owned(line)) { lost = true; return blocked("pin_changed"); }
        const uint32_t cfg = lease.input[line] | (releaseLine ? 0u : kOutput);
        pinPut(line, 0, cfg);
        if (pin(line, 0) != cfg) { lost = true; return blocked("gpio"); }
        return true;
    }
    bool clockHigh() {
        if (!drive(kScl, true)) return false;
        for (unsigned n = 0; n < 100; ++n) {
            if (high(kScl)) { IODelay(5); return true; }
            IODelay(1);
        }
        lost = true;
        return blocked("stretch");
    }
    bool arbitrate() {
        if (high(kSda)) return true;
        lost = true;
        return blocked("arbitration");
    }
    bool startBit() {
        if (!drive(kSda, true)) return false;
        IODelay(5);
        if (!clockHigh() || !arbitrate() || !drive(kSda, false)) return false;
        IODelay(5);
        return drive(kScl, false);
    }
    bool bit(bool releaseData, uint8_t *rx = nullptr) {
        if (!drive(kSda, releaseData)) return false;
        IODelay(5);
        if (!clockHigh()) return false;
        if (rx) *rx = uint8_t((*rx << 1) | high(kSda));
        else if (releaseData && !arbitrate()) return false;
        return drive(kScl, false);
    }
    bool send(uint8_t data) {
        for (unsigned mask = 0x80; mask; mask >>= 1)
            if (!bit(data & mask)) return false;
        uint8_t nack = 0;
        return bit(true, &nack) && (!nack || blocked("nack"));
    }
    bool softTransfer(uint8_t reg, uint8_t &value, bool read) {
        if (lost) return false;
        if (!high(kSda) || !high(kScl)) return blocked("line_low");
        if (!idle(false)) { lost = true; return false; }
        bool ok = startBit() && send(kAddr << 1) && send(reg);
        if (read) {
            value = 0;
            ok = ok && startBit() && send((kAddr << 1) | 1u);
            for (unsigned n = 0; ok && n < 8; ++n) ok = bit(true, &value);
            ok = ok && bit(true); // Master NACK terminates a single-byte read.
        } else ok = ok && send(value);
        if (lost || !drive(kSda, false)) return false;
        IODelay(5);
        if (!clockHigh() || !drive(kSda, true)) return false;
        IODelay(5);
        if (!high(kSda) || !high(kScl)) return blocked("stop");
        return ok;
    }
    bool mismatch(unsigned i, uint32_t wanted, uint32_t got, const char *why) const {
        if (!diag.mismatch) {
            diag.mismatch = kConfig[i];
            diag.expected = wanted;
            diag.observed = got;
        }
        return blocked(why);
    }
    bool unchanged() const {
        for (unsigned i = 0; i < kCount; ++i) {
            const uint32_t actual = rd32(se, kConfig[i]);
            if (actual != config.expected[i])
                return mismatch(i, config.expected[i], actual, "config_changed");
        }
        return true;
    }
    // A level interrupt can latch again while the final byte is being popped.
    // Only the immediately preceding successful FIFO operation owns this tail.
    // A new Session (including a later detach) never inherits that permission.
    bool settle(bool releasing) {
        const char *where = releasing ? "release" : cleanup ? "restore" : undoing ? "undo" : "next";
        const uint32_t eligible = tailMask;
        tailMask = 0; // A failed ownership check also ends this permission.
        uint32_t acknowledged = 0;
        for (unsigned pass = 0; ; ++pass) {
            if (!clocks()) return false;
            const Engine e = sample();
            if (!valid(e, !releasing)) return fail(e, where, "engine", releasing);
            if (!occupied(e) && !e.mi) {
                if (!pinsReady()) return fail(e, where, "pins", releasing);
                if (!unchanged()) return fail(e, where, "config_changed", releasing);
                return true;
            }
            noteBusy(e, where);
            if (!eligible || !config.pending || (e.irq & GENI_SE_M_IRQ_EN) || (e.mi & ~eligible) ||
                pass >= (policy ? 100u : 10u) || delays >= 2400u)
                return fail(e, where, "busy", releasing);
            if (!occupied(e) && !(e.mi & acknowledged)) {
                // Recheck ownership and the entire status after the config
                // reads. Never clear a combined error or another user's IRQ.
                if (!pinsReady()) return fail(e, where, "pins", releasing);
                if (!unchanged()) return fail(e, where, "config_changed", releasing);
                if (!clocks()) return fail(e, where, "clock", releasing);
                const Engine now = sample();
                if (!valid(now, !releasing)) return fail(now, where, "engine", releasing);
                if (!occupied(now) && now.mi == e.mi) {
                    wr32(se, GENI_M_IRQ_CLEAR, now.mi);
                    acknowledged |= now.mi;
                    diag.cleared |= now.mi;
                    ++diag.clears;
                    continue; // read back, including reasserted/uncleared bits
                }
            }
            IODelay(20);
            ++delays;
            ++diag.waits;
        }
    }
    bool release() {
        if (lease.mask && !releasePins()) return false;
        if (!config.pending) return true;
        // A timed-out command can outlive the software state machine. Never
        // overwrite a busy engine or another owner's replacement config.
        if (!settle(true)) return false;
        for (unsigned i = 0; i < kCount; ++i) {
            if (config.expected[i] == config.before[i]) continue;
            // Do not re-enable the master interrupt until every saved
            // word has read back and no command or interrupt is pending.
            if (i == kIrq && (!ready(false) || !unchanged())) return false;
            wr32(se, kConfig[i], config.before[i]);
            const uint32_t actual = rd32(se, kConfig[i]);
            if (actual != config.before[i])
                return mismatch(i, config.before[i], actual, "restore_readback");
            config.expected[i] = config.before[i];
        }
        config.pending = !unchanged();
        return !config.pending;
    }
    static uint32_t get(void *ctx, uint32_t reg) {
        auto &s = *static_cast<Session *>(ctx);
        // Feed the one captured FIFO word to the normal completion handler
        // exactly once. Engine ownership checks always use live MMIO.
        if (s.savedRxStatus) {
            if (reg == GENI_RX_FIFO_STATUS) return s.savedRxStatus;
            if (reg == GENI_RX_FIFO) {
                s.savedRxStatus = 0;
                return s.savedRxWord;
            }
        }
        return rd32(s.se, reg);
    }
    static void put(void *ctx, uint32_t reg, uint32_t value) {
        // Poll only. Do not enable the SE interrupt, reconfigure DMA or
        // clear arbitrary pending events during geni_i2c_prepare().
        if (reg == GENI_SE_IRQ_EN || reg == GENI_DMA_MODE ||
            (reg == GENI_M_IRQ_CLEAR && value == UINT32_MAX)) return;
        if (reg == GENI_M_CMD0 && !static_cast<Session *>(ctx)->cleanup) ++diag.commands;
        for (unsigned i = 0; i < kCount; ++i)
            if (reg == kConfig[i]) config.expected[i] = value;
        wr32(static_cast<Session *>(ctx)->se, reg, value);
    }
    bool clockWord(unsigned index, uint32_t target) {
        if (!unchanged() || !ready(false)) return false;
        if (config.before[index] == target) return true;
        put(this, kConfig[index], target);
        const uint32_t now = rd32(se, kConfig[index]);
        if (now == config.before[index]) config.expected[index] = now;
        return now == target || mismatch(index, target, now, "clock_readback");
    }
    bool prepare(bool (*current)() = nullptr) {
        if (gpio) return takePins(current);
        if (!ready(false)) return false;
        for (unsigned i = 0; i < kCount; ++i) {
            const uint32_t value = rd32(se, kConfig[i]);
            if (value == UINT32_MAX) return mismatch(i, 0, value, "config_unreadable");
            config.before[i] = config.expected[i] = value;
        }
        if (!ready(false) || !unchanged() || (current && !current())) return false;
        const uint32_t clk = config.before[kClk], scl = config.before[kSclTiming];
        const bool needTiming = !(clk & 1u) || !scl;
        if (needTiming) {
            // Linux i2c-qcom-geni: standard mode on the 19.2 MHz XO.
            // Never change a parent, a DFS table, or an active serial clock.
            uint32_t dfs, confirm;
            const uint32_t cfg = source(dfs);
            if ((cfg & 0x3f1fu) != 1u || (config.before[kSel] & 7u) ||
                source(confirm) != cfg || dfs != confirm) return blocked("clock_source");
        }
        if (!unchanged() || !ready(false) || (current && !current())) return false;
        config.pending = true;
        // Same polling model as BacklightPm. Mask only the command source
        // that we poll. Leave the slave and DMA gates exactly as found.
        const uint32_t poll = inheritedIrq & ~GENI_SE_M_IRQ_EN;
        if (poll != inheritedIrq) {
            wr32(se, GENI_SE_IRQ_EN, poll);
            const uint32_t actual = rd32(se, GENI_SE_IRQ_EN);
            if (actual != poll) return mismatch(kIrq, poll, actual, "irq_readback");
            config.expected[kIrq] = poll;
        }
        if (!cleanup) diag.pollIrq = poll;
        if (needTiming) {
            if (!clockWord(kSclTiming, (scl & 0xc0000000u) | (10u << 20) | (12u << 10) | 26u) ||
                !clockWord(kClk, (clk & ~0xfff1u) | 0x71u)) return false;
            if (!cleanup) diag.timing = 1;
        }
        if (!ready() || !unchanged() || (current && !current())) return false;
        if (!cleanup) {
            diag.activeClk = rd32(se, GENI_CLK_CFG);
            diag.activeScl = rd32(se, GENI_SCL_COUNTERS);
        }
        const GeniIo io{get, put, this};
        return geni_i2c_prepare(&geni, &io, 0x0e, nullptr) == 0 || blocked("geni_prepare");
    }
    int pollNative() {
        // The shared GENI poller acknowledges before servicing the FIFO.
        // For a single-byte SE3 read, service it first and then W1C the
        // observed completion bits. Write DONE must still be acknowledged
        // before geni_i2c_event issues a repeated START.
        const uint32_t status = get(this, GENI_M_IRQ_STATUS);
        if (!status) return GeniPending;
        const uint32_t rx = GENI_M_RX_LAST | GENI_M_RX_WATERMARK;
        const bool reading = geni.phase == GeniReadDone;
        uint32_t mask = GENI_M_ERRORS | GENI_M_CMD_DONE;
        if (reading) mask |= rx;
        if (geni.phase == GeniTxWait || geni.phase == GeniWriteDone) mask |= GENI_M_TX_WATERMARK;
        if (geni.phase == GeniCancelling) mask |= GENI_M_CMD_CANCEL;
        if (geni.phase == GeniAborting) mask |= GENI_M_CMD_ABORT;
        const uint32_t owned = status & mask;
        if (!owned) return GeniPending;
        if (reading && !(owned & (GENI_M_ERRORS | GENI_M_CMD_DONE))) {
            // Some engines assert RX_LAST before DONE. An explicit trial
            // may take our one byte now, but still requires DONE and checks
            // errors before returning it to the caller. Never drain extras.
            if (policy >= 2 && !savedRxStatus && !(status & ~rx) && clocks()) {
                const Engine e = sample();
                if (valid(e, true) && config.pending && !(e.irq & GENI_SE_M_IRQ_EN) &&
                    !(e.status & 0x1000u) && !e.si && !GENI_TX_FIFO_WORDS(e.tx) &&
                    e.mi == status && GENI_RX_FIFO_WORDS(e.rx) == 1 && unchanged()) {
                    savedRxStatus = e.rx;
                    savedRxWord = rd32(se, GENI_RX_FIFO);
                    put(this, GENI_M_IRQ_CLEAR, owned);
                    ++diag.earlyReads;
                }
            }
            return GeniPending;
        }
        if ((reading && !(owned & GENI_M_ERRORS)) || owned == GENI_M_TX_WATERMARK) {
            const int result = geni_i2c_event(&geni, owned);
            put(this, GENI_M_IRQ_CLEAR, owned);
            return result;
        }
        if ((owned & GENI_M_ERRORS) && !diag.failureWhere) {
            diag.failureWhere = reading ? "rx_irq" : "tx_irq";
            diag.failed = Snapshot::from(sample());
            diag.failed.mi = status;
        }
        put(this, GENI_M_IRQ_CLEAR, owned);
        return geni_i2c_event(&geni, owned);
    }
    bool nativeTransfer(uint8_t reg, uint8_t &value, bool write) {
        if (delays >= 2400u) return blocked("budget");
        const unsigned before = delays;
        if (policy == 3 && tailMask) {
            if (delays + 5 >= 2400u) return blocked("budget");
            IODelay(100);
            delays += 5;
            ++diag.gaps;
        }
        if (!settle(false)) return false;
        if (delays >= 2400u) return blocked("budget");
        // An unplug during the bounded wait invalidates a switch request.
        // Undo still has to reach the page and pads we already changed.
        if (delays != before && !undoing && routeCurrent && !routeCurrent())
            return blocked("route_changed");
        savedRxStatus = 0;
        if (write ? geni_i2c_start_write(&geni, reg, value)
                  : geni_i2c_start_read(&geni, reg)) return false;
        if (!cleanup) ++diag.issued;
        // At most 3 ms per command phase including repeated start, then
        // bounded cancel and abort. No bus clear, GPIO fallback or retry.
        int result = GeniPending;
        for (unsigned phase = 0; phase < 3 && result == GeniPending; ++phase) {
            for (unsigned i = 0; i < 150 && result == GeniPending; ++i) {
                result = pollNative();
                if (result == GeniPending) { IODelay(20); ++delays; }
            }
            if (result == GeniPending) result = geni_i2c_timeout(&geni);
        }
        if (result != GeniDone) {
            const char *why = geni.error == GeniErrTimeout ? "i2c_timeout" : "i2c_error";
            if (!clocks()) return false;
            return fail(sample(), write ? "write" : "read", why);
        }
        tailMask = GENI_M_CMD_DONE | (write ? 0u : GENI_M_RX_LAST | GENI_M_RX_WATERMARK);
        if (!cleanup) {
            ++diag.completed;
            if (!write && !diag.readAt && clocks()) {
                diag.readAt = diag.count;
                diag.firstRead = Snapshot::from(sample());
            }
        }
        if (!write) value = geni.data;
        return true;
    }
    bool transfer(uint8_t reg, uint8_t &value, bool write) {
        if (!cleanup) ++diag.count;
        const bool ok = gpio ? softTransfer(reg, value, !write) : nativeTransfer(reg, value, write);
        if (cleanup) return ok;
        if (!ok) {
            if (!diag.failure) {
                diag.failure = reason ? reason : "transfer";
                diag.failedReg = (diag.page << 8) | reg;
                diag.failedDir = write;
                diag.fault = geni.error_status;
            }
            return false;
        }
        if (!reg) diag.page = value;
        if (undoing || write || !reg) return true;
        diag.lastRead = (diag.page << 8) | reg;
        diag.lastValue = value;
        if (diag.page == 4) {
            for (unsigned i = 0; i < sizeof(switchRegs); ++i) {
                if (switchRegs[i] != reg) continue;
                if (!(diag.seen & (1u << i))) diag.first[i] = value;
                diag.seen |= 1u << i;
                diag.last[i] = value;
            }
        }
        return true;
    }
    // An identification trial does not request a route. Capture the
    // complete ID, then all six switch fields for a known device, even
    // when a field would prevent claim(). Never touch an unknown family.
    bool identify(bool (*current)()) {
        uint8_t value = 0;
        if (!current() || !transfer(0, value, false) || value != 4) return false;
        for (unsigned i = 0; i < sizeof(switchRegs); ++i) {
            if (!current() || !transfer(switchRegs[i], value, false)) return false;
            if (i == 3 && (diag.first[0] || diag.first[1] > 1 ||
                           diag.first[2] != 1 || diag.first[3] != 3))
                return blocked("switch_id");
        }
        return true;
    }
    Tb710fuDpAux::Bus bus() {
        return {this,
            [](void *ctx, uint8_t reg, uint8_t *v) {
                return static_cast<Session *>(ctx)->transfer(reg, *v, false);
            },
            [](void *ctx, uint8_t reg, uint8_t v) {
                return static_cast<Session *>(ctx)->transfer(reg, v, true);
            },
            [](unsigned us) { IODelay(us); },
            [](void *ctx) {
                auto &s = *static_cast<Session *>(ctx);
                s.undoing = true;
                // A late switch rejection still needs a full, bounded
                // restore, just like a normal detach. Keep the per-command
                // deadline and ownership checks in force throughout.
                s.delays = 0;
            }};
    }
};
} // namespace Tb710fuDpAuxBus

extern "C" const char *tb710fu_dp_aux_status(void)
{
    return Tb710fuDpAuxBus::reason ? Tb710fuDpAuxBus::reason : "none";
}

// level 1 surveys the engine, 2 checks the switch identity and restores
// its page, 3 acquires the route. Only a live, serialized DP worker calls.
extern "C" int tb710fu_dp_aux_run_policy(uint32_t reverse, bool (*current)(), unsigned level,
                                         bool gpio, unsigned policy)
{
    using namespace Tb710fuDpAuxBus;
    if (switchPending || config.pending || lease.mask) return -1;
    reason = nullptr;
    diag = {};
    diag.gpio = gpio;
    if (policy > 3 || (policy && (gpio || level < 2))) { reason = "policy"; return 0; }
    diag.policy = policy;
    if (reverse > 1 || !current || !current()) { reason = "route_changed"; return 0; }
    Session s{};
    s.gpio = gpio;
    s.policy = policy;
    if (!s.open() || !current()) {
        if (!reason) reason = "route_changed";
        return 0;
    }
    if (level == 1) {
        if (!s.ready(false)) return 0;
        reason = "survey";
        return 2;
    }
    int rc = 0;
    bool identified = false;
    if (s.prepare(current) && current()) {
        if (level == 2) {
            const auto b = s.bus();
            const bool found = Tb710fuDpAux::enter(state, b) && s.identify(current);
            if (!Tb710fuDpAux::leave(state, b, true)) rc = -1;
            else if (found) { reason = "identified"; identified = true; }
        } else {
            s.routeCurrent = current;
            rc = Tb710fuDpAux::claim(state, s.bus(), reverse != 0, current);
        }
    }
    switchPending = rc != 0;
    switchGpio = gpio;
    switchPolicy = policy;
    if (!reason) reason = rc == 1 ? "routed" : (current() ? "switch_declined" : "route_changed");
    if (rc != 1 && !identified && !diag.failure) diag.failure = reason;
    diag.released = s.release();
    if (!diag.released || rc < 0) {
        if (!diag.failure) diag.failure = diag.recoveryWhy ? diag.recoveryWhy : "release";
        reason = "restore_pending";
        return -1;
    }
    return identified ? 2 : rc;
}

extern "C" int tb710fu_dp_aux_run(uint32_t reverse, bool (*current)(), unsigned level, bool gpio)
{
    return tb710fu_dp_aux_run_policy(reverse, current, level, gpio, 0);
}

extern "C" int tb710fu_dp_aux_claim(uint32_t reverse, bool (*current)())
{
    return tb710fu_dp_aux_run(reverse, current, 3, false);
}

extern "C" bool tb710fu_dp_aux_restore(void)
{
    using namespace Tb710fuDpAuxBus;
    if (!switchPending && !config.pending && !lease.mask) return true;
    Session s{};
    s.cleanup = true;
    s.gpio = switchGpio;
    s.policy = switchPolicy;
    reason = nullptr;
    if (!s.open() || !s.release()) { reason = "restore_pending"; return false; }
    if (switchPending && s.prepare()) switchPending = !Tb710fuDpAux::restore(state, s.bus());
    const bool done = s.release() && !switchPending;
    diag.restored = done;
    reason = done ? "restored" : "restore_pending";
    return done;
}

extern "C" void tb710fu_dp_aux_report(char *buf, unsigned size)
{
    using namespace Tb710fuDpAuxBus;
    const auto &d = diag;
    const auto &e = d.before;
    snprintf(buf, size,
             "bus=%s sampled=%u votes=%x branch=%x dfs=%x src=%x gpio=%x/%x io=%x/%x pinirq=%x/%x "
             "fw=%x if=%x sel=%x clk=%x scl=%x dma=%x gsi=%x irq=%x status=%x mi=%x si=%x fifo=%x/%x "
             "configured=%u used=%x/%x transfers=%u error=%s at=%x write=%u fault=%x "
             "seen=%x id=%02x%02x%02x%02x fn=%x usb=%x dpdm=%x en_sel_mg=%02x/%02x/%02x->%02x/%02x/%02x "
             "page=%x released=%u restored=%u pending=%u poll_irq=%x mismatch=%x/%x/%x last_read=%x/%x "
             "issued=%u commands=%u completed=%u tail_clear=%x/%u waits=%u "
             "read_at=%u post_read=%x/%x/%x/%x/%x busy_at=%u/%s first_busy=%x/%x/%x/%x/%x "
             "fail_at=%s fail_state=%x/%x/%x/%x/%x recovery=%s recovery_state=%x/%x/%x/%x/%x "
             "policy=%u early_rx=%u gaps=%u",
             d.gpio ? "gpio" : "geni", unsigned(d.sampled), d.votes, d.branch, d.dfs, d.src,
             d.pins[0], d.pins[1], d.io[0], d.io[1], d.irq[0], d.irq[1],
             e.fw, e.iface, e.sel, e.clk, e.scl, e.dma, e.gsi, e.irq, e.status, e.mi, e.si, e.tx, e.rx,
             d.timing, d.activeClk, d.activeScl, d.count, d.failure ? d.failure : "none",
             d.failedReg, d.failedDir, d.fault, d.seen, d.first[0], d.first[1], d.first[2], d.first[3],
             d.first[4], d.first[5], d.first[6], d.first[7], d.first[8], d.first[9],
             d.last[7], d.last[8], d.last[9], d.page, unsigned(d.released), unsigned(d.restored),
             unsigned(switchPending || config.pending || lease.mask), d.pollIrq,
             d.mismatch, d.expected, d.observed, d.lastRead, d.lastValue,
             d.issued, d.commands, d.completed, d.cleared, d.clears, d.waits, d.readAt,
             d.firstRead.status, d.firstRead.mi, d.firstRead.si, d.firstRead.tx, d.firstRead.rx,
             d.busyAt, d.busyWhere ? d.busyWhere : "-",
             d.firstBusy.status, d.firstBusy.mi, d.firstBusy.si, d.firstBusy.tx, d.firstBusy.rx,
             d.failureWhere ? d.failureWhere : "-",
             d.failed.status, d.failed.mi, d.failed.si, d.failed.tx, d.failed.rx,
             d.recoveryWhy ? d.recoveryWhy : "-",
             d.recovery.status, d.recovery.mi, d.recovery.si, d.recovery.tx, d.recovery.rx,
             d.policy, d.earlyReads, d.gaps);
}
