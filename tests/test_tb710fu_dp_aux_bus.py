"""Replay SE3 using the real GENI and switch code against synthetic MMIO."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


INPUT = Path(__file__).resolve().parents[1] / "package/Tb710fuInput"
REPLAY = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "Tb710fuInputHardware.h"
#include "Tb710fuGeni.h"
#include "GeniI2c.c"

struct Mapping { void release() {} };
struct Region { Mapping *keep; uint32_t *regs; };
static Mapping mapping;
static uint32_t wrap[1024], branch[1024], pins[2048], se[4096], votes;
static uint8_t chip[256], indexReg;
static unsigned writes, commands, delayed, faults, cancel, aborts;
static bool active = true;
static bool refuseMask, refuseUnmask, wrongOrientation;
static unsigned masks, unmasks, waitPolls;
// R20 recorded the initial handoff and page zero. The post-read state
// wasn't sampled, so inject each possible blocker independently.
struct Tail {
    uint32_t status, master, secondary, tx, rx;
};
static Tail afterRead, afterWrite;
static unsigned injectRead, readCount, tailTicks, releaseTicks, tailAcks;
static unsigned injectWrite, writeCount;
static bool replaceConfig, earlyRx, holdDone, badDone, extraWord;
static unsigned pops;
static bool lateEveryRead, requirePop, stuck, pendingRead, tailLive;
static void setTail(Tail t) {
    se[TB710FU_GENI_STATUS/4] = t.status;
    se[GENI_M_IRQ_STATUS/4] = t.master;
    se[TB710FU_GENI_S_IRQ_STATUS/4] = t.secondary;
    se[GENI_TX_FIFO_STATUS/4] = t.tx;
    se[GENI_RX_FIFO_STATUS/4] = t.rx;
    tailLive = t.master != 0;
}
static bool current() { return active; }
static void IODelay(unsigned us) {
    delayed += us;
    if (tailTicks && --tailTicks == 0) setTail({});
}
static uint32_t tb710fu_qup1_vote_update(uint32_t mask, uint32_t v) {
    assert(!mask && !v);
    return votes;
}
static bool map_region(uint64_t addr, uint64_t size, Region &r) {
    if (addr == 0x123000 && size == 4096) r = {&mapping, wrap};
    else if (addr == 0x118000 && size == 4096) r = {&mapping, branch};
    else if (addr == 0xf12c000 && size == 8192) r = {&mapping, pins};
    else if (addr == 0xa8c000 && size == 16384) r = {&mapping, se};
    else return false;
    return true;
}
static uint32_t rd32(const Region &r, uint32_t reg) {
    if (r.regs == se) {
        assert((votes & 0x23c0000) == 0x23c0000 && !(branch[0x284/4] >> 31) && !wrap[0x154/4]);
        if (reg == GENI_M_IRQ_STATUS && waitPolls) { --waitPolls; return 0; }
        if (reg == GENI_M_IRQ_STATUS && earlyRx && pendingRead) {
            // RX_LAST precedes DONE by one poll. It must remain pending
            // until the byte is consumed; do not clear it as a stray IRQ.
            earlyRx = false;
            return GENI_M_RX_LAST;
        }
        if (reg == GENI_RX_FIFO) { ++pops; se[GENI_RX_FIFO_STATUS/4] = 0; }
    }
    return r.regs[reg/4];
}
static void updateSwitch() {
    if (indexReg != 3) return;
    chip[7] = (chip[3] & 0x60) ? (chip[4] & 0x80 ? 0x84 : 0x48) : 0;
    if (chip[7] && wrongOrientation) chip[7] ^= 0xcc;
}
// A pin-level WCD peer. Decode START, repeated START, data, ACK, and STOP
// on the actual GPIO path. No direct register callbacks from the driver.
static unsigned edges, bits, octet, byteNo, starts, stops;
static bool selected, reading, peerLow, nack, stretch;
static void pinWrite(uint32_t off, uint32_t v) {
    const unsigned i = off/4;
    assert(i == 0 || i == 1 || i == 1024 || i == 1025);
    if (i & 1u) {
        assert(!(pins[i-1] & 512u));
        pins[i] = (pins[i]&1u) | (v&2u);
        return;
    }
    const bool oldClock = !(pins[1024] & 512u), oldData = !(pins[0] & 512u);
    pins[i] = v;
    const bool clock = !(pins[1024] & 512u), data = !(pins[0] & 512u);
    assert(!(v & 512u) || !(pins[i+1] & 2u));
    if (clock && oldClock && oldData != data) {
        selected = !data;
        if (selected) { ++starts; bits = octet = byteNo = 0; reading = false; }
        else ++stops;
    }
    if (!clock) peerLow = false;
    if (selected && clock && !oldClock) {
        ++edges;
        if (bits == 8) {
            if (!reading) {
                peerLow = !nack;
                if (!byteNo) {
                    assert((octet >> 1) == 0xe);
                    reading = octet & 1;
                } else if (byteNo == 1) indexReg = uint8_t(octet);
                else {
                    chip[indexReg] = uint8_t(octet);
                    updateSwitch();
                }
            } else { assert(data); reading = false; }
            ++byteNo;
            bits = octet = 0;
        } else {
            if (reading) peerLow = !(chip[indexReg] & (0x80u >> bits));
            else octet = (octet << 1) | unsigned(data);
            ++bits;
        }
    }
    pins[1] = (pins[1]&2u) | unsigned(data && !peerLow);
    pins[1025] = (pins[1025]&2u) | unsigned(clock && !stretch);
}
static void wr32(const Region &r, uint32_t reg, uint32_t value) {
    if (r.regs == pins) { pinWrite(reg, value); return; }
    assert(r.regs == se);
    ++writes;
    auto &irq = se[GENI_M_IRQ_STATUS/4];
    switch (reg) {
    case GENI_SE_IRQ_EN:
        if (value == 0xbu) {
            assert(se[reg/4] == 0xfu);
            if (refuseMask) return;
            ++masks;
        } else {
            assert(value == 0xfu && se[reg/4] == 0xbu);
            assert(!se[GENI_SCL_COUNTERS/4] && se[GENI_CLK_CFG/4] == 0x71);
            assert(se[GENI_TX_PACK0/4] == 0x987 && !se[GENI_M_IRQ_EN/4]);
            if (refuseUnmask) return;
            ++unmasks;
        }
        se[reg/4] = value;
        break;
    case GENI_M_IRQ_CLEAR:
        assert(value && (value & irq) == value && value != UINT32_MAX);
        if (requirePop && pendingRead && (value & (GENI_M_RX_WATERMARK|GENI_M_RX_LAST)))
            assert(!se[GENI_RX_FIFO_STATUS/4]);
        if (tailLive) {
            assert(!se[TB710FU_GENI_STATUS/4] && !se[TB710FU_GENI_S_IRQ_STATUS/4]);
            assert(!se[GENI_TX_FIFO_STATUS/4] && !se[GENI_RX_FIFO_STATUS/4]);
            ++tailAcks;
            if (stuck) break;
            tailLive = false;
        }
        irq &= ~value;
        if (holdDone && pendingRead && (value & GENI_M_RX_LAST))
            irq |= GENI_M_CMD_DONE | (badDone ? GENI_M_CMD_FAILURE : 0u);
        if (pendingRead && (value & GENI_M_CMD_DONE)) {
            if (requirePop) assert(!se[GENI_RX_FIFO_STATUS/4]);
            pendingRead = false;
            ++readCount;
            if (lateEveryRead || injectRead == readCount) {
                setTail(afterRead);
                tailTicks = releaseTicks;
                if (replaceConfig) se[GENI_TX_PACK0/4] = 42;
            }
        } else if ((value & GENI_M_CMD_DONE) && se[GENI_TX_LEN/4] == 2) {
            if (++writeCount == injectWrite) setTail(afterWrite);
        }
        break;
    case GENI_M_CMD0:
        assert(!(se[GENI_SE_IRQ_EN/4] & GENI_SE_M_IRQ_EN));
        if (se[GENI_SE_IRQ_EN/4] == 0xbu) assert(se[GENI_SCL_COUNTERS/4] == 0xa0301a);
        assert(((value >> 9) & 0x7f) == 0xe);
        ++commands;
        if (faults == 1) { irq = GENI_M_CMD_FAILURE; break; }
        if (faults == 2) { se[TB710FU_GENI_STATUS/4] = 1; break; }
        if ((value >> 27) == GENI_OP_READ) {
            // At 100 kHz each address/data byte including ACK takes 90 us.
            // Model wire time in 20 us poll ticks, rounded up per phase.
            if (se[GENI_SE_IRQ_EN/4] == 0xb) waitPolls = 9;
            se[GENI_RX_FIFO/4] = chip[indexReg];
            se[GENI_RX_FIFO_STATUS/4] = extraWord ? 2 : 1;
            pendingRead = true;
            irq = GENI_M_CMD_DONE | (requirePop ? GENI_M_RX_LAST | GENI_M_RX_WATERMARK : 0);
            if (holdDone) irq = GENI_M_RX_LAST;
        } else {
            assert((value >> 27) == GENI_OP_WRITE);
            irq = GENI_M_TX_WATERMARK;
        }
        break;
    case GENI_TX_FIFO:
        indexReg = uint8_t(value);
        if (se[GENI_SE_IRQ_EN/4] == 0xb) waitPolls = se[GENI_TX_LEN/4] == 2 ? 14 : 9;
        if (se[GENI_TX_LEN/4] == 2) {
            chip[indexReg] = uint8_t(value >> 8);
            updateSwitch();
        }
        // DONE may arrive before the W1C for the serviced watermark.
        irq |= GENI_M_CMD_DONE;
        break;
    case GENI_M_CMD_CTRL:
        if (value == GENI_CMD_CTRL_CANCEL) ++cancel;
        else { assert(value == GENI_CMD_CTRL_ABORT); ++aborts; }
        break;
    case GENI_TX_PACK0: case GENI_TX_PACK1: case GENI_RX_PACK0: case GENI_RX_PACK1:
    case GENI_BYTE_GRAN: case GENI_TX_WATERMARK: case GENI_TX_LEN: case GENI_RX_LEN:
    case GENI_CLK_CFG: case GENI_SCL_COUNTERS: case GENI_M_IRQ_EN:
        se[reg/4] = value; break;
    default: assert(false);
    }
}
#include "Tb710fuDpAuxBus.h"
// R19, seq 1 and 2, both cable orientations. The SE register snapshot
// comes from the device. All WCD/SBU responses below are simulated.
static void r19Bus() {
    votes = 0x473c43ff;
    pins[0] = pins[1024] = 0x2007;
    pins[1] = pins[1025] = 1;
    pins[2] = pins[1026] = 0x702;
    branch[0x284/4] = 0x4000;
    branch[0x2a4/4] = 0x21;
    branch[0x2ac/4] = 1;
    se[GENI_FW_REVISION/4] = 0x304;
    se[GENI_IF_DISABLE/4] = se[0x7c/4] = 0;
    se[GENI_CLK_CFG/4] = 0x71;
    se[GENI_SCL_COUNTERS/4] = 0;
    se[GENI_SE_IRQ_EN/4] = 0xf;
    se[GENI_DMA_MODE/4] = se[TB710FU_GENI_GSI_EVENT_EN/4] = 0;
    se[TB710FU_GENI_STATUS/4] = se[GENI_M_IRQ_STATUS/4] = se[TB710FU_GENI_S_IRQ_STATUS/4] = 0;
    se[GENI_TX_FIFO_STATUS/4] = se[GENI_RX_FIFO_STATUS/4] = 0;
}
static void reject(uint32_t &reg, uint32_t bad) {
    const auto saved = reg;
    reg = bad;
    assert(tb710fu_dp_aux_claim(0, current) == 0 && !writes);
    reg = saved;
}
int main() {
    votes = 0x23c0000;
    pins[0] = pins[1024] = 4;
    pins[1] = pins[1025] = 1;
    se[GENI_FW_REVISION/4] = 3u << 8;
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 1;
    se[GENI_TX_PACK0/4] = 0x987;
    se[GENI_TX_LEN/4] = 8;
    chip[0x3a] = 1; chip[0x3b] = 3; chip[0x13] = 1; chip[0x19] = 5;
    chip[6] = 9; chip[4] = 0x14; chip[3] = 0x98;
    assert(tb710fu_dp_aux_restore());
    assert(!tb710fu_dp_aux_claim(2, current) && !tb710fu_dp_aux_claim(0, nullptr));
    active = false;
    assert(!tb710fu_dp_aux_claim(0, current));
    active = true;
    reject(votes, UINT32_MAX); reject(votes, 0x3c0000); reject(votes, 1u << 25);
    reject(branch[0x284/4], 1u << 31); reject(wrap[0x154/4], 1u << 31);
    reject(pins[0], 8); reject(pins[1024], 0); reject(pins[1], 0); reject(pins[1025], 0);
    reject(se[GENI_FW_REVISION/4], 0); reject(se[GENI_SCL_COUNTERS/4], 0);
    reject(se[GENI_CLK_CFG/4], 0); reject(se[GENI_IF_DISABLE/4], 1);
    reject(se[GENI_DMA_MODE/4], 1); reject(se[TB710FU_GENI_GSI_EVENT_EN/4], 1);
    reject(se[GENI_SE_IRQ_EN/4], 4); reject(se[GENI_M_IRQ_STATUS/4], 1);
    reject(se[TB710FU_GENI_S_IRQ_STATUS/4], 1);
    reject(se[TB710FU_GENI_STATUS/4], 0x1000); reject(se[TB710FU_GENI_STATUS/4], 1);
    reject(se[GENI_TX_FIFO_STATUS/4], 1); reject(se[GENI_RX_FIFO_STATUS/4], 1);
    reject(pins[0], 4 | (1 << 9)); reject(pins[2], 1); reject(pins[1026], 1);
    assert(!strcmp(tb710fu_dp_aux_status(), "pins"));
    // R18: the branch is on but the inherited timing is missing. A
    // survey reports independent blockers even if timing is also bad.
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 0;
    se[GENI_SE_IRQ_EN/4] = 4;
    assert(!tb710fu_dp_aux_run(0, current, 1, false) && !writes);
    char snapshot[1024];
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot, "clk=0 scl=0 dma=0 gsi=0 irq=4"));
    se[GENI_SE_IRQ_EN/4] = 0;
    assert(!tb710fu_dp_aux_claim(0, current) && !writes);
    assert(!strcmp(tb710fu_dp_aux_status(), "clock_source"));
    branch[0x294/4] = 1;
    assert(tb710fu_dp_aux_run(0, current, 2, false) == 2);
    assert(!strcmp(tb710fu_dp_aux_status(), "identified") && !chip[0]);
    assert(!se[GENI_CLK_CFG/4] && !se[GENI_SCL_COUNTERS/4]);
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot, "configured=1 used=71/a0301a"));
    chip[0x13] = 0;
    assert(tb710fu_dp_aux_run(0, current, 2, false) == 2);
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot, "seen=3ff id=00000103 fn=0 usb=5 dpdm=9 en_sel_mg=98/14/00"));
    assert(!tb710fu_dp_aux_claim(0, current) && !chip[0] && chip[3] == 0x98);
    chip[0x13] = 1;
    chip[0x38] = 0x55;
    assert(!tb710fu_dp_aux_run(0, current, 2, false) && !chip[0]);
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot, "error=switch_id") && strstr(snapshot, "seen=f id=55000103"));
    chip[0x38] = 0;
    branch[0x2a4/4] = 3; branch[0x2b0/4] = 1;
    assert(tb710fu_dp_aux_claim(0, current) == 1);
    assert(!se[GENI_CLK_CFG/4] && !se[GENI_SCL_COUNTERS/4]);
    assert(tb710fu_dp_aux_restore() && !chip[0] && chip[3] == 0x98);
    assert(!se[GENI_CLK_CFG/4] && !se[GENI_SCL_COUNTERS/4]);
    branch[0x2a4/4] = 0;
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 1;
    commands = writes = delayed = 0;
    faults = 1;
    assert(tb710fu_dp_aux_claim(0, current) == 0 && commands == 1);
    assert(se[GENI_TX_PACK0/4] == 0x987 && se[GENI_TX_LEN/4] == 8);
    faults = 2;
    assert(tb710fu_dp_aux_claim(0, current) == -1);
    assert(cancel == 1 && aborts == 1 && delayed == 9000);
    auto before = writes;
    assert(!tb710fu_dp_aux_restore() && writes == before);
    se[TB710FU_GENI_STATUS/4] = 0;
    auto own = se[GENI_TX_PACK0/4];
    se[GENI_TX_PACK0/4] = 42;
    assert(!tb710fu_dp_aux_restore() && writes == before);
    se[GENI_TX_PACK0/4] = own;
    assert(tb710fu_dp_aux_restore() && se[GENI_TX_PACK0/4] == 0x987);
    faults = 0;
    // Values sampled on the R17 two-lane DP + USB3 adapter. These trials use GENI
    // alone. GPIO trials below additionally check pin restoration.
    pins[0] = pins[1024] = 0x2007; pins[2] = pins[1026] = 0x702;
    branch[0x284/4] = 0x4000;
    for (unsigned orientation = 0; orientation < 2; ++orientation) {
        active = true;
        assert(tb710fu_dp_aux_claim(orientation, current) == 1);
        assert(chip[0] == 0 && chip[4] == (orientation ? 0x94 : 0x54) && chip[3] == 0xf8);
        assert(!strcmp(tb710fu_dp_aux_status(), "routed"));
        assert(chip[0x25] == 8 && chip[0x29] == 8 && chip[0x80] == 0xe0 && chip[0x81] == 5);
        assert(se[GENI_TX_PACK0/4] == 0x987 && se[GENI_TX_LEN/4] == 8);
        active = false;
        votes = 0;
        before = writes;
        assert(!tb710fu_dp_aux_restore() && writes == before);
        votes = 0x23c0000;
        assert(tb710fu_dp_aux_restore() && !chip[0] && chip[4] == 0x14 && chip[3] == 0x98);
        assert(!chip[0x25] && !chip[0x29] && !chip[0x80] && !chip[0x81]);
        assert(!strcmp(tb710fu_dp_aux_status(), "restored"));
        before = writes;
        assert(tb710fu_dp_aux_restore() && writes == before);
    }
    active = true;
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 0;
    before = writes;
    se[GENI_SE_IRQ_EN/4] = 4;
    assert(!tb710fu_dp_aux_run(0, current, 3, true) && !edges);
    se[GENI_SE_IRQ_EN/4] = 0;
    se[TB710FU_GENI_STATUS/4] = 1;
    assert(!tb710fu_dp_aux_run(0, current, 3, true) && !edges);
    se[TB710FU_GENI_STATUS/4] = 0;
    nack = true;
    assert(!tb710fu_dp_aux_run(0, current, 2, true));
    assert(!strcmp(tb710fu_dp_aux_status(), "nack") && stops && !selected);
    nack = false;
    for (unsigned flip = 0; flip < 2; ++flip) {
        int result = tb710fu_dp_aux_run(flip, current, 3, true);
        if (result != 1) {
            tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
            fprintf(stderr, "%s %s (edges %u, starts %u, stops %u)\n", tb710fu_dp_aux_status(), snapshot, edges, starts, stops);
        }
        assert(result == 1);
        assert(chip[3] == 0xf8 && chip[4] == (flip ? 0x94 : 0x54));
        assert(pins[0] == 0x2007 && pins[1024] == 0x2007);
        assert(tb710fu_dp_aux_restore() && !chip[0] && chip[4] == 0x14 && chip[3] == 0x98);
        assert(starts > stops && !selected && pins[0] == 0x2007 && pins[1024] == 0x2007);
    }
    assert(writes == before); // GPIO trials never write GENI registers.

    r19Bus();
    writes = commands = 0;
    const unsigned originalEdges = edges;
    assert(tb710fu_dp_aux_run(0, current, 1, false) == 2 && !writes);
    reject(se[GENI_SE_IRQ_EN/4], 0xb);
    reject(se[GENI_SE_IRQ_EN/4], 0x1f);
    reject(se[GENI_DMA_MODE/4], 1);
    reject(se[TB710FU_GENI_GSI_EVENT_EN/4], 1);
    reject(se[TB710FU_GENI_STATUS/4], 1);
    reject(se[TB710FU_GENI_STATUS/4], 0x1000);
    reject(se[GENI_M_IRQ_STATUS/4], 1);
    reject(se[TB710FU_GENI_S_IRQ_STATUS/4], 1);
    reject(se[GENI_TX_FIFO_STATUS/4], 1);
    reject(se[GENI_RX_FIFO_STATUS/4], 1);
    reject(branch[0x2ac/4], 0x101);
    assert(!commands && originalEdges == edges);
    refuseMask = true;
    assert(!tb710fu_dp_aux_claim(0, current) && !commands && !masks);
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot,"error=irq_readback") && strstr(snapshot,"mismatch=e1c/b/f"));
    assert(se[GENI_SE_IRQ_EN/4] == 15 && !se[GENI_SCL_COUNTERS/4]);
    refuseMask = false;
    for (unsigned flip = 0; flip < 2; ++flip) {
        for (unsigned gpio = 0; gpio < 2; ++gpio) {
            const unsigned prior = writes;
            assert(tb710fu_dp_aux_run(flip, current, 2, gpio) == 2);
            const unsigned began = delayed;
            assert(tb710fu_dp_aux_run(flip, current, 3, gpio) == 1);
            if (!gpio) assert(delayed - began > 20000 && delayed - began < 48000);
            assert(chip[7] == (flip ? 0x84 : 0x48) && se[GENI_SE_IRQ_EN/4] == 15);
            assert(!se[GENI_SCL_COUNTERS/4] && se[GENI_CLK_CFG/4] == 0x71);
            assert(tb710fu_dp_aux_restore() && chip[3] == 0x98 && chip[4] == 0x14);
            assert(se[GENI_SE_IRQ_EN/4] == 15 && masks == unmasks);
            assert(gpio ? writes == prior : writes > prior);
        }
    }
    assert(masks == 6);
    wrongOrientation = true;
    const unsigned failedBegin = delayed;
    const int rejected = tb710fu_dp_aux_claim(0, current);
    if (rejected) {
        tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
        fprintf(stderr, "Failed undo: rc=%d after %u us, %s\n", rejected, delayed-failedBegin, snapshot);
    }
    assert(!rejected && delayed - failedBegin > 48000 && delayed - failedBegin < 96000);
    assert(!chip[0] && !chip[0x25] && !chip[0x29] && !chip[0x81] && !chip[0x80]);
    assert(se[GENI_SE_IRQ_EN/4] == 15 && !se[GENI_SCL_COUNTERS/4] && masks == unmasks);
    assert(chip[3] == 0x98 && chip[4] == 0x14 && chip[7] == 0);
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot,"en_sel_mg=98/14/00->f8/54/84") && strstr(snapshot,"pending=0"));
    wrongOrientation = false;
    chip[0x19] = 0x1d;
    assert(!tb710fu_dp_aux_claim(0, current));
    tb710fu_dp_aux_report(snapshot, sizeof(snapshot));
    assert(strstr(snapshot,"last_read=419/1d") && chip[3] == 0x98);
    chip[0x19] = 5;
    refuseUnmask = true;
    assert(tb710fu_dp_aux_run(0, current, 2, false) == -1);
    assert(se[GENI_SE_IRQ_EN/4] == 11 && Tb710fuDpAuxBus::config.pending);
    refuseUnmask = false;
    se[GENI_SE_IRQ_EN/4] = 4; // Replaced by a different owner.
    before = writes;
    assert(!tb710fu_dp_aux_restore() && writes == before);
    se[GENI_SE_IRQ_EN/4] = 11;
    assert(tb710fu_dp_aux_restore() && masks == unmasks && se[GENI_SE_IRQ_EN/4] == 15);
    faults = 1;
    assert(!tb710fu_dp_aux_claim(1, current) && masks == unmasks);
    assert(se[GENI_SE_IRQ_EN/4] == 15 && !se[GENI_SCL_COUNTERS/4]);
    faults = 2;
    assert(tb710fu_dp_aux_claim(1, current) == -1);
    assert(se[GENI_SE_IRQ_EN/4] == 11 && !tb710fu_dp_aux_restore());
    se[TB710FU_GENI_STATUS/4] = 0;
    assert(tb710fu_dp_aux_restore() && masks == unmasks && se[GENI_SE_IRQ_EN/4] == 15);
    return 0;
}
"""


