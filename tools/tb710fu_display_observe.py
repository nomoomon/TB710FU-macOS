"""T38/T79. Run once in the logged-in desktop with python3 tools/tb710fu_display_observe.py.

Only the current session's CoreGraphics list is visible. An absent mode in
this list does not establish that the system cannot publish it. Registry
entries are reported separately, without inferring a CG-to-IOKit mapping.
An unrecognized sole main display is reported outside the identified panels.
Service matches and attached children are separate observations. A successful
profiler line count does not confirm that it listed the panel.
"""
import ctypes as c
import json
import subprocess
import sys
import time


U, P, Index = c.c_uint32, c.c_void_p, c.c_long


def framework(name):
    return c.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def constant(lib, name):
    return P.in_dll(lib, name)


def name_matches(display):
    # Use the system AppKit bridge. Only the comparison result leaves it.
    script = """
ObjC.import("AppKit")
function run(argv) {
    var screens = $.NSScreen.screens
    for (var i = 0; i < screens.count; i++) {
        var screen = screens.objectAtIndex(i)
        var n = screen.deviceDescription.objectForKey($("NSScreenNumber"))
        if (Number(ObjC.unwrap(n)) === Number(argv[0]))
            return ObjC.unwrap(screen.localizedName) === "TB710FU" ? "1" : "0"
    }
    return "unknown"
}
"""
    try:
        result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script, str(display)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return {b"1": True, b"0": False}.get(result.stdout.strip())


def target(panel, recognized):
    current = panel["current"]
    def matches(mode):
        return mode["is_2x"] and tuple(mode["pt"]) in ((1280, 800), (800, 1280))
    result = {"current": matches(current) if current else None}
    for field in ("default", "including_duplicates"):
        modes = panel[field]
        result[field] = None if modes is None else any(map(matches, modes))
    available = panel["including_duplicates"]
    if not current or available is None:
        result["selection"] = "unavailable"
        return result
    w, h = current["pt"]
    size = (1280, 800) if w >= h else (800, 1280)
    oriented = [m for m in available if matches(m) and tuple(m["pt"]) == size]
    result["same_refresh"] = current["hz"] > 0 and any(m["hz"] == current["hz"] for m in oriented)
    if not result["including_duplicates"]:
        reason = "absent_in_client_list"
    elif not panel["main"]:
        reason = "not_main"
    elif not recognized:
        reason = "identity_unconfirmed"
    elif not oriented:
        reason = "orientation_mismatch"
    elif not result["same_refresh"]:
        reason = "refresh_unavailable" if current["hz"] <= 0 else "refresh_mismatch"
    else:
        reason = "eligible"
    result["selection"] = reason
    return result


def modes(cg, cf, release):
    active = bind(cg, "CGGetActiveDisplayList", c.c_int, U, c.POINTER(U), c.POINTER(U))
    count = U()
    if active(0, None, c.byref(count)):
        return {"error": "active_count"}
    displays = (U * count.value)()
    if active(len(displays), displays, c.byref(count)):
        return {"error": "active_list"}
    main = bind(cg, "CGMainDisplayID", U)()
    builtin = bind(cg, "CGDisplayIsBuiltin", U, U)
    vendor = bind(cg, "CGDisplayVendorNumber", U, U)
    model = bind(cg, "CGDisplayModelNumber", U, U)
    current = bind(cg, "CGDisplayCopyDisplayMode", P, U)
    copy = bind(cg, "CGDisplayCopyAllDisplayModes", P, U, P)
    length = bind(cf, "CFArrayGetCount", Index, P)
    item = bind(cf, "CFArrayGetValueAtIndex", P, P, Index)
    dimensions = [bind(cg, "CGDisplayModeGet" + field, c.c_size_t, P)
                  for field in ("Width", "Height", "PixelWidth", "PixelHeight")]
    hz = bind(cg, "CGDisplayModeGetRefreshRate", c.c_double, P)

    def describe(mode):
        w, h, pw, ph = (get(mode) for get in dimensions)
        return {"pt": [w, h], "px": [pw, ph], "hz": hz(mode),
                "is_2x": w > 0 and h > 0 and (pw, ph) == (2*w, 2*h)}

    key = constant(cg, "kCGDisplayShowDuplicateLowResolutionModes")
    yes = constant(cf, "kCFBooleanTrue")
    create = bind(cf, "CFDictionaryCreate", P, P, c.POINTER(P), c.POINTER(P), Index, P, P)
    options = create(None, c.byref(key), c.byref(yes), 1, None, None)
    if not options:
        return {"error": "mode_options"}
    result = {"active_count": count.value, "panels": []}
    try:
        for display in displays[:count.value]:
            v, m, internal = vendor(display), model(display), bool(builtin(display))
            panel = {"main": display == main, "builtin": internal, "vendor": v, "model": m}
            candidate = display == main and (v, m) == (0x30ae, 1)
            panel["tb710fu_name_matches"] = name_matches(display) if candidate else None
            recognized = internal or (v, m) == (0x30ae, 0x710f) or panel["tb710fu_name_matches"] is True
            if recognized:
                result["panels"].append(panel)
            elif count.value == 1 and display == main:
                result["unconfirmed_sole_main"] = panel
            elif candidate:
                result["unconfirmed_main"] = panel
            else:
                continue
            cur = current(display)
            panel["current"] = describe(cur) if cur else None
            if cur:
                release(cur)
            for name, opts in (("default", None), ("including_duplicates", options)):
                array = copy(display, opts)
                if not array:
                    panel[name] = None
                    continue
                try:
                    panel[name] = [describe(item(array, i)) for i in range(length(array))]
                finally:
                    release(array)
            panel["target_1280x800_2x"] = target(panel, recognized)
    finally:
        release(options)
    return result


