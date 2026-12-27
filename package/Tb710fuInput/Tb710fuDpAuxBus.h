// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include "GeniI2c.h"
#include "Tb710fuDpAuxSwitch.h"

// InputProbe supplies the board MMIO and the shared clock-vote reader.
// No pin takeover or clock vote. Only the DP worker calls us, under its
// hardware lock. Idle clocks alone are not evidence of an idle engine.
namespace Tb710fuDpAuxBus {
constexpr uint32_t kVotes = TB710FU_GCC_WRAP1_COMMON | (1u << 25);
constexpr uint32_t kConfig[] = {
    GENI_TX_PACK0, GENI_TX_PACK1, GENI_RX_PACK0, GENI_RX_PACK1,
    GENI_BYTE_GRAN, GENI_TX_WATERMARK, GENI_TX_LEN, GENI_RX_LEN, GENI_M_IRQ_EN
};
constexpr unsigned kCount = sizeof(kConfig) / sizeof(kConfig[0]);
static Tb710fuDpAux::State state;
static bool switchPending;
static const char *reason;
static bool blocked(const char *why) {
    if (!reason) reason = why;
    return false;
}
static struct {
    bool pending;
    uint32_t before[kCount], expected[kCount];
} config;

struct Session {
    Region wrap, branch, pins, se;
    GeniI2c geni;
    unsigned delays;

    bool open() {
        if (!map_region(TB710FU_GCC_WRAP1_CBCR_BASE, 0x1000u, wrap) ||
            !map_region(TB710FU_GCC_SE_CBCR_BASE, 0x1000u, branch) ||
            !map_region(TB710FU_TLMM_BASE + 44u * TB710FU_TLMM_GPIO_STRIDE,
                        2u * TB710FU_TLMM_GPIO_STRIDE, pins)) return blocked("map");
        if (!pathReady()) return false;
        return map_region(0xa8c000u, TB710FU_I2C_SE_BYTES, se) || blocked("map_se3");
    }
    ~Session() {
        if (se.keep) se.keep->release();
        if (pins.keep) pins.keep->release();
        if (branch.keep) branch.keep->release();
        if (wrap.keep) wrap.keep->release();
    }
    bool pathReady() const {
        // gcc-sm8650.c gcc_qupv3_wrap1_s3_clk, plus the four WRAP1 branches.
        const uint32_t votes = tb710fu_qup1_vote_update(0, 0);
        if (votes == UINT32_MAX || (votes & kVotes) != kVotes ||
            (rd32(branch, 0x284u) & TB710FU_GCC_BRANCH_OFF)) return blocked("se3_clock");
        constexpr uint32_t offsets[] = {0x154u, 0x144u, 0x13cu, 0x140u};
        for (auto offset : offsets)
            if (rd32(wrap, offset) & TB710FU_GCC_BRANCH_OFF) return blocked("wrap_clock");
        for (unsigned i = 0; i < 2; ++i) {
            const unsigned off = i * TB710FU_TLMM_GPIO_STRIDE;
            const uint32_t cfg = rd32(pins, off), io = rd32(pins, off + 4u);
            if (((cfg >> TB710FU_TLMM_MUX_SHIFT) & TB710FU_TLMM_MUX_MASK) != 1u ||
                (cfg & (1u << 9)) || (rd32(pins, off + 8u) & 1u) ||
                io == UINT32_MAX || !(io & 1u)) return blocked("pins");
        }
        return true;
    }
    bool ready() const {
        if (!pathReady()) return false;
        // SE3 must already have I2C firmware, working timings and FIFO mode.
        // Never repurpose an SPI, DMA, interrupt-driven or active engine.
        if (((rd32(se, GENI_FW_REVISION) >> 8) & 0xffu) != GENI_PROTO_I2C ||
            (rd32(se, GENI_IF_DISABLE) & 1u)) return blocked("not_fifo_i2c");
        const uint32_t clk = rd32(se, GENI_CLK_CFG), scl = rd32(se, GENI_SCL_COUNTERS);
        if (clk == UINT32_MAX || !(clk & 1u) || !scl || scl == UINT32_MAX)
            return blocked("timing");
        if (rd32(se, GENI_DMA_MODE) || rd32(se, TB710FU_GENI_GSI_EVENT_EN) ||
            rd32(se, GENI_SE_IRQ_EN)) return blocked("dma_or_irq");
        if ((rd32(se, TB710FU_GENI_STATUS) & 0x1001u) ||
            rd32(se, TB710FU_GENI_S_IRQ_STATUS) || rd32(se, GENI_M_IRQ_STATUS) ||
            GENI_TX_FIFO_WORDS(rd32(se, GENI_TX_FIFO_STATUS)) ||
            GENI_RX_FIFO_WORDS(rd32(se, GENI_RX_FIFO_STATUS))) return blocked("busy");
        return true;
    }
    bool unchanged() const {
        for (unsigned i = 0; i < kCount; ++i)
            if (rd32(se, kConfig[i]) != config.expected[i]) return blocked("config_changed");
        return true;
    }
    bool release() {
        if (!config.pending) return true;
        // A timed-out command can outlive the software state machine. Never
        // overwrite a busy engine or another owner's replacement config.
        if (!ready() || !unchanged()) return false;
        for (unsigned i = 0; i < kCount; ++i) {
            if (config.expected[i] == config.before[i]) continue;
            wr32(se, kConfig[i], config.before[i]);
            config.expected[i] = config.before[i];
        }
        config.pending = !unchanged();
        return !config.pending;
    }
    static uint32_t get(void *ctx, uint32_t reg) {
        return rd32(static_cast<Session *>(ctx)->se, reg);
    }
    static void put(void *ctx, uint32_t reg, uint32_t value) {
        // Poll only. Do not enable the SE interrupt, reconfigure DMA or
        // clear arbitrary pending events during geni_i2c_prepare().
        if (reg == GENI_SE_IRQ_EN || reg == GENI_DMA_MODE ||
            (reg == GENI_M_IRQ_CLEAR && value == UINT32_MAX)) return;
        for (unsigned i = 0; i < kCount; ++i)
            if (reg == kConfig[i]) config.expected[i] = value;
        wr32(static_cast<Session *>(ctx)->se, reg, value);
    }
    bool prepare() {
        if (!ready()) return false;
        for (unsigned i = 0; i < kCount; ++i) {
            const uint32_t value = rd32(se, kConfig[i]);
            if (value == UINT32_MAX) return blocked("config_unreadable");
            config.before[i] = config.expected[i] = value;
        }
        if (!ready() || !unchanged()) return false;
        config.pending = true;
        const GeniIo io{get, put, this};
        return geni_i2c_prepare(&geni, &io, 0x0e, nullptr) == 0;
    }
    bool transfer(uint8_t reg, uint8_t &value, bool write) {
        if (delays >= 2400u) return blocked("budget");
        if (!ready() || !unchanged()) return false;
        if (write ? geni_i2c_start_write(&geni, reg, value)
                  : geni_i2c_start_read(&geni, reg)) return false;
        // At most 3 ms per command phase including repeated start, then
        // bounded cancel and abort. No bus clear, GPIO fallback or retry.
        int result = GeniPending;
        for (unsigned phase = 0; phase < 3 && result == GeniPending; ++phase) {
            for (unsigned i = 0; i < 150 && result == GeniPending; ++i) {
                result = geni_i2c_poll(&geni);
                if (result == GeniPending) { IODelay(20); ++delays; }
            }
            if (result == GeniPending) result = geni_i2c_timeout(&geni);
        }
        if (result != GeniDone) return blocked(geni.error == GeniErrTimeout ? "i2c_timeout" : "i2c_error");
        if (!write) value = geni.data;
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
            [](unsigned us) { IODelay(us); }};
    }
};
} // namespace Tb710fuDpAuxBus

