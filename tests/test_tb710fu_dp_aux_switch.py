"""Replay the WCD digital AUX transaction on a paged, fault-injectable bus."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


INPUT = Path(__file__).resolve().parents[1] / "package/Tb710fuInput"
HARNESS = r"""
#include <assert.h>
#include "Tb710fuDpAuxSwitch.h"
using namespace Tb710fuDpAux;

struct Device {
    State state{};
    uint8_t page = 2, r[256]{}, low[256]{};
    int reads = 0, writes = 0, switches = 0, failRead = 0, failWrite = 0;
    bool applied = false, wrongStatus = false, stuckPage = false, stuckAfterEnable = false;
    Device() {
        r[0x3a] = 1; r[0x3b] = 3;
        r[0x13] = 1; r[0x19] = 0x0d;
        r[3] = 0x98; r[4] = 0x14; r[5] = 0xa1; r[6] = 9;
        low[0x25] = 0x42; low[0x29] = 0x81; low[0x81] = 0xab; low[0x80] = 0x19;
    }
    static bool read(void *ctx, uint8_t reg, uint8_t *out) {
        Device &d = *static_cast<Device *>(ctx);
        if (++d.reads == d.failRead) return false;
        assert(!reg || d.page == 4 || d.page == 0);
        *out = !reg ? d.page : (d.page ? d.r[reg] : d.low[reg]);
        return true;
    }
    static bool write(void *ctx, uint8_t reg, uint8_t val) {
        Device &d = *static_cast<Device *>(ctx);
        const bool fail = ++d.writes == d.failWrite;
        if (fail && !d.applied) return false;
        if (!reg) {
            if (d.stuckPage && val != 4) return false;
            d.page = val;
        } else if (!d.page) {
            assert(!(d.r[3] & 0x60));
            const int mask = (reg == 0x25 || reg == 0x29) ? 8 : reg == 0x81 ? 7 : reg == 0x80 ? 0xe0 : 0;
            assert(mask && !((d.low[reg] ^ val) & ~mask));
            d.low[reg] = val;
        } else if (reg == 5) {
            assert(d.page == 4 && !(d.r[3] & 0x60) && ((d.r[5] ^ val) & 0xfe) == 0);
            d.r[5] = val;
        } else {
            assert(d.page == 4 && (reg == 3 || reg == 4));
            ++d.switches;
            if (reg == 4) {
                assert(!(d.r[3] & 0x60) && ((val ^ d.r[4]) & 0x3f) == 0);
            } else {
                assert(((val ^ d.r[3]) & 0x9f) == 0);
                assert(d.r[4] == 0x54 || d.r[4] == 0x94);
                if (d.stuckAfterEnable) d.stuckPage = true;
                d.r[7] = !(val & 0x60) ? 0 :
                         ((d.r[4] == 0x54) != d.wrongStatus ? 0x48 : 0x84);
            }
            d.r[reg] = val;
        }
        return !fail;
    }
    static void delay(unsigned us) { assert(us >= 15); }
    Bus bus() { return {this, read, write, delay}; }
    bool undo() { return restore(state, bus()); }
    void clean(uint8_t original = 2) {
        assert(page == original && r[3] == 0x98 && r[4] == 0x14 && !r[7]);
        assert(!state.route && !state.changed && !state.pagePending && !state.padPagePending);
        assert(r[5] == 0xa1 && low[0x25] == 0x42 && low[0x29] == 0x81);
        assert(low[0x81] == 0xab && low[0x80] == 0x19);
        int before = writes;
        assert(undo() && writes == before);
    }
};

static int calls, cancel;
static bool current() { return ++calls != cancel; }
static int start(Device &d, bool reverse = false, int at = 0) {
    calls = 0; cancel = at;
    return claim(d.state, d.bus(), reverse, current);
}

