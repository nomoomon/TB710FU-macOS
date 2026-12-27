"""Offline board tests. Supply the pinned AppleKeyStoreState checkout to run C++."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
STAGE = runpy.run_path(str(ROOT / "scripts/build-tb710fu-macos27-services.py"))["stage_aks"]
FIXTURES = ROOT / "tests/aks_keybag"
SOURCE = "TB710FU_AKS_KEYBAG_SOURCE"


class KeybagBuild(unittest.TestCase):
    def test_default_uses_original_component(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {SOURCE: ""}):
            path, flags, report = STAGE(ROOT, Path(tmp), "legacy", "gitlink")
            self.assertEqual(path.read_text(), "legacy")
            self.assertEqual(flags, [])
            self.assertEqual(report, {"aks_revision": "gitlink"})
            self.assertFalse((Path(tmp) / "keybag").exists())

    def test_mismatch_stops_before_staging(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {SOURCE: tmp}):
            path = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                STAGE(ROOT, path, "legacy", "gitlink")
            (path / "NativeKeyStoreCrypto.h").write_text("different revision")
            with self.assertRaisesRegex(SystemExit, "differs from UniXNU/AppleKeyStoreState"):
                STAGE(ROOT, path, "legacy", "gitlink")
            self.assertFalse((path / "keybag").exists())

    @unittest.skipUnless(os.getenv(SOURCE), "set TB710FU_AKS_KEYBAG_SOURCE for offline host integration")
    def test_staged_grace_dispatch(self):
        """Inspect the actual staged TU without invoking a compiler or a device."""
        with tempfile.TemporaryDirectory() as tmp:
            src, flags, report = STAGE(ROOT, Path(tmp), "legacy", "gitlink")
            code = src.read_text(encoding="utf-8")
            self.assertEqual(report["aks_generated_sha256"], hashlib.sha256(src.read_bytes()).hexdigest())
            header = (src.parent / "NativeKeyStoreKeybag.h").read_bytes()
            self.assertEqual(report["aks_keybag_header_sha256"], hashlib.sha256(header).hexdigest())
            self.assertIn(b"constexpr uint8_t kWrapVersion = 2u;", header)
            self.assertIn(b"mapVersion1Class(rawClass, idx)", header)
            self.assertIn(b"static const uint8_t zeros[kSlotSize] = {};", header)
            self.assertNotIn(b"uint8_t raw[kSlotSize];", header)
            self.assertEqual(re.findall(r"\bKeybagEngine\b(?!::)", code), ["KeybagEngine"])
            self.assertEqual(re.findall(r"\bgKeybag\b(?!\.)", code), ["gKeybag"])
            self.assertIn("unixnu::aks_keybag::KeybagEngine gKeybag;", code)
        self.assertNotIn("TB710FU_AKS_GRACE_HOST_TEST", " ".join(flags))
        self.assertNotIn('#include "Tb710fuAksGrace', code)
        self.assertNotIn("#pragma once", code)
        self.assertNotIn("weak_import", code)
        self.assertIn('extern "C" size_t native_aks_encode_config(uint8_t *out, size_t capacity, '
                      'const uint8_t *groupUuid, const uint8_t *userUuid) {', code)
        self.assertIn('entrySize("gp", seconds)', code)
        self.assertIn('putIntEntry(w, "gp", seconds);', code)
        self.assertIn("native_aks_keybag_lock();\n"
                      "        before = tb710fu_aks_grace::notificationStateLocked();\n"
                      "        error = tb710fu_aks_grace::settleLocked(limit);\n"
                      "        tb710fu_aks_grace::noteChangesLocked(before);", code)
        self.assertIn("target->messageClients(message, &handle, sizeof(handle));", code)
        self.assertIn("thread_call_enter_delayed_with_leeway(timer, nullptr, ticks, 0, THREAD_CALL_CONTINUOUS)", code)
        self.assertIn("mach_continuous_time()", code)
        self.assertIn("authorizedDeviceCaller(request.session)", code)
        self.assertIn("sameSession(owner, request.session)", code)
        self.assertIn("inline bool eligibleDeviceBag() {", code)
        self.assertIn("!guard.error && gKeybag.isInitialized() && !gKeybag.isCorrupted() &&\n"
                      "           (gKeybag.hasPasscode() || softLockBagLocked())", code)
        self.assertIn("if (deviceLocked() && !hasPasscode) return kAksNotPermitted;", code)
        self.assertIn("request.kind == CredentialKind::AcmContext && request.credential.data && request.credential.len", code)
        self.assertIn("role = authority::Role::AcmConfig;", code)
        self.assertIn("if (!process || !cs_valid(process) || !csproc_get_platform_binary(process))", code)
        self.assertIn("kIOClientPrivilegeConsoleSession", code)
        self.assertIn("sameSession(audit, out.session)", code)
        self.assertIn("tb710fu_aks_grace_write(issued.session.uid, request.seconds, stillCurrent, &issued)", code)
        self.assertIn("tb710fu_aks_grace_read(before.uid, &saved)", code)
        dispatch = code.split("class AppleKeyStoreUserClient final", 1)[1].split("native_aks_call(selector,", 1)[0]
        for selector, immediate in (("kSelLockDevice", "false"), ("kSelLockDeviceNow", "true")):
            self.assertIn(f"case {selector}:\n            rc = tb710fu_aks_grace::screenLock(args, {immediate});", dispatch)
        self.assertIn("tb710fu_aks_grace::wakeLocked(wake)", dispatch)
        self.assertIn("tb710fu_aks_grace::softWake(args, hasPasscode)", dispatch)
        self.assertIn("if (!tb710fu_aks_grace::emptyWake(args))", dispatch)
        self.assertLess(dispatch.index("tb710fu_aks_login::prepare(args, snap, cb, prep)"),
                        dispatch.index("gKeybag.unlockWithPrepared(prep, cb)"))
        self.assertLess(dispatch.index("gKeybag.unlockWithPrepared(prep, cb)"),
                        dispatch.index("if (rc == kIOReturnSuccess) tb710fu_aks_grace::didUnlockLocked(true)"))
        setter, getter = dispatch.split("case 30: {", 1)[1].split("case kSelGetConfiguration: {", 1)
        self.assertIn("tb710fu_aks_grace::setConfiguration(backend, *args)", setter)
        self.assertIn("tb710fu_aks_grace::effectiveSeconds(backend, seconds)", getter)
        self.assertIn("encodeGraceConfig(der, sizeof der, gp, up, seconds)", getter)
        self.assertEqual(code.count("native_aks_call(selector, (int32_t)rc);"), 1)

    @unittest.skipUnless(os.getenv(SOURCE), "set TB710FU_AKS_KEYBAG_SOURCE for offline host integration")
    def test_pinned_grace(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _, flags, _ = STAGE(ROOT, work, "legacy", "gitlink")
            command = [*shlex.split(os.environ.get("CXX", "c++")),
                       *shlex.split(os.environ.get("CXXFLAGS", "")), "-std=c++17", "-UNDEBUG",
                       *flags, "-I", str(ROOT / "package")]
            for name in ("grace_test.cpp", "grace_config_test.cpp"):
                with self.subTest(source=name):
                    binary = work / (Path(name).stem + (".exe" if os.name == "nt" else ""))
                    subprocess.run([*command, str(FIXTURES / name), "-o", str(binary)], cwd=work, check=True)
                    subprocess.run([str(binary)], cwd=work, check=True)

    @unittest.skipUnless(os.getenv(SOURCE), "set TB710FU_AKS_KEYBAG_SOURCE for offline host integration")
    def test_pinned_slot_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _, flags, _ = STAGE(ROOT, work, "legacy", "gitlink")
            (work / "slot.cpp").write_text(r"""
