"""Offline mode fixtures and source contracts, without changing a display."""
from pathlib import Path
import re
import unittest


VIEW = (Path(__file__).resolve().parents[1] /
        "tools/tb710fu-touch-suite/OPDTouchControl/OPDSettingsViews.swift").read_text(encoding="utf8")
SELECTOR = VIEW.split("private func hiDpiTarget(", 1)[1].split("private func applyHiDpiScale(", 1)[0]


class HiDpiTarget(unittest.TestCase):
    def test_selection_and_application(self):
        self.assertIn(".disabled(!canEnlarge25)", VIEW)
        self.assertIn("canEnlarge25 = hiDpiTarget(2.5, display: d, current: cur).mode != nil", VIEW)
        self.assertIn("didChangeScreenParametersNotification", VIEW)
        for factor in ("2.0", "2.5", "3.125", "3.333"):
            self.assertIn(f"applyHiDpiScale({factor})", VIEW)
        apply = VIEW.split("private func applyHiDpiScale(", 1)[1].split("// MARK: - 4.", 1)[0]
        self.assertLess(apply.index("hiDpiTarget(factor, display: d, current: cur)"),
                        apply.index("guard let best else"))
        self.assertLess(apply.index("guard let best else"), apply.index("CGBeginDisplayConfiguration"))
        self.assertIn("CGConfigureDisplayWithDisplayMode(cfg, d, best, nil)", apply)
        self.assertIn("CGCompleteDisplayConfiguration(cfg, .permanently)", apply)
        self.assertIn("cur.pixelWidth == w * 2 && cur.pixelHeight == h * 2", VIEW)
        self.assertIn("cur.pixelWidth == w && cur.pixelHeight == h", VIEW)

    def test_offline_mode_list(self):
        for condition in ("CGDisplayIsBuiltin(d) != 0", "CGDisplayVendorNumber(d) == 0x30ae",
                          "CGDisplayModelNumber(d) == 0x710f", "cur.refreshRate > 0",
                          "d == CGMainDisplayID() && CGDisplayVendorNumber(d) == 0x30ae",
                          "CGDisplayModelNumber(d) == 1 && NSScreen.screens.contains",
                          'screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")]',
                          'number.uint32Value == d && screen.localizedName == "TB710FU"',
                          "CGDisplayModelNumber(d) == 0x710f) || edidPanel",
                          "$0.width == tw && $0.height == th",
                          "$0.pixelWidth == tw * 2 && $0.pixelHeight == th * 2",
                          "factor == 2.5 ? $0.refreshRate == targetHz"):
            self.assertIn(condition, SELECTOR)
        branch = SELECTOR.split("else if factor == 2.5 {", 1)[1].split("guard", 1)[0]
        sizes = [tuple(map(int, pair)) for pair in re.findall(r"\((\d+), (\d+)\)", branch)]
        self.assertEqual(sizes, [(1280, 800), (800, 1280)])
        # Replay the dimension comparisons extracted from the Swift selector.
        predicate = SELECTOR.split("let best = modes.first {", 1)[1].split("}", 1)[0]
        comparisons = re.findall(r"\$0\.(\w+) == (tw|th)(?: \* (\d+))?", predicate)
        self.assertEqual(len(comparisons), 4)

        def select(size, hz, rows):
            target = dict(zip(("tw", "th"), size))
            for row in rows:
                fields = dict(zip(("width", "height", "pixelWidth", "pixelHeight"), row))
                if row[-1] == hz and all(fields[name] == target[dimension] * int(scale or 1)
                                         for name, dimension, scale in comparisons):
                    return row
            return None

        for width, height in sizes:
            for hz in (60, 120, 144):
                target = (width, height, width * 2, height * 2, hz)
                wrong = [(width, height, width, height, hz),
                         (width, height, width * 2, height, hz),
                         (width, height, width * 2, height * 2, hz - 0.1),
                         (height, width, height * 2, width * 2, hz)]
                self.assertIsNone(select((width, height), hz, wrong))
                self.assertEqual(select((width, height), hz, wrong + [target]), target)


if __name__ == "__main__":
    unittest.main()