int main() {
    int steps = 0, count = 0, reads = 0;
    for (int i = 0; i < 2; ++i) {
        Device d;
        d.r[0x39] = i;
        assert(start(d, i) == 1);
        steps = calls; count = d.writes; reads = d.reads;
        assert(d.page == 2 && d.r[3] == 0xf8 && d.r[4] == (i ? 0x94 : 0x54));
        assert(d.r[7] == (i ? 0x84 : 0x48));
        assert(d.r[5] == 0xa0 && d.low[0x25] == 0x4a && d.low[0x29] == 0x89);
        assert(d.low[0x81] == 0xad && d.low[0x80] == 0xf9);
        assert(start(d) == -1 && d.writes == count);
        assert(d.undo()); d.clean();
    }
    Device onPage;
    onPage.page = 4;
    assert(start(onPage) == 1 && onPage.switches == 2 && onPage.undo());
    onPage.clean(4);
    for (int i = 1; i <= steps; ++i) {
        Device d;
        assert(start(d, false, i) == 0);
        d.clean();
    }
    const uint8_t incompatible[][2] = {
        {0x38,1}, {0x39,2}, {0x3a,0}, {0x3b,4}, {0x13,2}, {0x19,0x1d},
        {0x19,2}, {3,0x18}, {3,0x9a}, {3,0xf8}, {4,0x54}, {4,0x10},
        {6,0}, {6,0x49}, {7,0x48}, {7,0x10}
    };
    for (const auto &pair : incompatible) {
        Device d;
        d.r[pair[0]] = pair[1];
        assert(start(d) == 0 && !d.switches && d.page == 2);
    }
    Device invalid;
    invalid.page = 0xff;
    assert(start(invalid) == 0 && !invalid.writes);
    Device stuck;
    stuck.stuckPage = true;
    assert(start(stuck) == -1 && !stuck.switches && stuck.page == 4);
    stuck.stuckPage = false;
    assert(stuck.undo()); stuck.clean();
    Device late;
    late.stuckAfterEnable = true;
    assert(start(late) == -1 && late.switches == 4 && late.page == 4);
    assert(late.r[3] == 0x98 && late.r[4] == 0x14);
    late.stuckPage = false;
    assert(late.undo()); late.clean();
    Device wrong;
    wrong.wrongStatus = true;
    assert(start(wrong) == 0 && wrong.switches == 4);
    wrong.clean();
    for (int i = 1; i <= reads; ++i) {
        Device d;
        d.failRead = i;
        assert(start(d) == 0);
        d.clean();
    }
    for (int applied = 0; applied <= 1; ++applied) {
        for (int i = 1; i <= count; ++i) {
            Device d;
            d.applied = applied; d.failWrite = i;
            assert(start(d) == 0);
            d.clean();
        }
        Device restored;
        assert(start(restored) == 1);
        const int beforeUndo = restored.writes;
        assert(restored.undo());
        for (int i = 1; i <= restored.writes - beforeUndo; ++i) {
            Device d;
            assert(start(d) == 1);
            d.applied = applied; d.failWrite = d.writes + i;
            const bool complete = d.undo();
            if (!applied) assert(!complete);
            if (complete) d.clean();
            assert(d.undo()); d.clean();
        }
    }
    Device padOwner;
    assert(start(padOwner) == 1);
    padOwner.low[0x81] = 0xac;
    assert(!padOwner.undo() && padOwner.low[0x81] == 0xac);
    padOwner.low[0x81] = 0xad;
    assert(padOwner.undo()); padOwner.clean();
    Device other;
    assert(start(other) == 1);
    other.r[4] = 0x94; other.r[7] = 0x84;
    assert(!other.undo() && other.switches == 2 && other.page == 2);
    other.r[4] = 0x54; other.r[7] = 0x48; other.r[3] |= 1;
    assert(!other.undo() && other.switches == 2);
    other.r[3] = 0xf8;
    assert(other.undo()); other.clean();
    Device partial;
    assert(start(partial) == 1);
    partial.failWrite = partial.writes + 3;
    assert(!partial.undo() && partial.r[3] == 0x98 && partial.r[4] == 0x54);
    partial.r[3] = 0xf8; partial.r[7] = 0x48; // re-enabled by another user
    assert(!partial.undo() && partial.switches == 3);
    partial.r[3] = 0x98; partial.r[7] = 0;
    assert(partial.undo()); partial.clean();
}
"""


class DpAuxSwitchTest(unittest.TestCase):
    def test_paged_usb_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "switch.cpp"
            exe = Path(tmp) / ("switch.exe" if os.name == "nt" else "switch")
            src.write_text(HARNESS, encoding="utf-8")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-I", str(INPUT), str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
