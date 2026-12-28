"""Replay the driver's DPCD discovery and retry code without MMIO or IOKit."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


DP = Path(__file__).resolve().parents[1] / "package/Tb710fuOtg/Tb710fuDp.h"

HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

@DIAG@
static struct {
    int stage, lastErr;
    unsigned trial, busSequence;
    uint32_t hwVersion, altNotifyCount, orientation;
    AuxDiscovery discovery;
    struct { const char *busResult; } evidence;
    uint8_t dpcd[16];
    bool auxClaimed;
    bool lock;
} gDp;
namespace DpPhy { static struct { bool auxReady; } gPhy = {true}; }
static bool routeCurrent() { return true; }
static bool auxRouteCurrent() { return true; }
static int tb710fu_dp_aux_claim(uint32_t, bool (*)()) { assert(false); return 0; }
static const char *tb710fu_dp_aux_status() { assert(false); return "unused"; }
static int attempts, delays, first, last, probes, sleeps;
static void IOLockUnlock(bool held) { assert(held); gDp.lock = false; }
static void IOLockLock(bool held) { assert(!held); gDp.lock = true; }
static void IOSleep(unsigned ms) { assert(!gDp.lock && ms == 150); ++sleeps; }
static int auxTransferOnce(bool native, bool read, uint32_t addr, uint8_t *buf,
                           uint32_t size, bool noAddr, bool noStop, bool *, bool retryDiscovery = false) {
    assert(gDp.lock && native && read && !noAddr && !noStop);
    if (addr == 0x2200u) {
        assert(size == 16 && gDp.dpcd[14] == 0x80);
        buf[0] = 0x14; buf[14] = 3;
        return 16;
    }
    assert(addr == 0);
    if (size == 1) {
        assert(!retryDiscovery && ++probes == sleeps);
        return 0; // Empty reply must not advance to EDID or overwrite the original failure.
    }
    assert(buf == gDp.dpcd && size == 16);
    assert(retryDiscovery == (attempts < 6));
    return ++attempts == 1 ? first : last;
}
static void IODelay(unsigned us) { assert(us == 1000); ++delays; }

@READ@
@DELAY@
static void discover() {
    const bool reverse = false;
@DISCOVER@
}

static void replay(int initial, int next, int expected, int count, int waits, int rounds = 0) {
    gDp = {};
    gDp.lock = true;
    gDp.hwVersion = 0x10050001;
    first = initial;
    last = next;
    attempts = delays = probes = sleeps = 0;
    discover();
    assert(gDp.stage == (expected < 0 ? -3 : 2) && gDp.lastErr == expected);
    assert(attempts == count && delays == waits);
    assert(gDp.lock && probes == rounds && sleeps == rounds);
}
int main() {
    gDp.lock = true;
    gDp.dpcd[0] = 0x12; gDp.dpcd[14] = 0x80;
    first = 16;
    discover();
    assert(gDp.dpcd[0] == 0x14 && gDp.dpcd[14] == 3);
    assert(trainingDelayUs(gDp.dpcd, true) == 100 && trainingDelayUs(gDp.dpcd, false) == 12000);
    gDp.dpcd[0] = 0x12; gDp.dpcd[14] = 0x82;
    assert(trainingDelayUs(gDp.dpcd, true) == 8000 && trainingDelayUs(gDp.dpcd, false) == 8000);
    gDp.dpcd[14] = 0;
    assert(trainingDelayUs(gDp.dpcd, true) == 100 && trainingDelayUs(gDp.dpcd, false) == 400);
    replay(16, 0, 0, 1, 0);
    replay(-11, 16, 0, 2, 1);
    replay(-11, -60, -60, 7, 7);
    replay(-60, -11, -11, 7, 7);
    replay(-5, 0, -5, 1, 0);
    replay(-60, -19, -19, 2, 1);
    replay(-60, -60, -60, 7, 7, 15);
    attempts = delays = 0;
    first = last = -60;
    assert(auxDpcdRead(0, gDp.dpcd, 16) == -11 && attempts == 7 && delays == 7);
}
"""


