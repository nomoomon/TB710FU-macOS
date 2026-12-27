#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline TB710FU preserve-data FAT stage. Does not sign, flash or open a device.

Inputs are the approved baseline vendor image and receipt, prelinked kernel
artifact, matching source manifest and Metal output, and locked UniXNU trust helper.
The output is the FAT payload for the existing B-slot signing recipe.
"""
import argparse
import bisect
from hashlib import sha256
import json
import lzma
from pathlib import Path
import plistlib
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile

from tb710fu_sensor_addon import (Addon, METAL_PATH, SENSOR_PATH, SENSOR_SHA256, WIFI_PATH,
                                  compose_preserved_addon)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from check_payload_fat import geometry
from verify_kernel import LOCK, require, verify_image

KERNEL = "::/EFI/UniXNU/Payloads/kernel.macho"
ADDON, TRUST = KERNEL + ".gpuaddon", KERNEL + ".trustcache"
HELPER_SHA256 = "5de6c87ea926e2c9b6eefba8ecf643dec656e693d24aa51d7c06f7fb0e57fa4d"
LAUNCH = "Library/LaunchDaemons/org.unixnu.wifi.supplicant.plist"


def sha(data):
    return sha256(data).hexdigest()


def commands(data, offset=0):
    count, length = struct.unpack_from("<II", data, offset + 16)
    pos = offset + 32
    end = pos + length
    require(end <= len(data), "Truncated Mach-O commands")
    for _ in range(count):
        tag, n = struct.unpack_from("<II", data, pos)
        require(8 <= n <= end - pos, "Invalid Mach-O command size")
        yield tag, data[pos:pos+n]
        pos += n
    require(pos == end, "Incomplete Mach-O command table")


def signinfo(exe):
    """R15 metal.py's arm64e CodeDirectory and signed-page checks."""
    magic, arch, cpu = struct.unpack_from("<III", exe)
    require((magic, arch, cpu & 0xffffff) == (0xfeedfacf, 0x100000c, 2), "Expected arm64e")
    lc, = (entry for tag, entry in commands(exe) if tag == 0x1d)
    off, size = struct.unpack_from("<II", lc, 8)
    sig = exe[off:off+size]
    magic, n, count = struct.unpack_from(">III", sig)
    require(magic == 0xfade0cc0 and 12 + count * 8 <= n <= len(sig) == size, "Signature header")
    p, = (start for i in range(count) for kind, start in
          [struct.unpack_from(">II", sig, 12 + 8*i)] if kind == 0)
    magic, length, _, flags, hashes, ident, special, pages, limit = struct.unpack_from(">9I", sig, p)
    cd = sig[p:p+length]
    require(magic == 0xfade0c02 and p + length <= n and length >= 44 and cd[36:38] == bytes([32, 2])
            and cd[39] in (12, 14) and flags & 2, "Expected ad hoc SHA-256 CodeDirectory")
    page = 1 << cd[39]
    require(limit == off and (limit + page - 1) // page == pages and hashes + pages*32 <= length
            and 44 <= ident < hashes - special*32, "CodeDirectory extent")
    for i in range(pages):
        digest = sha256(exe[i*page:min((i+1)*page, limit)]).digest()
        require(digest == cd[hashes+i*32:hashes+(i+1)*32], "Signed page integrity")
    info = dict(sha256=sha(exe), cdhash=sha(cd)[:40],
                identifier=cd[ident:cd.index(b"\0", ident, hashes-special*32)].decode(), bytes=len(exe))
    return info, page


def modules(data):
    count, = struct.unpack_from("<I", data)
    offsets = (*struct.unpack_from(f"<{count}I", data, 4), len(data))
    require(count > 0 and offsets[0] == 4 + 4*count, "Trust bundle directory")
    blocks, hashes = [], set()
    for a, b in zip(offsets, offsets[1:]):
        block = data[a:b]
        version, _, entries = struct.unpack_from("<I16sI", block)
        stride = {0: 20, 1: 22, 2: 24}[version]
        require(len(block) == 24 + entries*stride, "Trust module extent")
        blocks.append(block)
        hashes.update(block[j:j+20].hex() for j in range(24, len(block), stride))
    return blocks, hashes


