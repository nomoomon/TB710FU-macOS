"""Replay the captured R17 AUX failure through the DP worker and native SE3 transport."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

if __package__:
    from . import test_tb710fu_dp_aux_bus as bus, test_tb710fu_dp_aux_route as route
else:
    import test_tb710fu_dp_aux_bus as bus
    import test_tb710fu_dp_aux_route as route


# The line and clock values are observed. Firmware, idle FIFOs, WCD identity
# and the panel's response after a real switch are explicit simulation inputs.
DEVICE = r"""
static void setup() {
    votes = 0x23c0000;
    pins[0] = pins[1024] = 0x2007;
    pins[1] = pins[1025] = 1;
    pins[2] = pins[1026] = 0x702;
    branch[0x284/4] = 0x4000;
    se[GENI_FW_REVISION/4] = 3u << 8;
    se[GENI_CLK_CFG/4] = se[GENI_SCL_COUNTERS/4] = 1;
    se[GENI_TX_PACK0/4] = 0x987;
    chip[0] = 2;
    chip[0x3a] = 1; chip[0x3b] = 3; chip[0x13] = 1; chip[0x19] = 5;
    chip[6] = 9; chip[4] = 0x14; chip[3] = 0x98; chip[5] = 1;
}
static void verifyRestored() {
    assert(chip[0] == 2 && chip[3] == 0x98 && chip[4] == 0x14 && chip[5] == 1);
    assert(!chip[7] && !chip[0x25] && !chip[0x29] && !chip[0x80] && !chip[0x81]);
    assert(se[GENI_TX_PACK0/4] == 0x987 && !se[GENI_M_IRQ_EN/4]);
    assert(!Tb710fuDpAuxBus::switchPending && !Tb710fuDpAuxBus::config.pending);
}
}
static bool responding;
"""

MAIN = r"""
static void attach(unsigned orientation = 0) {
    reset();
    gRoute.hostReady = true;
    gRoute.noUsb = gRoute.deviceReady = false;
    notify(0, orientation, kAltmodeMuxUsb3Dp, QCOM_ALTMODE_DP_SVID, 4, 1, 0);
}
int main() {
    Serial::setup();
    attach(); status[0] = kIntrAuxDone; work();
    assert(!Serial::writes && gDp.stage == 4);
    attach(); status[7] |= kIntrAuxDone; work();
    assert(!Serial::writes && !gDp.discovery.switchAttempted);
    attach(); Serial::se[TB710FU_GENI_STATUS/4] = 1; work();
    assert(!Serial::writes && !Serial::commands && transfers == 22 && gDp.lastErr == -60);
    wcdStatus("tried=1 result=0 held=0 reason=busy");
    Serial::se[TB710FU_GENI_STATUS/4] = 0;
    attach(); Serial::se[GENI_SE_IRQ_EN/4] = 4; work();
    assert(!Serial::writes && transfers == 22);
    wcdStatus("tried=1 result=0 held=0 reason=dma_or_irq");
    Serial::se[GENI_SE_IRQ_EN/4] = 0;
    // A fully routed switch still need not produce a panel response.
    attach(); work();
    assert(transfers == 44 && probes == 30 && gDp.stage == -3 && gDp.lastErr == -60 && !gDp.auxClaimed);
    wcdStatus("tried=1 result=1 held=0 reason=restored");
    Serial::verifyRestored();
    responding = true;
    for (unsigned flip = 0; flip < 2; ++flip) {
        attach(flip); work();
        assert(transfers == 23 && gDp.stage == 4 && gDp.auxClaimed && !gRoute.pending);
        assert(gDp.discovery.timeouts == 22 && gDp.discovery.probes == 15);
        assert(Serial::chip[0] == 2 && Serial::chip[3] == 0xf8);
        assert(Serial::chip[4] == (flip ? 0x94 : 0x54));
        const unsigned before = Serial::writes;
        wcdStatus("tried=1 result=1 held=1 reason=routed");
        assert(Serial::writes == before);
        notify(0, 2, kAltmodeMuxNoConn, 0, 0, 0, 0); work();
        assert(!gDp.auxClaimed && !gDp.stage);
        Serial::verifyRestored();
    }
    attach(); edidFails = true; work();
    assert(transfers == 23 && gDp.lastErr == -110 && !gDp.auxClaimed);
    Serial::verifyRestored();
}
"""


class WcdTransportTest(unittest.TestCase):
    def test_automatic_native_route(self):
        template = route.AuxRouteTest().render()
        chip = bus.REPLAY.split("static void reject(", 1)[0]
        chip = chip.replace("static bool current() { return active; }", "")
        chip = chip.replace("static bool active = true;", "")
        code = template[:template.index("// Mock only the transport")]
        code += '#include "Tb710fuDpWcd.h"\nnamespace Serial {\n' + chip + DEVICE
        code += template[template.index("static void tb710fu_cdc_reclaim_from_host()"):
                         template.index("int main() {")]
        code = code.replace("        ++transfers;", """
        if (responding && transfers == 22 && Serial::chip[3] == 0xf8 &&
            Serial::chip[4] == (gDp.orientation ? 0x94 : 0x54) &&
            Serial::chip[7] == (gDp.orientation ? 0x84 : 0x48))
            status[transfers] = kIntrAuxDone;
        ++transfers;""")
        code += MAIN
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "wcd.cpp"
            source.write_text(code, encoding="utf-8")
            exe = source.with_suffix(".exe")
            cxx = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*cxx, "-std=c++17", "-fno-exceptions", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-function", "-Wno-unused-const-variable",
                            "-I", str(bus.INPUT), "-I", str(route.PACKAGE / "Tb710fuOtg"),
                            str(source), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=15, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
