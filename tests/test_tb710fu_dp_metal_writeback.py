"""Replay the T16 NativeMetal guards and atomic A2D suffix without a macOS SDK."""

import ast
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/native-metal/0059-tb710fu-dp-mirror-writeback.patch"
SOURCE = "\n".join(s[1:] for s in PATCH.read_text(encoding="utf-8").splitlines()
                   if s.startswith("+") and not s.startswith("+++"))

HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
enum { NM_V2_OK = 0, NM_LAYOUT_UBWC_4 = 4, NM_FMT_BGRA8_UNORM = 1,
       NM_FMT_BGRA8_UNORM_SRGB = 2, kCFNumberSInt64Type = 3 };
static uint32_t attached = 37;
static int error, step, fail, destroyed;
static size_t length = sizeof(int);
static int sysctlbyname(const char *name, uint32_t *v, size_t *n, void *, size_t) {
    assert(!strcmp(name, "hw.tb710fu_dp_mirror_dpmr"));
    *v = attached; *n = length; return error;
}
struct Range { unsigned iosurfaceId; uint64_t cpuBaseAddr, relOffset, byteExtent; };
struct NmV2ResourceInfo { unsigned token_id, token_generation, token_kind, token_flags, gpu_va; };
struct NMV2IoSurfaceRoot {
    bool _isUbwc4 = true, _ubwcAnchorSurface = true;
    unsigned _gpuAccessMask = 3, _ubwcAnchorSurfaceId = 10, _iosurfaceId = 20;
    unsigned _width = 3200, _height = 2000;
};
struct NMV2Texture {
    NMV2IoSurfaceRoot *_iosurfaceRoot;
    Range _dpLinearRange{10, 4096, 0, 25600000}, _physRange{20, 33554432, 0, 26000000};
    unsigned _dpLinearStride = 12800, _iosurface = 10, _layout = NM_LAYOUT_UBWC_4;
    bool _gpuReadOnly = false, _isImmutableGpuRo = false;
    struct { unsigned usage = 0, width = 3200, height = 2000; } _desc{};
    NmV2ResourceInfo _res{51, 7, 2, 9, 1234};
    unsigned _nmPixelFormat = NM_FMT_BGRA8_UNORM;
};
using CFTypeRef = const int64_t *;
using CFNumberRef = CFTypeRef;
static int64_t tag = 20;
#define CFSTR(x) x
static unsigned IOSurfaceGetID(unsigned id) { return id; }
static unsigned planes, planeStride, stride = 12800;
static unsigned IOSurfaceGetPlaneCount(unsigned) { return planes; }
static unsigned IOSurfaceGetBytesPerRowOfPlane(unsigned, unsigned) { return planeStride; }
static unsigned IOSurfaceGetBytesPerRow(unsigned) { return stride; }
static bool nm_v2_u64_ranges_overlap(uint64_t a, uint64_t n, uint64_t b, uint64_t m) {
    return a < b + m && b < a + n;
}
static unsigned IOSurfaceGetAllocSize(unsigned) { return 25600000; }
static CFTypeRef IOSurfaceCopyValue(unsigned, const char *) { return tag ? &tag : nullptr; }
static int CFGetTypeID(CFTypeRef) { return 1; }
static int CFNumberGetTypeID() { return 1; }
static bool CFNumberGetValue(CFNumberRef r, int, int64_t *v) { *v = *r; return true; }
static void CFRelease(CFTypeRef) {}
static bool nm_v2_is_strict_ro_texture_usage(unsigned u) { return u == 1; }
static bool nm_v2_phys_ranges_may_overlap(Range a, Range b) { return a.cpuBaseAddr == b.cpuBaseAddr; }
struct NmV2Device {};
struct NmV2CommandBatch { unsigned ops; };
static NmV2CommandBatch scratch;
static int next() { return ++step == fail; }
static int nm_v2_batch_create(NmV2Device *, NmV2CommandBatch **out) {
    if (next()) return 1;
    scratch.ops = 0; *out = &scratch; return 0;
}
static int nm_v2_batch_barrier(NmV2CommandBatch *b, unsigned flush, unsigned invalidate) {
    assert(b == &scratch && flush == 1 && invalidate == 1);
    b->ops = b->ops * 10 + 1; return next();
}
static int nm_v2_batch_blit_copy_texture(NmV2CommandBatch *b,
    unsigned s, unsigned sg, unsigned sk, unsigned sf, unsigned d, unsigned dg,
    unsigned dk, unsigned df, unsigned w, unsigned h) {
    assert(b == &scratch && s == 51 && sg == 7 && sk == 2 && sf == 9);
    assert(d == 23 && dg == 11 && dk == 4 && df == 5 && w == 3200 && h == 2000);
    b->ops = b->ops * 10 + 2; return next();
}
static int nm_v2_batch_merge_dp_mirror_from(NmV2Device *, NmV2CommandBatch *b,
                                             NmV2CommandBatch *suffix, uint32_t session) {
    assert(session == 37);
    assert(b != &scratch && suffix == &scratch && suffix->ops == 121);
    if (next()) return 1;
    b->ops = b->ops * 1000 + suffix->ops; return 0;
}
static void nm_v2_batch_destroy(NmV2CommandBatch *b) { assert(b == &scratch); ++destroyed; }
@GUARDS@
@RESOLVE@
int main() {
    uint32_t session = nm_v2_dp_mirror_session();
    assert(session == 37);
    attached = 0; assert(!nm_v2_dp_mirror_session());
    attached = 38; error = 1; assert(!nm_v2_dp_mirror_session());
    error = 0; length = 1; assert(!nm_v2_dp_mirror_session());
    length = sizeof(int); assert(nm_v2_dp_mirror_session() != session);
    NMV2IoSurfaceRoot root;
    NMV2Texture base{&root};
    assert(nm_v2_dp_mirror_pair(&base));
    planes = 1; planeStride = 12800; stride = 0; assert(nm_v2_dp_mirror_pair(&base));
    planeStride = 0; assert(!nm_v2_dp_mirror_pair(&base));
    stride = 12800; assert(nm_v2_dp_mirror_pair(&base));
    tag = 0; assert(!nm_v2_dp_mirror_pair(&base));
    tag = 21; assert(!nm_v2_dp_mirror_pair(&base)); tag = 20;
    root._gpuAccessMask = 1; assert(!nm_v2_dp_mirror_pair(&base)); root._gpuAccessMask = 3;
    root._ubwcAnchorSurface = false; assert(!nm_v2_dp_mirror_pair(&base)); root._ubwcAnchorSurface = true;
#define REJECT(field, val) { auto t = base; t.field = val; assert(!nm_v2_dp_mirror_pair(&t)); }
    REJECT(_gpuReadOnly, true)
    REJECT(_isImmutableGpuRo, true)
    REJECT(_desc.usage, 1)
    REJECT(_layout, 0)
    REJECT(_dpLinearStride, 12736)
    REJECT(_dpLinearRange.byteExtent, 25599999)
    REJECT(_dpLinearRange.cpuBaseAddr, 33554432)
    REJECT(_dpLinearRange.iosurfaceId, 20)
    REJECT(_desc.width, 3199)
    REJECT(_res.token_id, 0)
    NmV2Device dev;
    const NmV2ResourceInfo dst{23, 11, 4, 5, 4321};
    for (fail = 0; fail <= 5; ++fail) {
        step = destroyed = 0;
        NmV2CommandBatch batch{9};
        bool ok = nm_v2_dp_mirror_resolve(&dev, &batch, base._res, dst, 3200, 2000, session);
        assert(ok == (fail == 0) && batch.ops == (ok ? 9121u : 9u));
        assert(step == (ok ? 5 : fail) && destroyed == (fail != 1));
    }
}
"""


class MetalMirrorTest(unittest.TestCase):
    def test_rust_receipt(self):
        """Exercise the patched planner, real append_from and DPMR encoder with a fake transport."""
        rustc = shlex.split(os.environ.get("RUSTC", "rustc"))
        if not shutil.which(rustc[0]):
            self.skipTest("optional Rust host compiler unavailable")
        paths = ("rust/metal-plan/src/batch_builder.rs", "rust/backend-xnu-adreno/src/lib.rs",
                 "rust/native-metal-v2-ffi/src/lib.rs")
        build = ast.parse((ROOT / "scripts/build-tb710fu-native-metal-v2.py").read_text(encoding="utf-8"))
        stack = ast.literal_eval(next(n.value for n in build.body if isinstance(n, ast.Assign)
                                      and getattr(n.targets[0], "id", "") == "DEVICE_NATIVE_METAL_PATCHES"))

        def part(text, start, stop):
            pos = text.index(start)
            return text[pos:text.index(stop, pos + len(start))]

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in paths:
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                # A Windows checkout may use CRLF. Reproduce the LF inputs from
                # the locked tree only in the scratch copy used by git apply.
                source = (ROOT / "external/NativeMetal" / name).read_bytes()
                (work / name).write_bytes(source.replace(b"\r\n", b"\n"))
            for name in stack:
                patch = ROOT / name
                body = patch.read_text(encoding="utf-8")
                if any("--- a/" + path in body for path in paths):
                    subprocess.run(["git", "apply", "--no-index", *("--include=" + p for p in paths),
                                    str(patch)], cwd=work, check=True,
                                   env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(work.parent)))
                if patch == PATCH:
                    break
            plan, backend, ffi = ((work / name).read_text(encoding="utf-8") for name in paths)
            fragments = {
                "ENUM": part(plan, "#[derive(Debug, Clone, Copy)]\nenum PlannedOp {", "/// Per-command-buffer arena plan"),
                "ARENA": part(plan, "#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]\nstruct ArenaRange {",
                              "/// Appends `items`"),
                "ARENAS": part(plan, "#[derive(Debug, Default)]\nstruct PlanArenas {",
                               "/// One recorded encoder command."),
                "PLAN": part(plan, "#[derive(Debug)]\npub struct CommandPlan {", "/// Optional stage-hint bits"),
                "METHODS": part(plan, "    pub fn append_dp_mirror_from", "    /// Execute a multi-op draw-bundle"),
                "BACKEND": part(backend, "    pub fn note_dp_mirror", "    fn send_scanout_link"),
                "FFI": part(ffi, 'pub extern "C" fn nm_v2_batch_merge_dp_mirror_from', "#[unsafe(no_mangle)]"),
                "EXTRACT": part(ffi, "let mut dp_receipts: Vec<_> = taken_plan.dp_mirror_tail()", "let oq_scratch ="),
                "FILTER": part(ffi, "if !dp_receipts.is_empty() {", "#[cfg("),
                "EMIT": part(ffi, "for (i, &(src, dst, session)) in dp_receipts.iter().enumerate() {",
                             "d.drain_pending_destroys"),
            }
            code = Path(__file__).with_name("tb710fu_dp_metal_receipt.rs.in").read_text(encoding="utf-8")
            for key, value in fragments.items():
                code = code.replace("@" + key + "@", value)
            src = work / "receipt.rs"
            src.write_text(code, encoding="utf-8")
            exe = work / "receipt.exe"
            subprocess.run([*rustc, "--edition=2024", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_producer_hooks(self):
        self.assertIn(str(PATCH.relative_to(ROOT).as_posix()),
                      (ROOT / "scripts/build-tb710fu-native-metal-v2.py").read_text(encoding="utf-8"))
        self.assertEqual(SOURCE.count("_flushDpMirrorWrites];"), 4)
        self.assertEqual(SOURCE.count("_trackDpMirrorWriteLocked:a]"), 2)
        self.assertIn("while (base->_parentTexture)", SOURCE)
        self.assertIn("!wantRo && root->_ubwcAnchorSurfaceId == surfId", SOURCE)
        self.assertIn("candidate->_gpuAccessMask & 2u", SOURCE)
        self.assertIn("dst.stride_bytes == bpr", SOURCE)
        self.assertLess(SOURCE.index("nm_v2_batch_has_write_to("), SOURCE.index("nm_v2_dp_mirror_resolve(st->"))
        self.assertIn("_curBatchDirectAccesses.push_back({range, dst, YES})", SOURCE)
        self.assertNotIn("[self _recordCommandAccesses:", SOURCE)
        self.assertLess(SOURCE.index("_curBatchDirectAccesses.reserve"), SOURCE.index("nm_v2_dp_mirror_resolve(st->"))
        self.assertIn("view_root_mirror.read()", SOURCE)
        self.assertIn("taken_plan.dp_mirror_tail()", SOURCE)
        self.assertIn("writable(src) && writable(dst)", SOURCE)
        self.assertEqual(SOURCE.count("dp_receipts.clear()"), 2)
        self.assertIn("g.backend.note_dp_mirror(src, dst, fence.value, session)", SOURCE)
        self.assertIn("handle: dst, bytes: 20, reserved: 0", SOURCE)
        self.assertIn("text[16..20].copy_from_slice(&session.to_le_bytes())", SOURCE)

    def test_final_write_and_submit_model(self):
        # Independently model the Rust plan's ordering contract. Each segment
        # has its own plan. A normal write lease alone never marks a resolve.
        def receipt(ops, *, merge=True, submit=True, nop=False, fence=91, writes=(1, 2)):
            roots = {"view": 1, "comp": 1, "anchor": 2, "alias": 2}
            producer = False
            proof = None
            for op in ops:
                if op in roots:
                    producer = roots[op] == 1
                    proof = None
                elif op == "resolve" and producer and merge:
                    proof, producer = 37, False
                elif op == "split":
                    proof, producer = None, False
                elif op == "coalesce":
                    producer = False
            if not (submit and not nop and proof and 0 < fence <= 0xffffffff and set(writes) == {1, 2}):
                return None
            return struct.pack("<4sQII", b"DPMR", 0x123456789, fence, proof)

        frame = ["view", "resolve", "signal"]
        expected = bytes.fromhex("44504d52 8967452301000000 5b000000 25000000")
        self.assertEqual(receipt(frame), expected)
        self.assertEqual(receipt(frame + ["coalesce", "comp", "resolve"]), expected)
        for ops in (["declare", "resolve"], ["comp", "alias", "resolve"],
                    ["comp", "anchor"], frame + ["alias"], frame + ["coalesce", "view"],
                    frame + ["split", "resolve"], ["comp", "split", "resolve"]):
            self.assertIsNone(receipt(ops), ops)
        for kwargs in (dict(merge=False), dict(submit=False), dict(nop=True), dict(fence=0),
                       dict(fence=1 << 32), dict(writes=(1,)), dict(writes=(2,))):
            self.assertIsNone(receipt(frame, **kwargs), kwargs)

    def test_guard_and_resolve(self):
        guards = SOURCE[SOURCE.index("static uint32_t nm_v2_dp_mirror_session"):
                        SOURCE.index("static bool nm_v2_dp_mirror_target")]
        resolve = SOURCE[SOURCE.index("static bool nm_v2_dp_mirror_resolve"):
                         SOURCE.index("- (void)_flushDpMirrorWrites {")]
        cpp = HARNESS.replace("@GUARDS@", guards).replace("@RESOLVE@", resolve)
        self.run_cpp(cpp)

    def test_desktop_redraw(self):
        app = ROOT / "tools/tb710fu-touch-suite/OPDTouchControl"
        bridge = (app / "OPDHidBridge.mm").read_text(encoding="utf-8")
        swift = (app / "OPDLiquidGlassUI.swift").read_text(encoding="utf-8")
        start = bridge.index("- (void)pollKernelModeAndPrefsLight {")
        poll = bridge[bridge.index("{", start) + 1:bridge.index("[self updateOrientationTimer]", start)]
        self.assertIn('sysctlbyname("hw.tb710fu_dp_mirror_dpmr"', poll)
        redraw = swift.split("store.bridge.onMirrorRedraw = ", 1)[1].split("telemetry.onMenuBar", 1)[0]
        for guard in ("item.isVisible", "!button.isHiddenOrHasHiddenAncestor", "button.window?.isVisible"):
            self.assertLess(redraw.index(guard), redraw.index("button.needsDisplay = true"))
        self.assertEqual(redraw.count("needsDisplay = true"), 1)
        self.run_cpp(r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
static bool unlocked, visible;
static unsigned reads, redraws, sessionId;
static int rc;
static size_t length = sizeof(uint32_t);
static bool isSessionOnConsole() { return unlocked; }
static int sysctlbyname(const char *, uint32_t *session, size_t *n, void *, size_t) {
    ++reads; *session = sessionId; *n = length; return rc;
}
static bool redraw() { if (visible) ++redraws; return visible; }
struct Bridge { bool (*onMirrorRedraw)(); };
static Bridge self{};
static uint32_t _redrawnMirrorSession;
static void poll() {
@POLL@
}
int main() {
    unlocked = true; poll(); assert(!reads);
    self.onMirrorRedraw = redraw;
    unlocked = false; sessionId = 3; poll(); assert(!reads);
    unlocked = true; poll(); assert(reads == 1 && !_redrawnMirrorSession);
    visible = true;
    rc = -1; poll(); rc = 0; length = 1; poll(); assert(!redraws);
    length = sizeof(uint32_t); poll(); assert(redraws == 1 && _redrawnMirrorSession == 3);
    // The session ID stays the same on ordinary frame submissions.
    for (int i = 0; i < 50; ++i) poll();
    assert(redraws == 1);
    sessionId = 5; poll(); poll(); assert(redraws == 2); // fast unplug/replug
    sessionId = 0; poll(); assert(redraws == 2 && !_redrawnMirrorSession);
    sessionId = 7; unlocked = false; poll(); assert(redraws == 2);
    unlocked = true; poll(); poll(); assert(redraws == 3);
}
""".replace("@POLL@", poll))

    @staticmethod
    def run_cpp(cpp):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "writeback.cpp"
            src.write_text(cpp, encoding="utf-8")
            exe = src.with_suffix(".exe")
            compiler = shlex.split(os.environ.get("CXX", "c++"))
            subprocess.run([*compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
