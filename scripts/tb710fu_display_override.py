# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Generate the TB710FU built-in display's macOS 27 scaled mode override."""

import argparse
import json
from pathlib import Path
import plistlib
import stat
import struct


# macOS 27 uses a built-in vendor number and an ASCII A + decimal product
# in the IOAV OSNumber. See onepluspad-2pro-macos @ 8ba1bacd, display/dpu/
# board-header.py. The panel's separate LEN EDID and touch UUID stay intact.
BUILTIN_VENDOR = 0x610
BUILTIN_PRODUCT = 0x710F
IOAV_BUILTIN_PRODUCT = int.from_bytes(f"A{BUILTIN_PRODUCT}".encode("ascii"), "little")


def display_override(cg_vendor: int, cg_model: int) -> tuple[str, bytes]:
    """Return the Data-relative path and plist for the panel's observed CG IDs.

    Supply CGDisplayVendorNumber and CGDisplayModelNumber from the same built-in
    display. Its EDID and IOAV IDs can differ from the IDs used by WindowServer.
    """
    path = ("Library/Displays/Contents/Resources/Overrides/"
            f"DisplayVendorID-{cg_vendor:x}/DisplayProductID-{cg_model:x}")
    # macOS 27 format as used by onepluspad-2pro-macos c5dee36f,
    # tools/build-support/desktop.py:140-152. Each row is a 2x backing canvas.
    return path, plistlib.dumps({
        "DisplayVendorID": cg_vendor,
        "DisplayProductID": cg_model,
        "IOGFlags": 4,
        "scale-resolutions": [
            struct.pack(">II", 3200, 2000),
            struct.pack(">II", 2560, 1600),
        ],
    })


def stage_override(observation: dict, data_root: Path, stage_root: Path) -> Path:
    """Use the CG identity reported by an already running kernel."""
    panel, = (p for p in observation["core_graphics"]["panels"] if p["builtin"])
    return stage_panel(panel["vendor"], panel["model"], data_root, stage_root)


def stage_panel(vendor: int, product: int, data_root: Path, stage_root: Path) -> Path:
    """Stage a Data overlay for the selected panel without switching modes.

    data_root is the mounted or extracted Data filesystem. Keep other keys
    and all existing scale entries in their original order on upgrade.
    """
    if not data_root.is_dir() or data_root.resolve() == stage_root.resolve():
        raise ValueError("supply the existing Data directory and a distinct staging directory")
    relative, payload = display_override(vendor, product)
    source = data_root / relative
    destination = stage_root / relative
    mode = 0o644
    if source.exists():
        original = source.read_bytes()
        mode = stat.S_IMODE(source.stat().st_mode)
        current = plistlib.loads(original)
        target = plistlib.loads(payload)
        for field in ("DisplayVendorID", "DisplayProductID"):
            current.setdefault(field, target[field])
        current["IOGFlags"] = current.get("IOGFlags", 0) | target["IOGFlags"]
        scales = current.setdefault("scale-resolutions", [])
        for item in target["scale-resolutions"]:
            if item not in scales:
                scales.append(item)
        fmt = plistlib.FMT_BINARY if original.startswith(b"bplist") else plistlib.FMT_XML
        payload = plistlib.dumps(current, fmt=fmt, sort_keys=False)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as output:
        output.write(payload)
    destination.chmod(mode)
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument("--observation", type=Path,
                          help="JSON from tools/tb710fu_display_observe.py on the updated system")
    identity.add_argument("--builtin", action="store_true",
                          help="stage the matching TB710FU override before the new kernel's first boot")
    parser.add_argument("--data-root", required=True, type=Path, help="existing Data volume, read only")
    parser.add_argument("--stage-root", required=True, type=Path, help="output overlay directory")
    args = parser.parse_args(argv)
    if args.builtin:
        print(stage_panel(BUILTIN_VENDOR, BUILTIN_PRODUCT, args.data_root, args.stage_root))
    else:
        print(stage_override(json.loads(args.observation.read_bytes()), args.data_root, args.stage_root))


if __name__ == "__main__":
    main()
