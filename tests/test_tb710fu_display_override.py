"""Offline T38 checks for the packaging input, without applying a mode."""

from pathlib import Path
import plistlib
import re
import runpy
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
recipe = runpy.run_path(str(ROOT / "scripts/tb710fu_display_override.py"))
display_override = recipe["display_override"]


class DisplayOverride(unittest.TestCase):
    def test_kernel_and_first_boot_override_share_the_same_panel(self):
        source = ROOT / ".work/UniXNU/drivers/GopFramebuffer/NativeLegacyDisplay.cpp"
        if not source.is_file():
            self.skipTest("GopFramebuffer checkout is not available")
        build = runpy.run_path(str(ROOT / "scripts/build-tb710fu-gop-display.py"))
        generated = build["transform_display"](source)
        ids = re.findall(r'putNumber\(product,"ProductID",(0x[\da-f]+)ULL,64\)', generated)
        self.assertEqual(len(ids), 1)
        wire = int(ids[0], 16).to_bytes(8, "little")
        self.assertEqual(wire, b"A28943\0\0")
        model = int(wire[1:].rstrip(b"\0"))
        self.assertIn('putNumber(product,"LegacyManufacturerID",0x30aeu)', generated)
        product = re.findall(r'edid\[10\]=(0x[\da-f]+);edid\[11\]=(0x[\da-f]+);', generated)
        self.assertEqual(len(product), 1)
        self.assertEqual(bytes(int(b, 16) for b in product[0]), model.to_bytes(2, "little"))
        self.assertIn("containerID(x+8)", generated)
        with tempfile.TemporaryDirectory() as tmp:
            data, stage = Path(tmp) / "Data", Path(tmp) / "stage"
            data.mkdir()
            recipe["main"](["--builtin", "--data-root", str(data), "--stage-root", str(stage)])
            relative, expected = display_override(0x610, model)
            self.assertTrue(relative.endswith("DisplayVendorID-610/DisplayProductID-710f"))
            self.assertEqual((stage / relative).read_bytes(), expected)
            self.assertEqual(list(data.iterdir()), [])

    def test_stage_observed_builtin_and_preserve_other_modes(self):
        observation = {"core_graphics": {"panels": [
            {"builtin": False, "main": True, "vendor": 5, "model": 6},
            {"builtin": True, "main": False, "vendor": 0x30ae, "model": 0x710f},
        ]}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Data"
            source.mkdir()
            stage = recipe["stage_override"]
            relative, desired = display_override(0x30ae, 0x710f)
            new = stage(observation, source, root / "new")
            self.assertEqual(new, root / "new" / relative)
            self.assertEqual(new.read_bytes(), desired)
            old = source / relative
            old.parent.mkdir(parents=True)
            modes = plistlib.loads(desired)["scale-resolutions"]
            prior = {"IOGFlags": 8, "OtherKey": "keep",
                     "scale-resolutions": [b"existing", modes[0]]}
            original = plistlib.dumps(prior, fmt=plistlib.FMT_BINARY)
            old.write_bytes(original)
            merged = stage(observation, source, root / "upgrade").read_bytes()
            self.assertEqual(old.read_bytes(), original)
            self.assertTrue(merged.startswith(b"bplist"))
            result = plistlib.loads(merged)
            self.assertEqual(result["OtherKey"], "keep")
            self.assertEqual(result["IOGFlags"], 12)
            self.assertEqual(result["scale-resolutions"], [b"existing", *modes])
            observation["core_graphics"]["panels"].pop()
            with self.assertRaises(ValueError):
                stage(observation, source, root / "no-internal")

    def test_r15_builtin_cg_identity(self):
        # link-usb-display-20261226-210924.txt:6 reports the generic 'unkn'
        # model. This checks the generated input, not WindowServer matching.
        path, data = display_override(0x610, 0x756E6B6E)
        self.assertEqual(path, "Library/Displays/Contents/Resources/Overrides/"
                               "DisplayVendorID-610/DisplayProductID-756e6b6e")
        config = plistlib.loads(data)
        self.assertEqual(config["DisplayVendorID"], 0x610)
        self.assertEqual(config["DisplayProductID"], int.from_bytes(b"unkn", "big"))
        self.assertEqual([row.hex() for row in config["scale-resolutions"]],
                         ["00000c80000007d0", "00000a0000000640"])

    def test_matches_supplied_cg_identity(self):
        # Synthetic CG values deliberately differ from the board's EDID and IOAV.
        for vendor, model, suffix in (
            (0x0610, 0x00AB, "DisplayVendorID-610/DisplayProductID-ab"),
            (0x30AE, 0x0001, "DisplayVendorID-30ae/DisplayProductID-1"),
            (0x30AE, 0x710F, "DisplayVendorID-30ae/DisplayProductID-710f"),
        ):
            with self.subTest(vendor=vendor, model=model):
                path, data = display_override(vendor, model)
                self.assertEqual(path, "Library/Displays/Contents/Resources/Overrides/" + suffix)
                config = plistlib.loads(data)
                self.assertEqual(config["DisplayVendorID"], vendor)
                self.assertEqual(config["DisplayProductID"], model)

    def test_only_current_and_enlarged_retina_canvases(self):
        _, data = display_override(0x0610, 0x00AB)
        self.assertEqual(plistlib.loads(data), {
            "DisplayVendorID": 0x0610,
            "DisplayProductID": 0x00AB,
            "IOGFlags": 4,
            "scale-resolutions": [
                bytes.fromhex("00000c80 000007d0"),  # 1600 x 1000 points
                bytes.fromhex("00000a00 00000640"),  # 1280 x 800 points
            ],
        })


if __name__ == "__main__":
    unittest.main()
