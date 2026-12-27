"""Offline NGPUADD2 sensor record checks. The optional R15 replay runs in memory."""

import ast
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import runpy
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import zipfile
import zlib


ROOT = Path(__file__).resolve().parents[1]
RECIPE = runpy.run_path(str(ROOT / "scripts/tb710fu_sensor_addon.py"))
with_sensor_pack = RECIPE["with_sensor_pack"]
assemble_preserved_addon = RECIPE["assemble_preserved_addon"]
Addon = RECIPE["Addon"]
record_for = RECIPE["record_for"]
WIFI = RECIPE["WIFI_PATH"]
METAL = RECIPE["METAL_PATH"]
PACK = (ROOT / "assets/verified/sensors.pack").read_bytes()
KEY = "EFI/UniXNU/firmware/Adsp/sensors.pack"
PIN = "27afc7f883ec2eaef81379093297fc6e9cc110fa814e18f23c62bede095e3c52"
R15 = ROOT / "tests/fixtures/R15/TB710FU-R15-B-preserve.zip"
MERGE = ROOT / "tests/fixtures/helpers/offline/merge.py"
FAT = ROOT / ".work/r15-32/fatproof.py"


class SensorAddon(unittest.TestCase):
    def test_combined_recipe(self):
        before = {"wifi": (0o755, b"old", b"wifi"), "other": (0o644, b"old", b"keep")}
        replacements = {"wifi": (0o755, b"new", b"wifi2"), "metal": (0o755, b"gpu", b"metal")}
        expected = with_sensor_pack(before | replacements, PACK)
        merge = SimpleNamespace(assemble=Mock(return_value=b"combined"), addon=Mock(return_value=expected))
        self.assertEqual(assemble_preserved_addon(merge, before, replacements), b"combined")
        merge.assemble.assert_called_once_with(expected)
        merge.addon.assert_called_once_with(b"combined")
        self.assertEqual(before["wifi"][1], b"old")
        self.assertNotIn(KEY, before)
        for missing in ("wifi", "other", "metal", KEY):
            merge.addon.return_value = {k: v for k, v in expected.items() if k != missing}
            with self.assertRaisesRegex(ValueError, "readback"):
                assemble_preserved_addon(merge, before, replacements)

    def test_record(self):
        original = {}
        updated = with_sensor_pack(original, PACK)
        self.assertEqual(original, {})
        self.assertEqual(list(updated), [KEY])
        mode, payload, record = updated[KEY]
        self.assertEqual((mode, payload), (0o644, PACK))
        name = KEY.encode() + b"\0"
        n, flags, size, packed = struct.unpack_from("<IIQQ", record)
        self.assertEqual((n, flags, size), (len(name), 0o644, 288793))
        start = 24 + ((n + 7) & ~7)
        self.assertEqual(record[24:start], name.ljust(start - 24, b"\0"))
        self.assertEqual(record[start + packed:], bytes((-packed) % 8))
        data = zlib.decompress(record[start:start + packed])
        self.assertEqual(sha256(data).hexdigest(), PIN)
        self.assertEqual(data, PACK)

    def test_existing_record_is_not_recompressed(self):
        # Use a different compression level so replacing the record would be observable.
        name = KEY.encode() + b"\0"
        compressed = zlib.compress(PACK, 1)
        raw = struct.pack("<IIQQ", len(name), 0o644, len(PACK), len(compressed))
        raw += name.ljust((len(name) + 7) & ~7, b"\0")
        raw += compressed.ljust((len(compressed) + 7) & ~7, b"\0")
        original = {KEY: (0o644, PACK, raw)}
        self.assertEqual(with_sensor_pack(original, PACK)[KEY][2], raw)

    def test_conflict_and_wrong_input(self):
        old = (0o644, b"other", b"old record")
        original = {KEY: old}
        with self.assertRaises(ValueError):
            with_sensor_pack(original, PACK)
        self.assertEqual(original[KEY], old)
        with self.assertRaises(ValueError):
            with_sensor_pack({}, PACK[:-1])

    def test_preserve_cli_replaces_both_binaries_and_bundle_resources(self):
        marker = "GPUBundles/NativeAdrenoMetal.publish"
        extra = "Library/LaunchDaemons/org.unixnu.wifi.supplicant.plist"
        before = {p: record_for(p, mode, b"baseline") for p, mode in
                  [(WIFI, 0o755), (METAL, 0o755), (marker, 0o644), (extra, 0o644)]}
        incoming = {p: record_for(p, before[p][0], b"replacement") for p in (marker, METAL)}
        metal = RECIPE["include_board_sensors"](Addon.assemble(incoming))
        wifi = b"replacement wifi"
        bindings = {"supplicant_sha256": sha256(wifi).hexdigest()}
        report = {"addon_sha256": sha256(metal).hexdigest(),
                  "signed_executable_sha256": sha256(incoming[METAL][1]).hexdigest()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "old").write_bytes(Addon.assemble(before))
            (root / "metal").write_bytes(metal)
            (root / "report").write_text(json.dumps(report))
            (root / "bindings").write_text(json.dumps(bindings))
            with zipfile.ZipFile(root / "kernel.zip", "w") as z:
                z.writestr("wifi/unixnu-wpa_supplicant", wifi)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                RECIPE["main"](["--baseline-addon", str(root / "old"),
                                "--metal-addon", str(root / "metal"),
                                "--metal-report", str(root / "report"),
                                "--kernel-artifact", str(root / "kernel.zip"),
                                "--kernel-bindings", str(root / "bindings"),
                                "--output", str(root / "combined")])
            actual = Addon.addon((root / "combined").read_bytes())
            self.assertEqual(actual, before | incoming | {WIFI: record_for(WIFI, 0o755, wifi)}
                             | with_sensor_pack({}, PACK))
            receipt = json.loads(stdout.getvalue())
            self.assertEqual(receipt["added"], [KEY])
            self.assertEqual(receipt["replaced"], sorted([marker, METAL, WIFI]))
            self.assertEqual(receipt["preserved"], 1)
        for field in ("addon_sha256", "signed_executable_sha256", "supplicant_sha256"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "differs"):
                RECIPE["compose_preserved_addon"](Addon.assemble(before), wifi, metal,
                    bindings | {field: "other"}, report | {field: "other"})

    @unittest.skipUnless(all(p.is_file() for p in (R15, MERGE, FAT)), "local R15 replay inputs absent")
    def test_preserve_r15(self):
        # Load only the original read/assemble functions. Both historical scripts
        # have top-level dependencies or side effects outside this replay.
        helpers = dict(struct=struct, zlib=zlib, u=struct.unpack_from, require=self.assertTrue)
        for path, digest, names in (
            (MERGE, "d4d8a6fc12406b06759d156a208731886fda0da0d0184c22923b225291e44c6d", {"addon", "assemble"}),
            (FAT, "314ede6d73f5637f2dc7b1019b74647a8770c6d5519ae46685db30b95df47225", {"fat"}),
        ):
            source = path.read_bytes()
            self.assertEqual(sha256(source).hexdigest(), digest)
            tree = ast.parse(source)
            tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in names]
            exec(compile(tree, str(path), "exec"), helpers)

        with zipfile.ZipFile(R15) as archive:
            fat = helpers["fat"](archive.read("vendor_boot_b.img"))
        addon = fat["::/efi/unixnu/payloads/kernel.macho.gpuaddon"]
        self.assertEqual(sha256(addon).hexdigest(), "21a3764181607c839e30827120d4573e6f01d1b4d1087a70446893e2672fcbc0")
        original = helpers["addon"](addon)
        self.assertEqual(len(original), 26)
        self.assertNotIn(KEY, original)
        merge = SimpleNamespace(assemble=Mock(wraps=helpers["assemble"]), addon=helpers["addon"])
        updated = assemble_preserved_addon(merge, original, {})
        merge.assemble.assert_called_once()
        self.assertEqual(helpers["assemble"](original), addon)
        self.assertEqual(updated[24:len(addon)], addon[24:])
        result = helpers["addon"](updated)
        self.assertEqual(list(result), [*original, KEY])
        self.assertEqual(len(result), 27)
        self.assertEqual(result[KEY][:2], (0o644, PACK))
        self.assertEqual(sha256(result[KEY][1]).hexdigest(), PIN)
        self.assertEqual(assemble_preserved_addon(merge, result, {}), updated)

        # Replace two records on the original 26-item input in the same pass.
        # Recompress their real bytes so no new binary or signature is needed.
        wifi = "bin/unixnu-wpa_supplicant"
        metal, = (key for key in original if key.endswith("/MacOS/NativeAdrenoMetal"))
        replacements = {}
        for key in (wifi, metal):
            mode, data, old = original[key]
            name = key.encode() + b"\0"
            packed = zlib.compress(data, 1)
            record = struct.pack("<IIQQ", len(name), mode, len(data), len(packed))
            for part in (name, packed):
                record += part + bytes(-len(part) % 8)
            self.assertNotEqual(record, old)
            replacements[key] = mode, data, record
        merge.assemble.reset_mock()
        combined = assemble_preserved_addon(merge, original, replacements)
        merge.assemble.assert_called_once()
        self.assertEqual(helpers["addon"](combined), result | replacements)
        # Exercise the production Metal output and preserve stages against the
        # installed recipe's independent decoder. No binaries are built or signed.
        self.assertEqual(Addon.addon(addon), original)
        bundle = {p: replacements.get(p, v) for p, v in original.items() if p.startswith("GPUBundles/")}
        metal_blob = RECIPE["include_board_sensors"](helpers["assemble"](bundle))
        self.assertEqual(helpers["addon"](metal_blob), with_sensor_pack(bundle, PACK))
        bindings = json.loads((R15.parent / "mac/kernel-bindings.json").read_bytes())
        report = {"addon_sha256": sha256(metal_blob).hexdigest(),
                  "signed_executable_sha256": sha256(bundle[METAL][1]).hexdigest()}
        actual = RECIPE["compose_preserved_addon"](addon, original[WIFI][1], metal_blob, bindings, report)
        self.assertEqual(helpers["addon"](actual), result | bundle |
                         {WIFI: record_for(WIFI, 0o755, original[WIFI][1])})


if __name__ == "__main__":
    unittest.main()