def update_trust(data, previous, signed, helper, work):
    """Replace Wi-Fi/Metal IDs in the final board module, retaining existing apps."""
    require(sha(helper.read_bytes()) == HELPER_SHA256, "Expected locked UniXNU trust helper")
    blocks, known = modules(data)
    require(struct.unpack_from("<I", blocks[-1])[0] == 2, "Expected board module v2")
    owner = {blocks[-1][j:j+20].hex() for j in range(24, len(blocks[-1]), 24)}
    old = {previous[k]["cdhash"] for k in signed}
    new = {v["cdhash"] for v in signed.values()}
    require(old <= owner and all(i["cdhash"] in known for i in previous.values()), "Baseline trust mismatch")
    offsets, cursor = [], 4 * len(blocks)
    for block in blocks[:-1]:
        offsets.append(cursor)
        cursor += len(block)
    prefix = struct.pack(f"<{len(blocks)}I", len(offsets), *offsets) + b"".join(blocks[:-1])
    source = work / "vendor.tc"
    source.write_bytes(prefix)

    def append(ids, path):
        subprocess.run([sys.executable, "-B", helper, source, path, *sorted(ids)],
                       stdout=subprocess.PIPE, check=True)
        return path.read_bytes()

    require(append(owner, work / "prior.tc") == data, "Unexpected baseline board module")
    result = append((owner - old) | new, work / "next.tc")
    updated, after = modules(result)
    require(updated[:-1] == blocks[:-1] and after == (known - old) | new, "Unexpected trust delta")
    return result


def artifact(path):
    with zipfile.ZipFile(path) as z:
        require(len(set(z.namelist())) == len(z.namelist()), "Duplicate artifact entries")
        result = json.loads(z.read("build-result.json"))
        require(result["stage"] == "prelinked" and result["prelink_skipped"] is False
                and result["source_storage_linked"] and result["usb_cdc_transport_linked"]
                and result["source_commit"] == LOCK["unixnu"]["commit"] and result["profile"] == LOCK["os_profile"]
                and json.loads(z.read("xnu-inputs.json"))["commit"] == LOCK["xnu_commit"], "Kernel input mismatch")
        kernel = z.read("kernel/kernel.macho")
        verify_image(kernel, "prelinked", json.loads(z.read("kernel/kernel.json")))
        require(sha(kernel) == result["sha256"] and len(kernel) == result["bytes"], "Kernel bindings mismatch")
        inner, = (struct.unpack_from("<Q", c, 16)[0] for tag, c in commands(kernel) if tag == 0x80000035
                  and c[struct.unpack_from("<I", c, 24)[0]:].split(b"\0")[0] == b"com.apple.kernel")
        uid, = (str(uuid.UUID(bytes=c[8:24])).upper() for tag, c in commands(kernel, inner) if tag == 0x1b)
        wifi = z.read("wifi/unixnu-wpa_supplicant")
        require(b"RECONNECT\0" in wifi and
                sha(wifi) == json.loads(z.read("wifi/wpa_supplicant-report.json"))["binary_sha256"],
                "Wi-Fi report or reconnect support mismatch")
        service = json.loads(z.read("components/macos27-services.json"))
    bindings = {"kernel_sha256": result["sha256"], "kernel_uuid": uid, "supplicant_sha256": sha(wifi)}
    return kernel, wifi, service, inner, bindings


def check_build_inputs(manifest, service, report, metal):
    """Require both jobs to have consumed the same staged board tree."""
    source = manifest["source_sha256"]
    require(source == service.get("board_source_sha256") == report.get("board_source_sha256"),
            "Kernel and Metal must come from this source archive")
    require(all(service.get(k) == manifest["aks"][k] for k in
                ("aks_generated_sha256", "aks_keybag_header_sha256", "aks_source_sha256", "aks_revision"))
            and service.get("aks_ec_source_sha256") == manifest["files"]["package/Tb710fuAksEC.c"],
            "Generated AKS source mismatch")
    require(report["driver_rev"] == manifest["native_metal"] and
            report["driver_patches"] == manifest["driver_patches"] and
            report["sensor_path"] == SENSOR_PATH and report["sensor_sha256"] == SENSOR_SHA256 and
            report["publish"] and report["addon_sha256"] == sha(metal), "Metal build inputs mismatch")
    incoming = Addon.addon(metal)
    require(SENSOR_PATH in incoming and sha(incoming[SENSOR_PATH][1]) == SENSOR_SHA256,
            "Missing sensor registry in Metal output")
    embedded = json.loads(incoming["GPUBundles/NativeAdrenoMetal.bundle/Contents/Resources/gpu-build.json"][1])
    require(all(embedded[k] == report[k] for k in ("driver_rev", "driver_patches",
                "unsigned_executable_sha256")), "Metal bundle source mismatch")


