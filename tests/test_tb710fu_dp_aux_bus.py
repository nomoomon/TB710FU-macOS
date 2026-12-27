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
static bool current() { return active; }
static void IODelay(unsigned us) { delayed += us; }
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
        if (reg == GENI_RX_FIFO) se[GENI_RX_FIFO_STATUS/4] = 0;
    }
    return r.regs[reg/4];
}
static void wr32(const Region &r, uint32_t reg, uint32_t value) {
    assert(r.regs == se);
    ++writes;
    auto &irq = se[GENI_M_IRQ_STATUS/4];
    switch (reg) {
    case GENI_M_IRQ_CLEAR:
        assert(value == irq && value != UINT32_MAX);
        irq = 0; break;
    case GENI_M_CMD0:
        assert(((value >> 9) & 0x7f) == 0xe);
        ++commands;
        if (faults == 1) { irq = GENI_M_CMD_FAILURE; break; }
        if (faults == 2) { se[TB710FU_GENI_STATUS/4] = 1; break; }
        if ((value >> 27) == GENI_OP_READ) {
            se[GENI_RX_FIFO/4] = chip[indexReg];
            se[GENI_RX_FIFO_STATUS/4] = 1;
            irq = GENI_M_CMD_DONE;
        } else {
            assert((value >> 27) == GENI_OP_WRITE);
            irq = GENI_M_TX_WATERMARK;
        }
        break;
    case GENI_TX_FIFO:
        indexReg = uint8_t(value);
        if (se[GENI_TX_LEN/4] == 2) {
            chip[indexReg] = uint8_t(value >> 8);
            if (indexReg == 3) chip[7] = (chip[3] & 0x60) ? (chip[4] & 0x80 ? 0x84 : 0x48) : 0;
        }
        irq = GENI_M_CMD_DONE;
        break;
    case GENI_M_CMD_CTRL:
        if (value == GENI_CMD_CTRL_CANCEL) ++cancel;
        else { assert(value == GENI_CMD_CTRL_ABORT); ++aborts; }
        break;
    case GENI_TX_PACK0: case GENI_TX_PACK1: case GENI_RX_PACK0: case GENI_RX_PACK1:
    case GENI_BYTE_GRAN: case GENI_TX_WATERMARK: case GENI_TX_LEN: case GENI_RX_LEN:
    case GENI_M_IRQ_EN:
        se[reg/4] = value; break;
    default: assert(false);
    }
}
#include "Tb710fuDpAuxBus.h"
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
    // Values sampled on the R17 two-lane DP + USB3 adapter. No GPIO,
    // clock, DMA or interrupt-setting write is allowed by this model.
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
    return 0;
}
"""


class DpAuxBusTest(unittest.TestCase):
    def test_borrow_se3(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bus.cpp"
            exe = Path(tmp) / ("bus.exe" if os.name == "nt" else "bus")
            src.write_text(REPLAY, encoding="utf-8")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-fno-exceptions", "-Wall", "-Wextra", "-Werror",
                            "-I", str(INPUT), str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