extern "C" const char *tb710fu_dp_aux_status(void)
{
    return Tb710fuDpAuxBus::reason ? Tb710fuDpAuxBus::reason : "none";
}

extern "C" int tb710fu_dp_aux_claim(uint32_t reverse, bool (*current)())
{
    using namespace Tb710fuDpAuxBus;
    if (switchPending || config.pending) return -1;
    reason = nullptr;
    if (reverse > 1 || !current || !current()) { reason = "route_changed"; return 0; }
    Session s{};
    if (!s.open() || !current()) {
        if (!reason) reason = "route_changed";
        return 0;
    }
    int rc = 0;
    if (s.prepare()) rc = Tb710fuDpAux::claim(state, s.bus(), reverse != 0, current);
    switchPending = rc != 0;
    if (!s.release() || rc < 0) { reason = "restore_pending"; return -1; }
    if (!reason) reason = rc == 1 ? "routed" : (current() ? "switch_declined" : "route_changed");
    return rc;
}

extern "C" bool tb710fu_dp_aux_restore(void)
{
    using namespace Tb710fuDpAuxBus;
    if (!switchPending && !config.pending) return true;
    Session s{};
    if (!s.open() || !s.release()) { reason = "restore_pending"; return false; }
    if (switchPending && s.prepare()) switchPending = !Tb710fuDpAux::restore(state, s.bus());
    const bool done = s.release() && !switchPending;
    reason = done ? "restored" : "restore_pending";
    return done;
}