#include <assert.h>
#include "NativeKeyStoreKeybag.h"
using namespace unixnu::aks_keybag;
static KeybagEngine engine;
static const uint8_t *written;
static bool succeed;
int main() {
    KeybagCallbacks cb = {};
    cb.writeSlot = [](void *, uint32_t index, const uint8_t *slot) {
        const auto base = reinterpret_cast<uintptr_t>(&engine);
        const auto addr = reinterpret_cast<uintptr_t>(slot);
        assert(addr >= base && addr - base <= sizeof(engine) - kSlotSize);
        assert(index == 0 && slot[0] != 0);
        written = slot;
        return succeed;
    };
    assert(engine.loadFromSlots(nullptr, nullptr, cb) == kStatusSuccess);
    uint8_t tag[kVerifierBytes] = {1};
    for (int i = 0; i < 2; ++i) {
        written = nullptr;
        succeed = i != 0;
        assert(engine.enrollOwnershipTag(tag, cb) == (succeed ? kStatusSuccess : kStatusError));
        assert(written);
        for (size_t j = 0; j < kSlotSize; ++j) assert(written[j] == 0);
    }
}
""")
            binary = work / ("slot.exe" if os.name == "nt" else "slot")
            subprocess.run([*shlex.split(os.environ.get("CXX", "c++")),
                            *shlex.split(os.environ.get("CXXFLAGS", "")), "-std=c++17", "-O1",
                            "-UNDEBUG", *flags, "slot.cpp", "-o", str(binary)], cwd=work, check=True)
            subprocess.run([str(binary)], cwd=work, check=True)

    def build_board(self, work):
        src, flags, report = STAGE(ROOT, work, "legacy", "gitlink")
        lock = json.loads((ROOT / "manifests/applekeystore-state.lock.json").read_text())
        self.assertEqual(report["aks_revision"], lock["commit"])
        self.assertEqual(report["aks_generated_sha256"], hashlib.sha256(src.read_bytes()).hexdigest())
        self.assertNotIn("weak_import", src.read_text())
        self.assertIn("native_aks_call(selector, (int32_t)rc);", src.read_text())
        helper = (src.parent / "NativeKeyStoreKeybagFile.h").read_bytes()
        self.assertEqual(report["aks_file_helper_sha256"], hashlib.sha256(helper).hexdigest())
        self.assertIn(b"static const uint8_t zeros[", helper)
        test = "test_keybag_crypto.py"
        data = (Path(os.environ[SOURCE]) / test).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), lock["tests"][test])
        (work / test).write_bytes(data)
        runpy.run_path(str(work / test))["write_iokit_stubs"](work)
        # Match the real IOKit input descriptor without changing the
        # pinned fixture generator or shifting its aggregate fields.
        client = work / "IOKit/IOUserClient.h"
        stub = client.read_text()
        field = "uint32_t structureInputSize = 0;"
        self.assertEqual(stub.count(field), 1)
        client.write_text(stub.replace(field, field + "\n    IOMemoryDescriptor *structureInputDescriptor = nullptr;"))

        # Exercise the actual notification path through a minimal IOKit receiver.
        service = work / "IOKit/IOService.h"
        header = service.read_text()
        descriptor = """    IOReturn prepare() { return kIOReturnSuccess; }
    IOReturn complete() { return kIOReturnSuccess; }"""
        self.assertEqual(header.count(descriptor), 1)
        header = header.replace(descriptor, """    unsigned prepared = 0, completed = 0;
    IOReturn prepare() { ++prepared; return kIOReturnSuccess; }
    IOReturn complete() { ++completed; return kIOReturnSuccess; }
    size_t readBytes(size_t offset, void *out, size_t n) {
        if (length > sizeof bytes || offset > length || n > length - offset) return 0;
        for (size_t i = 0; i < n; ++i) static_cast<uint8_t *>(out)[i] = bytes[offset + i];
        return n;
    }""")
        release = "void release() { delete this; }"
        self.assertEqual(header.count(release), 1)
        header = header.replace(release, "unsigned refs = 1; void retain() { ++refs; } "
                                "void release() { assert(refs); if (!--refs) delete this; }")
        anchor = "void registerService() {}"
        self.assertEqual(header.count(anchor), 1)
        service.write_text(header.replace(anchor, anchor + """
    IOReturn messageClients(uint32_t type, void *argument, size_t length) {
        return fixture::recordMessage(type, argument, length);
    }"""))

        # Link the upstream selector suite to our real board callbacks. Use
        # its generated C++ assertions, without its alternate callback file.
        integration = next(ast.literal_eval(call.args[0]) for call in ast.walk(ast.parse(data))
                           if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                           and call.func.attr == "write_text" and isinstance(call.func.value, ast.BinOp)
                           and call.func.value.right.value == "test_integration.cpp")
        integration = integration.replace(
            "int main() {", "int upstream_integration() {\n"
            "    assert(perUserNotFoundEnabled());\n"
            "    assert(softScreenLockEnabled());")
        self.assertEqual(integration.count("delete dev;"), 1)
        integration = integration.replace("delete dev;", "dev->stop(nullptr); delete dev;")
        (work / "integration.cpp").write_text(integration)
        if os.name == "nt":
            (work / "sys").mkdir(exist_ok=True)
            (work / "sys/errno.h").write_text("#include <errno.h>\n")
            (work / "sys/uio.h").write_text('#include "kernel_fixture.h"\n')
        for header in ("IOKit/IOLib.h", "IOKit/IODeviceTreeSupport.h", "IOKit/IORegistryEntry.h",
                       "pexpert/pexpert.h", "kern/clock.h", "kern/locks.h", "sys/random.h",
                       "libkern/copyio.h", "sys/mount.h", "sys/vnode.h", "sys/vnode_if.h"):
            path = work / header
            path.parent.mkdir(exist_ok=True)
            path.write_text('#include "kernel_fixture.h"\n')
        binary = work / ("board-test.exe" if os.name == "nt" else "board-test")
        # Optional host provider for the same dispatcher, independent of the
        # kernel SDK. Use the local OpenSSL development installation only.
        ec = []
        if root := os.environ.get("TB710FU_AKS_TEST_OPENSSL_ROOT"):
            ec = ["-DTB710FU_AKS_EC=1", "-I", str(Path(root) / "include"),
                  str(FIXTURES / "host_ec.cpp"), "-L", str(Path(root) / "lib"),
                  "-llibcrypto" if os.name == "nt" else "-lcrypto"]
        command = [*shlex.split(os.environ.get("CXX", "c++")),
                   *shlex.split(os.environ.get("CXXFLAGS", "")), "-std=c++17", "-O1", "-pthread", "-UNDEBUG",
                   "-DKERNEL=1", "-DTB710FU_AKS_GRACE_HOST_TEST=1", *flags,
                   "-I", str(FIXTURES), "-I", str(work),
                   "-include", "kernel_fixture.h", "integration.cpp", str(FIXTURES / "board_test.cpp"),
                   str(ROOT / "package/Tb710fuKeybag.cpp"), str(ROOT / "package/AppleKeyStoreHooks.cpp"),
                   *ec, "-o", str(binary)]
        subprocess.run(command, cwd=work, check=True)

        return binary

    @unittest.skipUnless(os.getenv(SOURCE), "set TB710FU_AKS_KEYBAG_SOURCE for offline host integration")
    def test_pinned_board_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            binary = self.build_board(work)

            def run(mode, **kw):
                return subprocess.run([str(binary), mode], cwd=work, check=True, **kw)

            for mode in ("absent", "disabled", "aks-off", "nodev", "ram", "wrong-parent", "readonly", "oom",
                         "wrong-device", "unsafe-mode", "truncated", "short-read", "corrupt",
                         "write-failure", "fresh", "grace-dispatch", "grace-soft"):
                with self.subTest(mode=mode):
                    run(mode)
            # Only synthetic slots travel over the pipe to a fresh process.
            slots = run("save", stdout=subprocess.PIPE).stdout
            self.assertEqual(len(slots), 8192)
            run("reload", input=slots)
            run("auth-counters", input=slots)
            saved = run("login-save", stdout=subprocess.PIPE).stdout
            self.assertGreater(len(saved), len(slots))
            run("login-reload", input=saved)
            user = run("user-save", stdout=subprocess.PIPE).stdout
            # Device slots, unbound registration, UUID, two user envelopes and a device v2 envelope.
            extra = 2 * (4 + 1024) if os.environ.get("TB710FU_AKS_TEST_OPENSSL_ROOT") else 0
            self.assertEqual(len(user), 8192 + 24 + 16 + 3 * 64 + extra)
            run("user-reload", input=user)
            run("user-fresh-write-failure")
            fresh = run("user-fresh", stdout=subprocess.PIPE).stdout
            self.assertEqual(len(fresh), 8192 + 48 + 64)
            run("user-fresh-reload", input=fresh)


if __name__ == "__main__":
    unittest.main()
