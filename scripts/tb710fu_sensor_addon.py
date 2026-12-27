# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compose the TB710FU preserve-data NGPUADD2 from the kernel and Metal outputs.

This stage handles the addon only. The signed image recipe must still match
the executable hashes to its signed inputs and verify the final trust cache.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import zipfile
import zlib


SENSOR_PATH = "EFI/UniXNU/firmware/Adsp/sensors.pack"
SENSOR_SHA256 = "27afc7f883ec2eaef81379093297fc6e9cc110fa814e18f23c62bede095e3c52"
WIFI_PATH = "bin/unixnu-wpa_supplicant"
METAL_PATH = "GPUBundles/NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal"


class Addon:
    """NGPUADD2 record layout used by UniXNU make-gpu-addon and the R15 merge."""

    @staticmethod
    def addon(blob: bytes) -> dict:
        magic, count, flags, total = struct.unpack_from("<8sIIQ", blob)
        if magic != b"NGPUADD2" or flags or total != len(blob):
            raise ValueError("invalid NGPUADD2 header")
        entries = {}
        pos = 24
        for _ in range(count):
            start = pos
            n, mode, size, packed = struct.unpack_from("<IIQQ", blob, pos)
            pos += 24
            raw = blob[pos:pos + n]
            if not 0 < n <= 160 or len(raw) != n or raw[-1] or b"\0" in raw[:-1]:
                raise ValueError("invalid NGPUADD2 path")
            name = raw[:-1].decode()
            if name in entries or name.startswith("/") or ".." in name.split("/"):
                raise ValueError("ambiguous NGPUADD2 path")
            pos += (n + 7) & ~7
            content = zlib.decompress(blob[pos:pos + packed])
            pos += (packed + 7) & ~7
            if len(content) != size or pos > total:
                raise ValueError(f"incomplete NGPUADD2 record {name}")
            entries[name] = (mode, content, blob[start:pos])
        if pos != total:
            raise ValueError("incorrect NGPUADD2 extent")
        return entries

    @staticmethod
    def assemble(entries: dict) -> bytes:
        body = b"".join(entry[2] for entry in entries.values())
        return struct.pack("<8sIIQ", b"NGPUADD2", len(entries), 0, 24 + len(body)) + body


def record_for(path: str, mode: int, content: bytes) -> tuple:
    name = path.encode() + b"\0"
    packed = zlib.compress(content, 9)
    header = struct.pack("<IIQQ", len(name), mode, len(content), len(packed))
    record = header + name + bytes(-len(name) % 8) + packed + bytes(-len(packed) % 8)
    return mode, content, record


def with_sensor_pack(entries: dict, sensor_pack: bytes) -> dict:
    """Return a copy of m.addon entries with assets/verified/sensors.pack included.

    Each value is (mode, unpacked bytes, original record). m.assemble consumes
    the record verbatim, so keep an existing matching entry even if it was
    compressed differently.
    """
    if sha256(sensor_pack).hexdigest() != SENSOR_SHA256:
        raise ValueError("unexpected assets/verified/sensors.pack SHA-256")
    result = entries.copy()
    if SENSOR_PATH in entries:
        if entries[SENSOR_PATH][1] != sensor_pack:
            raise ValueError(f"conflicting addon entry {SENSOR_PATH}")
        return result

    result[SENSOR_PATH] = record_for(SENSOR_PATH, 0o644, sensor_pack)
    return result


def assemble_preserved_addon(m, before: dict, replacements: dict) -> bytes:
    """Build the combined NGPUADD2 payload using the preserve recipe's merge module.

    before is m.addon(original_blob). The caller supplies the already selected
    and verified Wi-Fi, Metal, etc. records in the same format. The sensor
    registry is a separate data file and needs no executable trust entry.
    """
    pack = (Path(__file__).resolve().parents[1] / "assets/verified/sensors.pack").read_bytes()
    entries = with_sensor_pack(before | replacements, pack)
    addon = m.assemble(entries)
    actual = m.addon(addon)
    if actual != entries or actual[SENSOR_PATH][:2] != (0o644, pack):
        raise ValueError("NGPUADD2 combined payload readback mismatch")
    return addon


def include_board_sensors(metal_blob: bytes) -> bytes:
    """Called after make-gpu-addon, before the Metal size check and receipt."""
    return assemble_preserved_addon(Addon, Addon.addon(metal_blob), {})


def compose_preserved_addon(before_blob: bytes, wifi: bytes, metal_blob: bytes,
                            kernel_bindings: dict, metal_report: dict) -> bytes:
    """Keep the existing firmware, launchd and other records byte-for-byte."""
    before = Addon.addon(before_blob)
    incoming = Addon.addon(metal_blob)
    bundle = {p for p in before if p.startswith("GPUBundles/")}
    if METAL_PATH not in bundle or set(incoming) - {SENSOR_PATH} != bundle:
        raise ValueError("Metal bundle contents differ from preserve baseline")
    if any(incoming[p][0] != before[p][0] for p in bundle) or before[WIFI_PATH][0] != 0o755:
        raise ValueError("unexpected executable or bundle mode")
    if sha256(wifi).hexdigest() != kernel_bindings["supplicant_sha256"]:
        raise ValueError("Wi-Fi executable differs from kernel bindings")
    if (sha256(metal_blob).hexdigest() != metal_report["addon_sha256"] or
            sha256(incoming[METAL_PATH][1]).hexdigest() != metal_report["signed_executable_sha256"]):
        raise ValueError("Metal differs from build report")
    # Do not let incoming records hide a conflicting registry on the baseline.
    replacements = {p: incoming[p] for p in bundle}
    if SENSOR_PATH in incoming and incoming[SENSOR_PATH][:2] != (
            0o644, (Path(__file__).resolve().parents[1] / "assets/verified/sensors.pack").read_bytes()):
        raise ValueError("Metal sensor record mismatch")
    replacements[WIFI_PATH] = record_for(WIFI_PATH, 0o755, wifi)
    return assemble_preserved_addon(Addon, before, replacements)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline-addon", "kernel-artifact", "kernel-bindings", "metal-addon",
                 "metal-report", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    before = args.baseline_addon.read_bytes()
    with zipfile.ZipFile(args.kernel_artifact) as artifact:
        wifi = artifact.read("wifi/unixnu-wpa_supplicant")
    result = compose_preserved_addon(before, wifi, args.metal_addon.read_bytes(),
                                     json.loads(args.kernel_bindings.read_bytes()),
                                     json.loads(args.metal_report.read_bytes()))
    with args.output.open("xb") as out:
        out.write(result)
    if args.output.read_bytes() != result:
        raise ValueError("addon file readback mismatch")
    old, new = Addon.addon(before), Addon.addon(result)
    print(json.dumps({
        "entries": len(new), "bytes": len(result), "sha256": sha256(result).hexdigest(),
        "added": sorted(new.keys() - old.keys()),
        "replaced": sorted(p for p in old if new[p] != old[p]),
        "preserved": sum(new[p] == old[p] for p in old),
        "sha256_by_path": {p: sha256(new[p][1]).hexdigest()
                           for p in (SENSOR_PATH, WIFI_PATH, METAL_PATH)},
    }, indent=2))


if __name__ == "__main__":
    main()
