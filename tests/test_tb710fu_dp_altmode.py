"""Static DP contracts, without building IOKit or touching the device."""
import ast
from fractions import Fraction
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
OTG = ROOT / "package/Tb710fuOtg"
POWER = ROOT / "package/Tb710fuPower"
DP = (OTG / "Tb710fuDp.h").read_text(encoding="utf-8")
PHY = (OTG / "Tb710fuDpPhy.h").read_text(encoding="utf-8")
ROLE = (OTG / "Tb710fuOtg.cpp").read_text(encoding="utf-8")
PAN = (POWER / "QcomAltmode.h").read_text(encoding="utf-8")


class DpAltmode(unittest.TestCase):
    def test_pan_routing_is_independent_of_hpd(self):
        routes = re.findall(r"mux == (\w+) && \(pin == (\d+)u \|\| pin == (\d+)u\)\) return (\d+)u", PAN)
        table = {(mux, int(pin)): int(n) for mux, a, b, n in routes for pin in (a, b)}
        self.assertEqual(table, {("kAltmodeMuxDp4Ln", 3): 4, ("kAltmodeMuxDp4Ln", 5): 4,
                                 ("kAltmodeMuxUsb3Dp", 4): 2, ("kAltmodeMuxUsb3Dp", 6): 2})
        self.assertIn("svid != QCOM_ALTMODE_DP_SVID || orientation > 1u", PAN)
        self.assertIn("mode + 1u", PAN)  # SC8180x packed notification
        self.assertIn("dp0 & 0x3fu", PAN)  # SM8650 extended notification
        self.assertIn("if (changed || irq) queueLocked(true)", DP)
        self.assertIn("if (!ready || !gDp.hpdState || !lanes)", DP)
        self.assertNotIn("DpPhy::gPhy.dpOnly4Lane", ROLE)

    def test_usb_handoff_and_sleep(self):
        host = ROLE.split("if (targetRole == kRoleHost", 1)[1]
        self.assertLess(host.index("setDeviceReady(false)"), host.index("enterHostMode(withdrawn)"))
        self.assertLess(host.index("enterHostMode(withdrawn)"), host.index("setHostReady(hostControllerActive())"))
        self.assertEqual(host.count("setHostReady(hostControllerActive())"), 2)
        self.assertLess(host.index("setHostReady(false)"), host.index("leaveHostMode()"))
        self.assertIn("gRoute.deviceReady && gRoute.noUsb", DP)
        self.assertIn("!gRoute.suspended && !gRoute.retrain", DP)
        self.assertIn("!tb710fu_cdc_usb_session || tb710fu_cdc_usb_session()", DP)
        self.assertLess(DP.index("DpPhy::powerOff()"), DP.index("tb710fu_cdc_reclaim_from_host()"))
        self.assertIn("sharing && (dpOnly4Lane || Usb3Phy::state.reverse != reverse)", PHY)
        self.assertIn("if (!sharing && !gPhy.rail)", PHY)
        self.assertNotIn("Usb3Phy::stop()", DP + PHY)
        self.assertIn("if (gPhy.phyPowered)", PHY)
        self.assertNotIn("(void)enableCbcr", PHY)
        self.assertNotIn("(void)updateRcgr", PHY)

    def test_edid_and_transport(self):
        # Inspect the actual CTA table, including blanking and polarity fields.
        timings = {}
        for name, body in re.findall(r"constexpr ModeTiming (\w+) = \{([^}]+)\}", DP):
            fields = body.split(",")
            clk, w, hb, hf, hs, h, vb, vf, vs, hz = map(int, fields[:10])
            self.assertEqual(round(clk * 1000 / ((w + hb) * (h + vb))), hz)
            self.assertGreaterEqual(hb, hf + hs)
            self.assertGreaterEqual(vb, vf + vs)
            timings[name] = (w, h, clk)
        modes = {int(vic): timings[name] for vic, name in
                 re.findall(r"case (\d+): considerMode\(m, (\w+), limitKhz\)", DP)}
        self.assertEqual(modes, {1: (640, 480, 25175), 4: (1280, 720, 74250), 16: (1920, 1080, 148500)})
        self.assertIn("m.hActive > 1920u", DP)
        self.assertIn("m.vActive > 1080u", DP)
        self.assertIn("if (!gDp.edidValid)", DP)
        self.assertNotIn("Fallback1080p", DP)
        self.assertIn("maxLanes != 1u", DP)
        self.assertIn("rate * 100u * maxLanes / 3u", DP)
        self.assertIn("if (!gDp.mode.valid) break;", DP)
        self.assertIn("wr(kLink + kRegTu, unit - 1u)", DP)
        self.assertLess(DP.index("rd(kLink + kRegMainlinkReady)"), DP.index("gDp.stage = 5"))

    def test_gop_ready_retries_only_a_waiting_scanout(self):
        self.assertIn("if (unblank && gRoute.hpd) queueLocked(false, true)", DP)
        retry = DP.split("else if (retryScanout) {", 1)[1].split("} else if", 1)[0]
        self.assertIn("gDp.stage == 4 && gDp.lastErr == -121 && gDp.scanoutWanted", retry)
        self.assertIn("!gDp.scanoutActive && !gDp.bistWanted", retry)
        self.assertIn("configureVideoOutput(gDp.mode, false, true)", retry)
        self.assertNotIn("queueLocked", retry)
        self.assertNotIn("runBringupLocked", retry)

    def test_unclassified_ufp_waits_only_before_host_entry(self):
        settle = ROLE.split("static void settleInitialMuxLocked()", 1)[1].split("static void otgWorker", 1)[0]
        self.assertIn("gRoleApplied != kRoleDevice || gRoleWanted != kRoleHost", settle)
        self.assertIn("partner != 2u && partner != 4u", settle)
        self.assertIn("(1u << 21) | (1u << 22)", settle)
        self.assertLess(settle.index("clock_interval_to_deadline(100u"), settle.index("while ("))
        self.assertIn("gCableDetached && gRoleWanted == kRoleHost", settle)
        self.assertIn("gRoleWanted = kRoleDevice", settle)
        self.assertNotIn("leaveHostMode", settle)
        self.assertNotIn("terminate", settle)
        self.assertIn("settleInitialMuxLocked();\n        const int targetRole = gRoleWanted;", ROLE)
        self.assertEqual(ROLE.count("IOLockWakeup(gRoleLock, &gLastUcsiStatus, false)"), 2)
        self.assertIn("connected != 0 && (partner == 2 || partner == 4)", ROLE)

    def test_synchronous_clock_and_video_ready_window(self):
        self.assertIn("mvid = 5u * m * scale;", PHY)
        self.assertIn("nvid = n * scale * divisor;", PHY)
        self.assertIn("gDp.trainedRateMbps, mvid, nvid)", DP)
        self.assertNotIn("nvid = 0x8000u", DP)
        self.assertIn("i < 500u && routeCurrent()", DP)
        for pclk, expected in [(74250, (8965, 65200)), (148500, (17985, 65400))]:
            pixel = Fraction(pclk, 1350000)
            scale = 32768 // pixel.denominator
            pair = (5 * pixel.numerator * scale, 2 * pixel.denominator * scale)
            self.assertEqual(pair, expected)
            self.assertEqual(Fraction(*pair), Fraction(pclk, 540000))

    def test_power_inputs_and_channel_loss(self):
        source = (POWER / "Tb710fuBattery.cpp").read_text(encoding="utf-8")
        lost = source.split("if (__atomic_exchange_n(&self->channelLost", 1)[1].split(
            "const bool before", 1)[0]
        self.assertIn("kAltmodeMuxNoConn", lost)
        script = (ROOT / "scripts/build-tb710fu-power.py").read_text(encoding="utf-8")
        ast.parse(script)
        self.assertIn("PACKAGE / 'QcomAltmode.h'", script.split("'sources':", 1)[1])


if __name__ == "__main__":
    unittest.main()
