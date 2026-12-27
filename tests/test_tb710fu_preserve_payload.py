"""Exercise historical signed components in memory and on a throwaway FAT copy."""
from pathlib import Path
import json
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import tb710fu_preserve_payload as prep
from tb710fu_sensor_addon import Addon, include_board_sensors, WIFI_PATH, METAL_PATH, SENSOR_PATH

R14 = ROOT / "tests/fixtures/R14"
R15 = ROOT / "tests/fixtures/R15"
HELPER = ROOT / "tests/fixtures/helpers/offline/trust-append-module.py"


def read(path):
    return json.loads(path.read_bytes())


class PreservePayload(unittest.TestCase):
    @unittest.skipUnless(all(shutil.which(c) for c in ("mcopy", "mtype", "mdir")) and HELPER.is_file()
                         and (R14 / "offline/vendor_boot_b.img").is_file()
                         and (R15 / "Inbox/kernel/artifact.zip").is_file(), "requires local R14/R15 and mtools")
    def test_real_offline_transition(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            image = work / "payload.fat"
            base, target = read(R14 / "built.json"), read(R15 / "built.json")
            old = (R14 / "offline/vendor_boot_b.img").read_bytes()
            self.assertEqual(prep.sha(old), base["vendor_boot_b_sha256"])
            size, = struct.unpack_from("<I", old, 24)
            image.write_bytes(old[4096:4096+size])
            del old
            files = prep.fat_files(image)
            self.assertEqual(len(files), 8)
            recorded = read(R15 / "mac/kernel-bindings.json")
            kernel, wifi, services, inner, bindings = prep.artifact(R15 / "Inbox/kernel/artifact.zip")
            self.assertEqual(bindings, {k: recorded[k] for k in bindings})
            calls = prep.linked_callbacks(kernel, inner, set(recorded["direct_calls"]))
            self.assertEqual(calls, recorded["direct_calls"])
            # R15 lacks this round's provider and must not pass the release entry.
            with self.assertRaisesRegex(ValueError, "AKS EC"):
                prep.check_reference_provider(kernel, services, inner)
            self.assertEqual(prep.sha(kernel), target["kernel_sha256"])
            before, trust = files[prep.ADDON], files[prep.TRUST]
            records = Addon.addon(before)
            bundle = {p: row for p, row in records.items() if p.startswith("GPUBundles/")}
            metal = include_board_sensors(Addon.assemble(bundle))
            report = {"addon_sha256": prep.sha(metal), "signed_executable_sha256": prep.sha(bundle[METAL_PATH][1]),
                      "cdhash": target["components"]["metal"]["cdhash"]}
            # Use the actual historical bundle metadata to exercise the cross-job checks.
            build = json.loads(next(entry[1] for p, entry in bundle.items() if p.endswith("/gpu-build.json")))
            old_inputs = read(R15 / "mac/source.json")
            manifest = dict(old_inputs, aks=services, files={"package/Tb710fuAksEC.c": "test-only"})
            receipt = dict(services, board_source_sha256=manifest["source_sha256"], aks_ec_source_sha256="test-only")
            paired = dict(build, **report, board_source_sha256=manifest["source_sha256"],
                          publish=True, sensor_path=SENSOR_PATH, sensor_sha256=prep.SENSOR_SHA256)
            prep.check_build_inputs(manifest, receipt, paired, metal)
            with self.assertRaisesRegex(ValueError, "source archive"):
                prep.check_build_inputs(manifest, receipt, dict(paired, board_source_sha256="mismatch"), metal)
            with self.assertRaisesRegex(ValueError, "Metal build inputs"):
                prep.check_build_inputs(manifest, receipt, dict(paired, driver_patches={}), metal)
            parts, signed = prep.components(before, trust, base, wifi, bindings, metal, report, HELPER, work)
            self.assertEqual(signed["wifi"], target["components"]["wifi"])
            self.assertEqual(signed["metal"], target["components"]["metal"])
            self.assertNotEqual(signed["wifi"], base["components"]["wifi"])
            new = Addon.addon(parts[prep.ADDON])
            self.assertEqual(new[WIFI_PATH][1], wifi)
            self.assertEqual(new[METAL_PATH][1], records[METAL_PATH][1])
            self.assertIn(SENSOR_PATH, new)
            self.assertEqual(len(new), 27)
            unchanged, previous = prep.modules(trust)
            changed, current = prep.modules(parts[prep.TRUST])
            self.assertEqual(changed[:-1], unchanged[:-1])
            self.assertEqual(current, (previous - {base["components"]["wifi"]["cdhash"]}) | {signed["wifi"]["cdhash"]})
            modified = bytearray(wifi)
            modified[4096] ^= 1
            with self.assertRaisesRegex(ValueError, "Signed page"):
                prep.signinfo(modified)
            result = prep.write_fat(image, files, kernel, parts, work)
            self.assertEqual(result["changed_fat_files"], sorted((prep.KERNEL, prep.ADDON, prep.TRUST)))
            self.assertEqual(result["trust_modules"], 45)
            self.assertEqual(result["addon_entries"], 27)
            self.assertEqual(prep.sha(image.read_bytes()), result["fat_sha256"])
            print("Historical R14 to R15 Wi-Fi, retained Metal, new sensor pack. Offline only.")
            print("FAT entries", len(result["fat_files"]), "changed", len(result["changed_fat_files"]),
                  "addon", result["addon_entries"], "trust modules", result["trust_modules"])


if __name__ == "__main__":
    unittest.main()
