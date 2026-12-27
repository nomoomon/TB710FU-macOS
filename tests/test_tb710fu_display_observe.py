"""Offline framework fixtures. No connection to a display or registry."""
import ctypes as c
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


PATH = Path(__file__).resolve().parents[1] / "tools/tb710fu_display_observe.py"
spec = importlib.util.spec_from_file_location("display_observe", PATH)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def output(ref, value):
    ref._obj.value = value
    return 0


def fake_bind(lib, name, result, *args):
    return lib[name]  # only the explicitly listed calls are available


class DisplayObserve(unittest.TestCase):
    @patch.object(tool, "bind", fake_bind)
    @patch.object(tool, "constant", lambda lib, name: c.c_void_p(lib[name]))
    @patch.object(tool, "name_matches", return_value=None)
    def test_modes(self, name):
        low = (1280, 800, 1280, 800, 144)
        high = (1280, 800, 2560, 1600, 120)
        rotated = (800, 1280, 1600, 2560, 60)
        partial = (1280, 800, 2560, 800, 120)

        ids = [8, 9]

        def active(n, displays, count):
            if n:
                displays[:] = ids
            return output(count, len(ids))

        def modes(display, options):
            self.assertEqual(display, 9)
            return [low, high, rotated, partial] if options else [low]

        cg = {"CGGetActiveDisplayList": active, "CGMainDisplayID": lambda: 8,
              "CGDisplayIsBuiltin": lambda d: 0, "CGDisplayVendorNumber": lambda d: 0x30ae,
              "CGDisplayModelNumber": lambda d: 0x710f if d == 9 else 0,
              "CGDisplayCopyDisplayMode": lambda d: low, "CGDisplayCopyAllDisplayModes": modes,
              "kCGDisplayShowDuplicateLowResolutionModes": 101}
        for i, key in enumerate(("Width", "Height", "PixelWidth", "PixelHeight", "RefreshRate")):
            cg["CGDisplayModeGet" + key] = lambda mode, index=i: mode[index]
        cf = {"CFArrayGetCount": len, "CFArrayGetValueAtIndex": lambda a, i: a[i],
              "kCFBooleanTrue": 102, "CFDictionaryCreate": lambda *args: 103}
        released = []
        data = tool.modes(cg, cf, released.append)
        self.assertEqual(data["active_count"], 2)
        self.assertNotIn("unconfirmed_sole_main", data)
        panel, = data["panels"]
        self.assertFalse(panel["main"] or panel["current"]["is_2x"])
        self.assertEqual(panel["default"], [panel["current"]])
        self.assertEqual([m["hz"] for m in panel["including_duplicates"] if m["is_2x"]], [120, 60])
        self.assertEqual(len(released), 4)

        ids[:] = [9]
        cg["CGDisplayModelNumber"] = lambda d: 0x0001
        self.assertEqual(tool.modes(cg, cf, released.append), {"active_count": 1, "panels": []})
        cg["CGMainDisplayID"] = lambda: 9
        unknown = tool.modes(cg, cf, released.append)
        self.assertEqual(unknown["panels"], [])
        self.assertEqual(unknown["unconfirmed_sole_main"]["target_1280x800_2x"]["selection"], "identity_unconfirmed")
        ids[:] = [8, 9]
        name.return_value = False
        self.assertIn("unconfirmed_main", tool.modes(cg, cf, released.append))
        name.return_value = True
        matched, = tool.modes(cg, cf, released.append)["panels"]
        name.assert_called_with(9)
        self.assertEqual(matched["target_1280x800_2x"], dict(current=False, default=False,
                         including_duplicates=True, same_refresh=False, selection="refresh_mismatch"))
        cg["CGDisplayCopyDisplayMode"] = lambda d: high
        report = tool.modes(cg, cf, released.append)["panels"][0]["target_1280x800_2x"]
        self.assertTrue(report["current"] and report["same_refresh"])
        self.assertEqual(report["selection"], "eligible")
        name.return_value = None
        ids[:] = [9]
        cg["CGDisplayIsBuiltin"] = lambda d: 1
        self.assertNotIn("unconfirmed_sole_main", tool.modes(cg, cf, released.append))
        cg["CGDisplayCopyAllDisplayModes"] = lambda *args: None
        self.assertIsNone(tool.modes(cg, cf, released.append)["panels"][0]["default"])

    @patch.object(tool.subprocess, "run")
    def test_appkit_number_and_name(self, run):
        for raw, expected in ((b"1\n", True), (b"0\n", False), (b"PRIVATE", None)):
            run.return_value.stdout = raw
            self.assertIs(tool.name_matches(14), expected)
        command = run.call_args.args[0]
        self.assertEqual(command[-1], "14")
        self.assertIn("NSScreenNumber", command[-2])
        self.assertIn('ObjC.unwrap(screen.localizedName) === "TB710FU"', command[-2])
        run.side_effect = OSError
        self.assertIsNone(tool.name_matches(14))

    def test_report_separates_publication_and_client_filter(self):
        low = dict(pt=[1280, 800], is_2x=False, hz=60)
        rotated = dict(pt=[800, 1280], is_2x=True, hz=60)
        panel = dict(main=True, current=low, default=[low], including_duplicates=[low])
        self.assertEqual(tool.target(panel, True)["selection"], "absent_in_client_list")
        panel["including_duplicates"].append(rotated)
        self.assertEqual(tool.target(panel, True)["selection"], "orientation_mismatch")
        panel["current"] = rotated
        self.assertEqual(tool.target(panel, True)["selection"], "eligible")
        panel["current"] = dict(rotated, hz=0)
        self.assertEqual(tool.target(panel, True)["selection"], "refresh_unavailable")
        panel["including_duplicates"] = None
        self.assertEqual(tool.target(panel, True)["selection"], "unavailable")

    @patch.object(tool, "bind", fake_bind)
    def test_registry_allowlist(self):
        props = {b"DisplayVendorID": 0x30ae, b"DisplayProductID": 0x710f}
        classes = {b"NativeLegacyDisplay": 1, b"IODisplayConnect": 2, b"IODisplay": 3,
                   b"IOMobileFramebuffer": 4}
        entries = {1: iter([11, 0]), 2: iter([0]), 3: iter([0]), 4: iter([0]),
                   5: iter([12, 13, 14, 0]), 6: iter([15, 16, 0])}
        dropped = []
        io = {"IOServiceMatching": classes.__getitem__,
              "IOServiceGetMatchingServices": lambda p, match, ref: output(ref, match),
              "IOIteratorNext": lambda it: next(entries[it]), "IOObjectRelease": dropped.append,
              "IORegistryEntryGetRegistryEntryID": lambda node, ref: output(ref, node + 2**32),
              "IORegistryEntryGetParentEntry": lambda node, plane, ref: output(ref, node-1),
              "IORegistryEntryGetChildIterator": lambda node, plane, ref: output(ref, {11: 5, 12: 6}[node]),
              "IOObjectConformsTo": lambda node, cls: (node in (12, 16) and cls == b"IODisplayConnect") or
                                                     (node in (14, 15) and cls == b"IODisplay"),
              "IORegistryEntryCreateCFProperty": lambda n, key, *_: props[key] if n in (12, 15) else None}
        cf = {"CFStringCreateWithCString": lambda _, key, enc: key, "CFGetTypeID": lambda v: 2,
              "CFNumberGetTypeID": lambda: 2,
              "CFNumberGetValue": lambda value, kind, ref: not output(ref, value)}
        result = tool.registry(io, cf, lambda v: None)
        self.assertEqual(result["IODisplayConnect"], [])
        display, plain = result["NativeLegacyDisplay"][0]["display_children"]
        self.assertEqual(display["conforms_to"], "IODisplayConnect")
        self.assertEqual(plain["conforms_to"], "IODisplay")
        self.assertEqual(plain["id"], 2**32 + 14)
        self.assertEqual(display["parent"], result["NativeLegacyDisplay"][0]["id"])
        self.assertEqual(display["product"], 0x710f)
        panel, = display["display_children"]
        self.assertEqual(panel, {"id": 2**32 + 15, "parent": display["id"],
                                 "vendor": 0x30ae, "product": 0x710f, "conforms_to": "IODisplay"})
        self.assertIsNone(result["NativeLegacyDisplay"][0]["vendor"])
        self.assertEqual(result["IODisplay"], [])
        self.assertCountEqual(dropped, [1, 2, 3, 4, 5, 6, 11, 12, 10, 13, 14, 15, 16])

    @patch.object(tool.subprocess, "Popen")
    def test_profiler_count_only(self, popen):
        query, counter = Mock(), Mock()
        popen.side_effect = [query, counter] * 4
        query.poll.return_value = counter.poll.return_value = 0
        counter.communicate.return_value = (b"    0\n", None)
        both = {"query": "success", "count": "success"}
        self.assertEqual(tool.profiler_counts(), dict(both, ok=True, lines=0))
        self.assertEqual(popen.call_args_list[0].args[0][1:], ["-detailLevel", "mini", "SPDisplaysDataType"])
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/wc", "-l"])
        self.assertIs(popen.call_args.kwargs["stdin"], query.stdout)
        query.stdout.read.assert_not_called()
        counter.communicate.return_value = (b"  12\n", None)
        self.assertEqual(tool.profiler_counts(), dict(both, ok=True, lines=12))
        query.poll.return_value = 1
        self.assertEqual(tool.profiler_counts(), dict(both, query="failed", ok=False, lines=None))
        query.poll.return_value = 0
        counter.poll.return_value = 1
        self.assertEqual(tool.profiler_counts(), dict(both, count="failed", ok=False, lines=None))

    @patch.object(tool.subprocess, "Popen")
    def test_profiler_timeout(self, popen):
        query, counter = Mock(), Mock()
        popen.side_effect = [query, counter]
        query.poll.return_value = counter.poll.return_value = None
        counter.communicate.side_effect = tool.subprocess.TimeoutExpired("wc", 15)
        self.assertEqual(tool.profiler_counts(), dict(query="timeout", count="timeout", ok=False, lines=None))
        self.assertLessEqual(counter.communicate.call_args.kwargs["timeout"], 15)
        for child in (query, counter):
            child.kill.assert_called_once()
            child.wait.assert_called_once()
        query.stdout.read.assert_not_called()

    @patch.object(tool.subprocess, "Popen")
    def test_profiler_launch_failure(self, popen):
        query = Mock()
        query.poll.return_value = None
        popen.side_effect = [OSError(), query, OSError()]
        self.assertEqual(tool.profiler_counts(), dict(query="not_started", count="not_started", ok=False, lines=None))
        self.assertEqual(tool.profiler_counts(), dict(query="failed", count="not_started", ok=False, lines=None))
        query.kill.assert_called_once()
        query.wait.assert_called_once()
        query.stdout.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