class DpAuxTest(unittest.TestCase):
    def test_phy_reset_before_aux_programming(self):
        dp = DP.read_text(encoding="utf-8")
        usb = DP.with_name("Tb710fuUsb3Phy.h").read_text(encoding="utf-8")
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
struct MmioRegion { uint32_t *va; };
static uint32_t ctrl[0x4000/4], cc[0x9000/4], qmp[0x3000/4];
static unsigned elapsed, pulses;
static bool clockStuck;
static void barrier() {
    if (!clockStuck) cc[0x81bc/4] = 0;  // RCGR update completes
}
static bool phyFirst;
static void IODelay(unsigned us) {
    if (ctrl[0x14/4]) {
        assert(ctrl[0x14/4] == 5 && ctrl[0x10/4] == 0 && ctrl[0x230/4] == unsigned(!phyFirst));
        assert((cc[0x8058/4] & 1) && !qmp[0x2a18/4] && !qmp[0x2a24/4]);
        assert(us == 1000);
        ++pulses;
    }
    elapsed += us;
}
static bool mapMmio(MmioRegion &, uint64_t, uint64_t) { return false; }
static void unmapMmio(MmioRegion &) {}
static int (*tb710fu_cdc_usb3_supply)(int);
namespace Usb3Phy {
@USB@
}
#include "Tb710fuDpPhy.h"
static struct { MmioRegion dp; uint32_t hwVersion; } gDp;
@REGS@
@INIT@
int main() {
    auto &phy = DpPhy::gPhy;
    phy.mapped = true;
    phy.dispCc.va = cc;
    phy.qmp.va = qmp;
    // USB3 owns the common reset and supply. No GCC USB mapping is provided.
    Usb3Phy::state.ready = true;
    qmp[0] = 1;
    qmp[0x1c/4] = 0xf;
    assert(!initAux(true, false) && !initAux(false, true));
    clockStuck = true;
    assert(!initAux(false, false) && !phy.auxReady && !phy.phyPowered);
    assert(!pulses && !qmp[0x2a18/4]);
    DpPhy::powerOff();
    clockStuck = false;
    gDp.dp.va = ctrl;
    ctrl[0] = 0x10050001;
    for (unsigned variant = 0; variant < 4; ++variant) {
        const bool reverse = variant & 1;
        phyFirst = variant >= 2;
        ctrl[0x230/4] = 0;
        Usb3Phy::state.reverse = reverse;
        elapsed = pulses = 0;
        qmp[0x2a18/4] = qmp[0x2a24/4] = 0;
        assert(initAux(reverse, false, phyFirst));
        assert(ctrl[0x230/4] == 1);
        assert(gDp.hwVersion == ctrl[0] && pulses == 1 && elapsed == 3100);
        assert(!ctrl[0x14/4] && phy.auxReady && phy.reverse == reverse);
        assert(qmp[0x2a18/4] == 0x67 && qmp[0x2a24/4] == 0x13);
        assert(qmp[0] == 3 && qmp[0x1c/4] == 0xc);
        DpPhy::powerOff();
        assert(!phy.auxReady && qmp[0] == 1 && qmp[0x1c/4] == 0xf);
    }
}
"""
        code = harness.replace("@USB@", usb[usb.index("constexpr uint64_t kGccUsb"):usb.index("static bool waitBits(")])
        code = code.replace("@REGS@", dp[dp.index("constexpr uint32_t kAhb"):dp.index("struct ModeTiming")])
        code = code.replace("@INIT@", dp[dp.index("static inline uint32_t rd("):dp.index("static int auxTransferOnce(")])
        bringup = dp[dp.index("static void runBringupLocked("):dp.index("int dpcdResult = 0;")]
        self.assertIn("if (!initAux(reverse, dpOnly4Lane, gDp.trial % 10 >= 3))", bringup)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "dp_phy_reset.cpp"
            exe = src.with_suffix(".exe")
            src.write_text(code, encoding="utf-8")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                            "-Wno-unused-const-variable", "-I", str(DP.parent), str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)

    def test_edid_seeks_after_lost_reply(self):
        dp = DP.read_text(encoding="utf-8")
        code = dp[dp.index("static bool readEdidBlock("):dp.index("// The board mirror")]
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
static struct {
    struct { const char *edidResult[2]; unsigned edidPos; int edidRc; } evidence;
} gDp;
static uint8_t rom[256], pointer;
static unsigned seeks, reads, delays;
static bool lost, detached;
static void IODelay(unsigned usec) { assert(usec == 1000); ++delays; }
static int auxTransferOnce(bool native, bool read, uint32_t address, uint8_t *data, uint32_t n,
                           bool noAddress, bool noStop) {
    assert(!native && address == 0x50 && !noAddress);
    if (detached) return -19;
    if (!read) {
        assert(n == 1 && noStop);
        ++seeks;
        pointer = *data;
        return 1;
    }
    assert(n == 16 && !noStop);
    ++reads;
    memcpy(data, rom + pointer, 16);
    pointer = uint8_t(pointer + 16);
    if (!lost && pointer == 48) {
        lost = true;
        memset(data, 0, 16);
        return -60;
    }
    return 16;
}
@EDID@
int main() {
    uint8_t block[128] = {};
    memset(rom + 1, 0xff, 6);
    rom[33] = 6;
    rom[128] = 2; rom[255] = 254;
    assert(readEdidBlock(0, block) && !memcmp(block, rom, 128));
    assert(lost && reads == 9 && seeks == 9 && delays == 1);
    assert(readEdidBlock(128, block) && !memcmp(block, rom + 128, 128));
    assert(reads == 17 && seeks == 17);
    rom[255] = 1;
    assert(!readEdidBlock(128, block));
    auto &e = gDp.evidence;
    assert(!strcmp(e.edidResult[0], "ok") && !strcmp(e.edidResult[1], "checksum"));
    assert(e.edidPos == 240 && e.edidRc == 16);
    rom[0] = 0x42;
    assert(!readEdidBlock(0, block) && !strcmp(e.edidResult[0], "header"));
    detached = true;
    assert(!readEdidBlock(0, block) && delays == 1);
    assert(!strcmp(e.edidResult[0], "transfer") && e.edidPos == 0 && e.edidRc == -19);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "dp_edid.cpp"
            exe = src.with_suffix(".exe")
            src.write_text(harness.replace("@EDID@", code), encoding="utf-8")
            subprocess.run([*shlex.split(os.environ.get("CXX", "c++")), "-std=c++17", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_initial_read_preserves_last_error(self):
        dp = DP.read_text(encoding="utf-8")
        read = dp[dp.index("static int auxDpcdRead("):dp.index("static int auxDpcdWrite(")]
        read += dp[dp.index("static int readCaps("):dp.index("static void recordTrial(")]
        start = dp.index("gDp.stage = 1;", dp.index("static void runBringupLocked("))
        discover = dp[start:dp.index("uint8_t extension[", start)]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "dp_aux.cpp"
            exe = Path(tmp) / ("dp_aux.exe" if os.name == "nt" else "dp_aux")
            delay = dp[dp.index("static unsigned trainingDelayUs("):dp.index("static bool trainLink(")]
            diag = dp[dp.index("struct TrialOptions {"):dp.index("// One trial per hotplug")]
            src.write_text(HARNESS.replace("@DIAG@", diag).replace("@READ@", read)
                           .replace("@DISCOVER@", discover).replace("@DELAY@", delay),
                           encoding="utf-8")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            lines = subprocess.check_output([str(exe)], text=True).splitlines()
        self.assertEqual(lines, ["TB710FU DP: DPCD read failed (hw=0x10050001)"] * 5)


if __name__ == "__main__":
    unittest.main()