# Actual masked R20 report at seq=1: transfers=3 error=busy at=0 write=1
# fault=0 seen=0 page=0 released=0 restored=0 pending=1 poll_irq=b.
# Counts include the failed page select and rollback check. There was no
# second GENI transfer. No WCD ID, pad or switch value was measured.
R20 = r"""
static void handoff(Tail tail) {
    r19Bus();
    votes = 0x573c43ff;
    se[GENI_TX_PACK0/4] = 0x987;
    chip[0] = 0;
    chip[0x3a] = 1; chip[0x3b] = 3; chip[0x13] = 1; chip[0x19] = 5;
    chip[6] = 9; chip[4] = 0x14; chip[3] = 0x98;
    injectRead = 1;
    injectWrite = writeCount = 0;
    commands = readCount = tailAcks = 0;
    afterRead = tail;
    requirePop = true;
}
static void restored() {
    assert(!chip[0] && chip[3] == 0x98 && chip[4] == 0x14 && chip[7] == 0);
    assert(!chip[0x25] && !chip[0x29] && !chip[0x81] && !chip[0x80]);
    assert(se[GENI_CLK_CFG/4] == 0x71 && !se[GENI_SCL_COUNTERS/4]);
    assert(se[GENI_SE_IRQ_EN/4] == 15 && masks == unmasks);
    assert(!Tb710fuDpAuxBus::config.pending && !Tb710fuDpAuxBus::switchPending);
}
static void replay(Tail tail, bool canFinish) {
    handoff(tail);
    const int result = tb710fu_dp_aux_claim(0,current);
    char report[1536], fields[120];
    tb710fu_dp_aux_report(report,sizeof(report));
    assert(strstr(report,"votes=573c43ff branch=4000 dfs=21 src=1 gpio=2007/2007 io=1/1 pinirq=702/702"));
    assert(strstr(report,"fw=304 if=0 sel=0 clk=71 scl=0 dma=0 gsi=0 irq=f status=0 mi=0 si=0 fifo=0/0"));
    assert(strstr(report,"configured=1 used=71/a0301a") && strstr(report,"poll_irq=b mismatch=0/0/0"));
    snprintf(fields,sizeof(fields),"%x/%x/%x/%x/%x",tail.status,tail.master,tail.secondary,tail.tx,tail.rx);
    auto check = [&](const char *key) {
        const char *at = strstr(report,key);
        assert(at && !strncmp(at+strlen(key),fields,strlen(fields)));
    };
    check("read_at=1 post_read=");
    check("busy_at=2/next first_busy=");
    if (canFinish) {
        assert(result == 1 && tailAcks == 1 && chip[7] == 0x48);
        // The switch route is held until detach, but SE3 has already been returned.
        assert(strstr(report,"seen=3ff") && strstr(report,"released=1 restored=0 pending=1"));
        assert(strstr(report,"fail_at=-") && !Tb710fuDpAuxBus::config.pending);
        assert(Tb710fuDpAuxBus::diag.cleared == tail.master);
    } else {
        assert(result == -1 && !tailAcks && commands == 2 && !chip[0]);
        assert(!strcmp(tb710fu_dp_aux_status(),"restore_pending"));
        assert(strstr(report,"transfers=3 error=busy at=0 write=1 fault=0 seen=0"));
        assert(strstr(report,"page=0 released=0 restored=0 pending=1"));
        assert(strstr(report,"issued=1 commands=2 completed=1"));
        check("fail_at=next fail_state=");
        check("recovery=busy recovery_state=");
        const unsigned prior = writes;
        assert(!tb710fu_dp_aux_restore() && writes == prior);
        // Even a later eligible-looking bit belongs to no completed
        // transfer in this new Session. Never adopt it on detach.
        setTail({0,GENI_M_RX_LAST,0,0,0});
        assert(!tb710fu_dp_aux_restore() && writes == prior);
        tb710fu_dp_aux_report(report,sizeof(report));
        check("fail_at=next fail_state=");
        assert(strstr(report,"recovery_state=0/8000000/0/0/0"));
        setTail({});
    }
    assert(tb710fu_dp_aux_restore());
    restored();
}
int main() {
    replay({0,GENI_M_RX_LAST,0,0,0},true);
    replay({0,GENI_M_RX_WATERMARK,0,0,0},true);
    replay({1,0,0,0,0},false);
    replay({0x1000,0,0,0,0},false);
    replay({0,0,1,0,0},false);
    replay({0,0,0,1,0},false);
    replay({0,0,0,0,1},false);
    replay({0,GENI_M_CMD_DONE,0,0,0},true);
    replay({0,GENI_M_RX_LAST|GENI_M_CMD_DONE|GENI_M_RX_WATERMARK,0,0,0},true);
    replay({0,GENI_M_RX_LAST|GENI_M_CMD_FAILURE,0,0,0},false);
    replay({1,GENI_M_CMD_DONE,0,0,0},false);
    replay({0,GENI_M_RX_LAST,0,0,1},false);
    replay({0,GENI_M_RX_LAST,1,0,0},false);
    handoff({1,0,0,0,0});
    // An active command that actually winds down must not wedge the link.
    // Start the countdown at the completion of the first page read.
    releaseTicks=3;
    assert(tb710fu_dp_aux_claim(0,current) == 1 && !tailAcks);
    assert(Tb710fuDpAuxBus::diag.waits==3);
    releaseTicks=0;
    assert(tb710fu_dp_aux_restore());
    restored();
    handoff({1,0,0,0,0});
    releaseTicks=2;
    auto unplugged = []() -> bool { return !readCount || tailTicks; };
    assert(!tb710fu_dp_aux_claim(0,unplugged));
    assert(!strcmp(tb710fu_dp_aux_status(),"route_changed") && !writeCount);
    releaseTicks=0;
    restored();
    handoff({0,GENI_M_RX_LAST,0,0,0});
    stuck=true;
    assert(tb710fu_dp_aux_claim(0,current)==-1 && commands==2);
    assert(tailAcks==1 && Tb710fuDpAuxBus::diag.waits<=10);
    stuck=false;setTail({});
    assert(tb710fu_dp_aux_restore());
    restored();
    handoff({});
    earlyRx=true;
    assert(tb710fu_dp_aux_claim(0,current)==1 && !earlyRx && !tailAcks);
    assert(tb710fu_dp_aux_restore());
    restored();
    // Trials can widen the settle window or consume the single RX
    // word before DONE without losing it or popping twice. Undo must
    // retain the same policy for the lifetime of the lease.
    handoff({1,0,0,0,0});
    releaseTicks=25;
    assert(tb710fu_dp_aux_run_policy(0,current,3,false,1)==1);
    assert(Tb710fuDpAuxBus::diag.waits==25);
    releaseTicks=0;
    assert(tb710fu_dp_aux_restore());
    restored();
    for (unsigned policy=2;policy<=3;++policy) {
        handoff({});
        holdDone=true;pops=0;
        assert(tb710fu_dp_aux_run_policy(1,current,3,false,policy)==1);
        assert(chip[7]==0x84 && pops==readCount && pops>40);
        const auto first=pops;
        assert(tb710fu_dp_aux_restore() && pops>first && pops==readCount);
        assert(Tb710fuDpAuxBus::diag.earlyReads==pops);
        assert((Tb710fuDpAuxBus::diag.gaps>0)==(policy==3));
        holdDone=false;
        restored();
    }
    handoff({});
    // An early byte is provisional. A later error must still fail the
    // transaction, and two FIFO words must not be drained as one byte.
    holdDone=badDone=true;pops=0;
    assert(!tb710fu_dp_aux_run_policy(0,current,2,false,2));
    assert(pops==1 && commands==2 && !writeCount);
    assert(Tb710fuDpAuxBus::diag.completed==0 && (Tb710fuDpAuxBus::diag.fault & GENI_M_CMD_FAILURE));
    badDone=false;
    restored();
    handoff({});
    extraWord=true;pops=0;
    assert(tb710fu_dp_aux_run_policy(0,current,2,false,2)==-1);
    assert(!pops && commands==2 && !writeCount && !Tb710fuDpAuxBus::diag.earlyReads);
    assert(se[GENI_RX_FIFO_STATUS/4]==2 && se[GENI_M_IRQ_STATUS/4]==GENI_M_RX_LAST);
    holdDone=extraWord=pendingRead=false;
    setTail({});
    assert(tb710fu_dp_aux_restore());
    restored();
    handoff({});
    assert(!tb710fu_dp_aux_run_policy(1,current,3,true,2) && !commands);
    assert(!tb710fu_dp_aux_run_policy(0,current,3,false,4) && !commands);
    restored();
    handoff({});
    faults=1;
    assert(!tb710fu_dp_aux_claim(0,current) && commands==1);
    assert(Tb710fuDpAuxBus::diag.fault==GENI_M_CMD_FAILURE);
    assert(Tb710fuDpAuxBus::diag.failed.mi==GENI_M_CMD_FAILURE);
    assert(!strcmp(Tb710fuDpAuxBus::diag.failureWhere,"tx_irq"));
    faults=0;
    restored();
    // Stop after each individual read, including the final verification
    // of the programmed route and every step of detach. Keep the original
    // page and partial pad changes until the bus really becomes idle.
    handoff({});
    assert(tb710fu_dp_aux_claim(0,current)==1);
    const unsigned claimReads=readCount, claimWrites=writeCount;
    assert(tb710fu_dp_aux_restore());
    const unsigned allReads=readCount, allWrites=writeCount;
    assert(allReads>claimReads && claimReads>40);
    for (unsigned n=1; n<=allReads; ++n) {
        handoff({0,0,1,0,0});
        injectRead=n;
        const int rc=tb710fu_dp_aux_claim(0,current);
        if (n<=claimReads) assert(rc==-1);
        else assert(rc==1 && !tb710fu_dp_aux_restore());
        const unsigned prior=writes;
        assert(readCount==n && !tb710fu_dp_aux_restore() && writes==prior);
        setTail({});
        if (!tb710fu_dp_aux_restore()) {
            char report[1536];
            tb710fu_dp_aux_report(report,sizeof(report));
            fprintf(stderr,"failed restore at read %u/%u: %s\n",n,allReads,report);
            assert(false);
        }
        restored();
    }
    // Repeat the interruption sweep immediately after a completed write.
    // A page, pad or route register can already have changed at this point.
    assert(allWrites > claimWrites && claimWrites > 5);
    for (unsigned n=1; n<=allWrites; ++n) {
        handoff({});
        injectWrite=n;
        afterWrite={0,GENI_M_RX_LAST,0,0,0}; // never owned by a write
        const int rc=tb710fu_dp_aux_claim(1,current);
        if (n<=claimWrites) assert(rc==-1);
        else assert(rc==1 && !tb710fu_dp_aux_restore());
        const unsigned prior=writes;
        assert(!tailAcks && writeCount==n && !tb710fu_dp_aux_restore() && writes==prior);
        setTail({});
        assert(tb710fu_dp_aux_restore());
        restored();
    }
    handoff({});
    injectWrite=1; afterWrite={0,GENI_M_CMD_DONE,0,0,0};
    assert(tb710fu_dp_aux_claim(0,current)==1 && tailAcks==1);
    assert(tb710fu_dp_aux_restore());
    restored();
    handoff({0,GENI_M_RX_LAST,0,0,0});
    replaceConfig=true;
    assert(tb710fu_dp_aux_claim(1,current)==-1 && !tailAcks && commands==2);
    assert(Tb710fuDpAuxBus::diag.mismatch==GENI_TX_PACK0);
    assert(Tb710fuDpAuxBus::diag.failed.mi==GENI_M_RX_LAST);
    assert(!strcmp(Tb710fuDpAuxBus::diag.failure,"config_changed"));
    const unsigned prior=writes;
    assert(!tb710fu_dp_aux_restore() && writes==prior);
    replaceConfig=false;
    se[GENI_TX_PACK0/4]=0x7f8fe;
    setTail({});
    assert(tb710fu_dp_aux_restore());
    restored();
    return 0;
}
"""


class DpAuxBusTest(unittest.TestCase):
    def test_r20_se3_completion_and_busy(self):
        self.run_replay(REPLAY.split("static void reject(", 1)[0] + R20)

    def test_borrow_se3(self):
        self.run_replay(REPLAY)

    def run_replay(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bus.cpp"
            exe = Path(tmp) / ("bus.exe" if os.name == "nt" else "bus")
            src.write_text(code, encoding="utf-8")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-fno-exceptions", "-Wall", "-Wextra", "-Werror",
                            "-I", str(INPUT), str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
