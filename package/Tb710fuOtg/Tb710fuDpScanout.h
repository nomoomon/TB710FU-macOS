/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * SM8650 DPU 10.0. Offsets from MDP (MDSS + 0x1000), as in this board's
 * GopDisplay and Linux dpu_10_0_sm8650.h / dpu_hw_{ctl,intf,sspp,lm}.c.
 * The four internal VIGs, their mixers, DSI timing and clocks stay untouched.
 */
#pragma once

extern "C" uint32_t tb710fu_gop_mirror_prepare(uint32_t, uint32_t) __attribute__((weak_import));
extern "C" void tb710fu_gop_mirror_sink(bool (*)(uint32_t)) __attribute__((weak_import));

namespace DpScanout {
constexpr uint64_t kDpuBase = 0x0ae01000ull;
constexpr uint32_t kDpuBytes = 0x8f000u;
constexpr uint32_t kDma2 = 0x28000u, kCtl2 = 0x17000u, kLm2 = 0x46000u, kIntf0 = 0x34000u;
constexpr uint32_t kDmaFlush = 1u << 24;
constexpr uint32_t kPathFlush = kDmaFlush | (1u << 8) | (1u << 17) | (1u << 31);
constexpr uint32_t kCtlFlush = 0x018u, kFetch = 0x0fcu, kActive = 0x0f4u;
constexpr uint32_t kMux = 0x25cu, kFrame = 0x0acu;
constexpr uint32_t kDmaAddress = 0x014u;

struct State {
    MmioRegion dpu;
    bool active;
    uint32_t fbW, fbH, submittedAt;
    const char *failure;
};
static State gScanout = {};

static inline uint32_t rd(uint32_t off) { return gScanout.dpu.va[off / 4u]; }
static inline void wr(uint32_t off, uint32_t v) { gScanout.dpu.va[off / 4u] = v; barrier(); }
static uint32_t frameCount() {
    return gScanout.active ? rd(kIntf0 + kFrame) : 0u;
}

// Sole writer of the back-buffer address. Disconnect drains the GOP worker
// before stopping the timing engine. Never recycle an unconfirmed front buffer.
static bool present(uint32_t iova) {
    if (!gScanout.active || (rd(kCtl2 + kCtlFlush) & kDmaFlush) ||
        frameCount() == gScanout.submittedAt) return false;
    if (!iova) return true;
    wr(kDma2 + kDmaAddress, iova);
    wr(kCtl2 + kCtlFlush, kDmaFlush);
    gScanout.submittedAt = frameCount();
    return true;
}

static void stop() {
    if (!gScanout.active) return;
    tb710fu_gop_mirror_sink(nullptr);
    wr(kIntf0, 0u);
    wr(kIntf0 + kMux, (rd(kIntf0 + kMux) & ~0xfu) | 0xfu);
    wr(kCtl2 + 0x008u, 0u);
    wr(kCtl2 + 0x078u, 0u);
    wr(kCtl2 + kFetch, 0u);
    wr(kCtl2 + kActive, 0u);
    wr(kCtl2 + 0x134u, 0u);
    wr(kCtl2 + 0x110u, 1u);
    wr(kCtl2 + kCtlFlush, kPathFlush);
    gScanout.active = false;
    gScanout.fbW = gScanout.fbH = 0u;
}

static bool unavailable(const char *reason) {
    gScanout.failure = reason;
    return false;
}

static bool available() {
    // Refuse a busy CTL, another owner of DMA2/LM2/PP2, or an existing DP
    // route. Inspect ownership before any write, including TIMING_ENGINE_EN.
    if (rd(kIntf0) & 1u) return unavailable("intf0");
    for (uint32_t c = 0; c < 6u; ++c) {
        const uint32_t base = 0x15000u + c * 0x1000u;
        const uint32_t intf = rd(base + kActive);
        if (intf & 1u) return unavailable("dp_route");
        if (rd(base + kFetch) & (1u << 2)) return unavailable("dma2");
        if (base == kCtl2 && (intf || rd(base + kFetch) || rd(base + 0x0e4u) ||
            rd(base + 0x0e8u) || rd(base + 0x0ecu) || rd(base + 0x0f0u))) return unavailable("ctl2");
        if (intf && (rd(base + 0x008u) || rd(base + 0x048u) || rd(base + 0x078u) ||
                      rd(base + 0x0a8u) || rd(base + 0x0c0u))) return unavailable("lm2");
    }
    for (uint32_t i = 1; i < 4u; ++i) {
        const uint32_t base = kIntf0 + i * 0x1000u;
        if ((rd(base) & 1u) && (rd(base + kMux) & 0xfu) == 2u) return unavailable("pp2");
    }
    return true;
}

static bool start(uint32_t hActive, uint32_t hBlank, uint32_t hFront, uint32_t hSync,
                  uint32_t vActive, uint32_t vBlank, uint32_t vFront, uint32_t vSync,
                  bool hSyncNeg, bool vSyncNeg) {
    gScanout.failure = nullptr;
    if (!tb710fu_gop_mirror_prepare || !tb710fu_gop_mirror_sink) return unavailable("gop");
    if (hActive < 640u || hActive > 1920u || vActive < 480u || vActive > 1080u ||
        hBlank > 65535u - hActive || vBlank > 65535u - vActive ||
        !hSync || !vSync || hFront >= hBlank || vFront >= vBlank ||
        hSync > hBlank - hFront || vSync > vBlank - vFront) return unavailable("timing");
    stop();
    if (!gScanout.dpu.va && !mapMmio(gScanout.dpu, kDpuBase, kDpuBytes)) return unavailable("dpu_map");
    if (!available()) return false;
    const uint32_t iova = tb710fu_gop_mirror_prepare(hActive, vActive);
    if (!iova) return unavailable("buffer");

    // DMA2 has no QSEED. GOP produces a complete linear BGRA frame with
    // black margins in the reserved display domain, never an IOSurface PA.
    const uint32_t size = (vActive << 16) | hActive;
    wr(kDma2 + 0x170u, 0u); // single rectangle
    wr(kDma2 + 0x000u, size);
    wr(kDma2 + 0x004u, size);
    wr(kDma2 + 0x008u, 0u);
    wr(kDma2 + 0x00cu, size);
    wr(kDma2 + 0x010u, 0u);
    wr(kDma2 + kDmaAddress, iova);
    wr(kDma2 + 0x024u, hActive * 4u);
    wr(kDma2 + 0x030u, 0x000237ffu);
    wr(kDma2 + 0x034u, 0x03020001u);
    wr(kDma2 + 0x038u, 0u);
    wr(kDma2 + 0x048u, 0x87u); // linear fetch

    wr(kLm2, 0u);
    wr(kLm2 + 0x004u, size);
    wr(kLm2 + 0x008u, 0u);
    wr(kLm2 + 0x010u, 0u);
    wr(kLm2 + 0x020u, 0x400u);
    wr(kLm2 + 0x024u, 0x00ff0000u); // stage 0, opaque foreground

    // Single-pixel RGB888. DP display starts at the first active sample
    // and stops before the front porch, unlike the DSI line-based window.
    const uint32_t ht = hActive + hBlank, vt = vActive + vBlank;
    const uint32_t x = hBlank - hFront, y = vBlank - vFront;
    const uint32_t horizontal = ((x + hActive - 1u) << 16) | x;
    const uint32_t first = y * ht + x;
    wr(kIntf0 + kMux, (rd(kIntf0 + kMux) & ~0xfu) | 2u);
    wr(kIntf0 + 0x008u, (ht << 16) | hSync);
    wr(kIntf0 + 0x00cu, vt * ht);
    wr(kIntf0 + 0x014u, vSync * ht);
    wr(kIntf0 + 0x01cu, first);
    wr(kIntf0 + 0x024u, (y + vActive) * ht - hFront - 1u);
    wr(kIntf0 + 0x02cu, first);
    wr(kIntf0 + 0x034u, first + vActive * ht - 1u);
    wr(kIntf0 + 0x03cu, horizontal);
    wr(kIntf0 + 0x040u, horizontal);
    wr(kIntf0 + 0x044u, 0u);
    wr(kIntf0 + 0x048u, 0u);
    wr(kIntf0 + 0x04cu, 0u);
    wr(kIntf0 + 0x050u, (hSyncNeg ? 1u : 0u) | (vSyncNeg ? 2u : 0u));
    wr(kIntf0 + 0x0a8u, 3u);
    wr(kIntf0 + 0x004u, (1u << 29) | (1u << 30));
    wr(kIntf0 + 0x090u, 0x213fu);
    wr(kIntf0 + 0x060u, 1u << 4);
    wr(kIntf0 + 0x064u, horizontal);
    wr(kIntf0 + 0x068u, 0u);

    wr(kCtl2 + 0x014u, 0xf0000000u); // no VM grouping, video mode
    wr(kCtl2 + 0x008u, 1u << 24); // LM2 border
    wr(kCtl2 + 0x048u, 0u);
    wr(kCtl2 + 0x078u, 2u); // EXT2[3:0] = DMA2, stage 0
    wr(kCtl2 + 0x0a8u, 0u);
    wr(kCtl2 + 0x0c0u, 0u);
    wr(kCtl2 + kFetch, 1u << 2);
    wr(kCtl2 + kActive, 1u);
    wr(kCtl2 + 0x134u, 1u);
    wr(kCtl2 + 0x110u, 1u);
    wr(kCtl2 + kCtlFlush, kPathFlush);
    wr(kCtl2 + 0x01cu, 1u);
    gScanout.submittedAt = rd(kIntf0 + kFrame);
    wr(kIntf0, 1u);
    gScanout.active = true;
    for (unsigned n = 0; n < 80u; ++n) {
        if (present(0)) {
            gScanout.fbW = 3200u;
            gScanout.fbH = 2000u;
            tb710fu_gop_mirror_sink(present);
            return true;
        }
        IOSleep(1);
    }
    stop();
    return unavailable("first_frame");
}
} // namespace DpScanout