def linked_callbacks(kernel, inner, callbacks):
    """Read __TEXT_EXEC call sites, as in the R15 offline binding check."""
    sections = [None]
    for tag, c in commands(kernel, inner):
        if tag == 0x19:
            for i in range(struct.unpack_from("<I", c, 64)[0]):
                name, seg, addr, size, offset = struct.unpack_from("<16s16sQQI", c, 72 + 80*i)
                sections.append((name.rstrip(b"\0"), seg.rstrip(b"\0"), addr, size, offset))
    text, = (i for i, s in enumerate(sections) if s and s[:2] == (b"__text", b"__TEXT_EXEC"))
    _, _, start, size, offset = sections[text]
    require(offset + size <= len(kernel), "Truncated kernel text")
    table, = (c for tag, c in commands(kernel, inner) if tag == 2)
    symbols, count, strings, length = struct.unpack_from("<4I", table, 8)
    require(strings + length <= len(kernel) and symbols + count*16 <= len(kernel), "Truncated symbols")
    names, targets = {}, {}
    for i in range(count):
        idx, kind, section, desc, address = struct.unpack_from("<IBBHQ", kernel, symbols + 16*i)
        if idx >= length or kind & 0xee != 0x0e or section != text or not start <= address < start + size:
            continue
        pos = strings + idx
        name = kernel[pos:kernel.index(b"\0", pos, strings + length)].decode("utf-8", "replace")
        names[address] = name
        if name in callbacks and kind & 1 and not desc & 0x80:
            targets[address] = name
    require(set(targets.values()) == callbacks, "Missing strong linked board callback")
    ordered = sorted(names)
    sites = {name: set() for name in callbacks}
    for i, (op,) in enumerate(struct.iter_unpack("<I", memoryview(kernel)[offset:offset+size])):
        if op >> 26 not in (0b100101, 0b000101):
            continue
        at = start + i*4
        destination = at + 4 * (((op & 0x3ffffff) ^ 0x2000000) - 0x2000000)
        if destination in targets and at >= ordered[0]:
            sites[targets[destination]].add(names[ordered[bisect.bisect_right(ordered, at)-1]])
    require(all(sites.values()), "Board callback has no direct code references")
    return {k: sorted(v) for k, v in sorted(sites.items())}


def check_reference_provider(kernel, service, inner):
    """An archive receipt alone does not prove the linked fileset contains the provider."""
    require("Tb710fuAksEC.o" in service["objects_sha256"] and
            service.get("aks_ec_source_sha256") == sha((ROOT / "package/Tb710fuAksEC.c").read_bytes()) and
            service.get("aks_ec_provider_symbols"), "Missing current AKS EC build inputs")
    calls = linked_callbacks(kernel, inner, {"_tb710fu_aks_ec", "_native_aks_keybag_load_slots",
                            "_tb710fu_aks_data_ready", "_native_aks_keybag_write_slot",
                            "_nwk_nw_cfg80211_take_resume_power", "_nw_wifi_resume_channel"})
    require("_tb710fu_aks_data_ready" in calls["_native_aks_keybag_load_slots"] and
            "_native_boot_watchdog_policy_apply" in calls["_tb710fu_aks_data_ready"] and
            "_nwk_nw_mainline_run" in calls["_nwk_nw_cfg80211_take_resume_power"],
            "Data load or wake callbacks not connected")
    return calls


def components(before, cache, receipt, wifi, bindings, metal, report, helper, work):
    require(sha(before) == receipt["gpuaddon_sha256"] and sha(cache) == receipt["trustcache_sha256"],
            "Baseline addon or trust cache differs from receipt")
    previous = receipt["components"]
    old = Addon.addon(before)
    launch = plistlib.loads(old[LAUNCH][1])
    require(launch["Label"] == "org.unixnu.wifi.supplicant" and
            launch["ProgramArguments"][0] == "/private/var/ngpu/" + WIFI_PATH, "Wrong Wi-Fi launch path")
    combined = compose_preserved_addon(before, wifi, metal, bindings, report)
    entries = Addon.addon(combined)
    signed = {}
    for name, path in (("wifi", WIFI_PATH), ("metal", METAL_PATH)):
        prior, _ = signinfo(old[path][1])
        current, page = signinfo(entries[path][1])
        require(prior == previous[name] and current["identifier"] == prior["identifier"],
                f"{name} executable identity mismatch")
        if name == "wifi":
            require(page == 4096, "Wi-Fi signature page size")
        else:
            require(current["cdhash"] == report["cdhash"], "Metal CDHash mismatch")
        signed[name] = current
    updated = update_trust(cache, previous, signed, helper, work)
    return {ADDON: combined, TRUST: updated}, previous | signed