def registry(io, cf, release):
    matching = bind(io, "IOServiceMatching", P, c.c_char_p)
    services = bind(io, "IOServiceGetMatchingServices", c.c_int, U, P, c.POINTER(U))
    advance = bind(io, "IOIteratorNext", U, U)
    drop = bind(io, "IOObjectRelease", c.c_int, U)
    entry_id = bind(io, "IORegistryEntryGetRegistryEntryID", c.c_int, U, c.POINTER(c.c_uint64))
    parent = bind(io, "IORegistryEntryGetParentEntry", c.c_int, U, c.c_char_p, c.POINTER(U))
    children = bind(io, "IORegistryEntryGetChildIterator", c.c_int, U, c.c_char_p, c.POINTER(U))
    conforms = bind(io, "IOObjectConformsTo", U, U, c.c_char_p)
    prop = bind(io, "IORegistryEntryCreateCFProperty", P, U, P, P, U)
    string = bind(cf, "CFStringCreateWithCString", P, P, c.c_char_p, U)
    type_id = bind(cf, "CFGetTypeID", c.c_ulong, P)
    number_type = bind(cf, "CFNumberGetTypeID", c.c_ulong)()
    number = bind(cf, "CFNumberGetValue", c.c_ubyte, P, Index, P)

    def identity(entry):
        value = c.c_uint64()
        return None if entry_id(entry, c.byref(value)) else value.value

    def numeric(entry, field):
        key = string(None, field, 0x08000100)  # kCFStringEncodingUTF8
        if not key:
            return None
        value = prop(entry, key, None, 0)
        release(key)
        if value:
            try:
                n = c.c_int64()
                if type_id(value) == number_type and number(value, 4, c.byref(n)):  # kCFNumberSInt64Type
                    return n.value
            finally:
                release(value)
        return None

    def describe(node, parent_id):
        return {"id": identity(node), "parent": parent_id,
                "vendor": numeric(node, b"DisplayVendorID"), "product": numeric(node, b"DisplayProductID")}

    def attached_displays(node, parent_id, *, connection=False):
        # A passive AppleDisplay is attached below an IODisplayConnect on
        # 26C5035r. Neither has to appear in the registered services list.
        # Only follow that one extra level, never arbitrary registry subtrees.
        classes = ("IODisplay",) if connection else ("IODisplayConnect", "IODisplay")
        iterator = U()
        if children(node, b"IOService", c.byref(iterator)):
            return None
        found = []
        try:
            while (child := advance(iterator.value)):
                try:
                    for cls in classes:
                        if conforms(child, cls.encode()):
                            entry = dict(describe(child, parent_id), conforms_to=cls)
                            if cls == "IODisplayConnect":
                                entry["display_children"] = attached_displays(child, entry["id"], connection=True)
                            found.append(entry)
                            break
                finally:
                    drop(child)
        finally:
            drop(iterator.value)
        return found

    result = {}
    carriers = ("NativeLegacyDisplay", "IOMobileFramebuffer")
    for name in (*carriers, "IODisplayConnect", "IODisplay"):
        match, iterator = matching(name.encode()), U()
        if not match or services(0, match, c.byref(iterator)):
            result[name] = None
            continue
        result[name] = []
        try:
            while (node := advance(iterator.value)):
                try:
                    owner, parent_id = U(), None
                    if not parent(node, b"IOService", c.byref(owner)):
                        parent_id = identity(owner.value)
                        drop(owner.value)
                    info = describe(node, parent_id)
                    if name in carriers:
                        info["display_children"] = attached_displays(node, info["id"])
                    result[name].append(info)
                finally:
                    drop(node)
        finally:
            drop(iterator.value)
    return result


def profiler_counts():
    # The mini report goes directly to wc. No report text is parsed, stored
    # or returned by this tool. Keep a failed query distinct from zero lines.
    query = counter = None
    statuses = {"query": "not_started", "count": "not_started"}
    output = None
    timed_out = False
    try:
        deadline = time.monotonic() + 15
        query = subprocess.Popen(["/usr/sbin/system_profiler", "-detailLevel", "mini", "SPDisplaysDataType"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        counter = subprocess.Popen(["/usr/bin/wc", "-l"], stdin=query.stdout,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        query.stdout.close()
        output, _ = counter.communicate(timeout=max(0, deadline - time.monotonic()))
        query.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError:
        pass
    finally:
        for key, proc in (("count", counter), ("query", query)):
            if proc is not None:
                code = proc.poll()
                if code is None:
                    statuses[key] = "timeout" if timed_out else "failed"
                    proc.kill()
                else:
                    statuses[key] = "success" if code == 0 else "failed"
        for proc in (counter, query):
            if proc is not None:
                proc.wait()
                proc.stdout.close()
    if statuses["count"] == "success" and (not output or not output.strip().isdigit()):
        statuses["count"] = "failed"
    success = not timed_out and all(value == "success" for value in statuses.values())
    return dict(statuses, ok=success, lines=int(output) if success else None)


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("Run in the macOS desktop session.")
    foundation = framework("CoreFoundation")
    free = bind(foundation, "CFRelease", None, P)
    print(json.dumps({"core_graphics": modes(framework("CoreGraphics"), foundation, free),
                      "registry": registry(framework("IOKit"), foundation, free),
                      "SPDisplaysDataType_mini": profiler_counts()}, allow_nan=False))