def fat_files(image):
    def run(cmd, name):
        return subprocess.check_output([cmd, "-i", image, name])
    names = [p for p in subprocess.check_output(["mdir", "-b", "-s", "-i", image, "::/"]).decode().splitlines()
             if not p.endswith("/")]
    require(len(set(names)) == len(names) and {KERNEL, ADDON, TRUST} <= set(names), "Payload FAT directory")
    return {p: run("mtype", p) for p in names}


def write_fat(image, before, kernel, parts, work):
    packed = bytearray(lzma.compress(kernel, format=lzma.FORMAT_ALONE, preset=4))
    struct.pack_into("<Q", packed, 5, len(kernel))
    replacements = {KERNEL: packed, **parts}
    require(set(replacements) == {KERNEL, ADDON, TRUST}, "Unexpected replacement set")
    size = image.stat().st_size
    for path, content in replacements.items():
        tmp = work / Path(path).name
        tmp.write_bytes(content)
        subprocess.run(["mcopy", "-o", "-i", image, tmp, path], check=True)
    # Keep the R15 free-cluster cleanup on the working copy only.
    data = bytearray(image.read_bytes())
    geo = geometry(data)
    require(geo["mountable"] and geo["kind"] == "FAT32" and geo["fats"] == 2 and
            size == len(data) == geo["total_sectors"] * geo["bytes_per_sector"], "FAT geometry")
    start = geo["reserved"] * geo["bytes_per_sector"]
    span = geo["fat_size"] * geo["bytes_per_sector"]
    require(data[start:start+span] == data[start+span:start+2*span], "FAT copies differ")
    step = geo["cluster_bytes"]
    for k in range(geo["clusters"]):
        if not struct.unpack_from("<I", data, start + (k+2)*4)[0] & 0x0fffffff:
            offset = start + span*2 + k*step
            data[offset:offset+step] = bytes(step)
    image.write_bytes(data)
    after = fat_files(image)
    require(after == before | replacements and lzma.decompress(after[KERNEL], format=lzma.FORMAT_ALONE) == kernel,
            "FAT readback mismatch")
    return {"fat_sha256": sha(data), "fat_files": {p: sha(b) for p, b in after.items()},
            "changed_fat_files": sorted(p for p in after if before[p] != after[p]),
            "addon_entries": len(Addon.addon(after[ADDON])), "trust_modules": len(modules(after[TRUST])[0]),
            "sensor_sha256": sha(Addon.addon(after[ADDON])[SENSOR_PATH][1])}


def stage(args, work):
    base = json.loads(args.baseline_receipt.read_bytes())
    vendor = args.baseline_vendor_boot.read_bytes()
    require(base["avb_verified"] and sha(vendor) == base["vendor_boot_b_sha256"] and
            struct.unpack_from("<8sII", vendor) == (b"VNDRBOOT", 4, 4096), "Signed baseline mismatch")
    size, = struct.unpack_from("<I", vendor, 24)
    image = work / "payload.fat"
    image.write_bytes(vendor[4096:4096+size])
    del vendor
    before = fat_files(image)
    kernel, wifi, service, inner, bindings = artifact(args.kernel_artifact)
    bindings["direct_calls"] = check_reference_provider(kernel, service, inner)
    manifest = json.loads(args.source_manifest.read_bytes())
    metal = args.metal_addon.read_bytes()
    report = json.loads(args.metal_report.read_bytes())
    check_build_inputs(manifest, service, report, metal)
    parts, signed = components(before[ADDON], before[TRUST], base, wifi, bindings, metal, report,
                               args.trust_helper, work)
    result = write_fat(image, before, kernel, parts, work)
    result.update(components=signed, **bindings, board_source_sha256=manifest["source_sha256"],
                  aks_generated_sha256=service["aks_generated_sha256"], aks_ec_linked=True,
                  gpuaddon_sha256=sha(parts[ADDON]), trustcache_sha256=sha(parts[TRUST]),
                  baseline_vendor_boot_sha256=base["vendor_boot_b_sha256"], avb_verified=False,
                  hardware_verified=False)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    output = args.output_dir / "payload.fat"
    output.write_bytes(image.read_bytes())
    require(sha(output.read_bytes()) == result["fat_sha256"], "Staged FAT copy mismatch")
    (args.output_dir / "payload.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("Offline FAT verified. Signing and device validation remain outstanding.", bindings["kernel_uuid"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("baseline-receipt", "baseline-vendor-boot", "kernel-artifact", "source-manifest",
                 "metal-addon", "metal-report", "trust-helper", "output-dir"):
        parser.add_argument("--" + flag, type=Path, required=True)
    with tempfile.TemporaryDirectory(prefix="tb710fu-fat-") as tmp:
        stage(parser.parse_args(), Path(tmp))


if __name__ == "__main__":
    main()
