#!/usr/bin/env python3
"""Build TB710FU macOS 27 OS services archive (AppleKeyStoreState + board hooks).

Follows the pinned schema2 device archive pattern (build-tb710fu-source-storage):
verifies the pinned UniXNU gitlink for drivers/AppleKeyStoreState, compiles with
the macOS 27 ABI (arm64e-apple-ios27.0 + TARGET_OS_OSX=1), defers the IOKit
metaclass constructor, and invalidates the XNU link target when the archive changes.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile


AKS_CAPTURE_GUARD = ('#if defined(KERNEL) && !defined(NATIVE_AKS_HOST_TEST) && '
                     '!defined(TB710FU_AKS_GRACE_HOST_TEST) && TB710FU_AKS_KEYBAG\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def revision(path):
    top = Path(subprocess.check_output(
        ['git', '-C', str(path), 'rev-parse', '--show-toplevel'], text=True).strip()).resolve()
    if top != path.resolve():
        raise SystemExit(f'Initialize the pinned component before native build: {path}')
    return subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()


def helper(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def defer_constructor(obj, late, init):
    data = bytearray(obj.read_bytes())
    if struct.unpack_from('<I', data)[0] != 0xfeedfacf:
        raise SystemExit(f'{obj}: not a 64-bit Mach-O object')
    count = struct.unpack_from('<I', data, 16)[0]
    symtab, renamed, offset = None, 0, 32
    for _ in range(count):
        command, size = struct.unpack_from('<II', data, offset)
        if command == 0x19:
            sections = struct.unpack_from('<I', data, offset + 64)[0]
            for index in range(sections):
                section = offset + 72 + index * 80
                if data[section:section + 16].rstrip(b'\0') == b'__mod_init_func':
                    data[section:section + 16] = b'__mod_deferred\0\0'
                    flags = struct.unpack_from('<I', data, section + 64)[0]
                    struct.pack_into('<I', data, section + 64, flags & ~0xff)
                    renamed += 1
        elif command == 0x2:
            symtab = struct.unpack_from('<IIII', data, offset + 8)
        offset += size
    if not renamed:
        raise SystemExit(f'{obj}: expected eager metaclass constructor section missing')
    if symtab is None:
        raise SystemExit(f'{obj}: no symbol table')
    symoff, nsyms, stroff, _ = symtab
    external = 0
    for index in range(nsyms):
        entry = symoff + index * 16
        string, n_type = struct.unpack_from('<IB', data, entry)
        name = bytes(data[stroff + string:]).split(b'\0', 1)[0]
        if name == init.encode():
            struct.pack_into('<B', data, entry + 4, n_type | 0x01)
            external += 1
    if not external:
        raise SystemExit(f'{obj}: expected deferred constructor {init} missing from symbols')
    late.write_bytes(bytes(data))


AKS_NOTIFY_CASES = """        case 102:
            __atomic_store_n(&sNotifyStateArmed, 1u, __ATOMIC_RELEASE);
            args->scalarOutputCount = 0;
            rc = kIOReturnSuccess;
            break;
        case 103:
            if (args->scalarOutputCount < 1 || !args->scalarOutput) { rc = kIOReturnBadArgument; break; }
            args->scalarOutput[0] = __atomic_load_n(&sNotifyStateArmed, __ATOMIC_ACQUIRE);
            args->scalarOutputCount = 1;
            rc = kIOReturnSuccess;
            break;
"""


def adapt_fv_tokens(events, device):
    """macOS 26C5035r access-token ABI, only for the verified F08 keybag provider."""
    def change(before, after):
        nonlocal events
        if events.count(before) != 1:
            raise SystemExit(f'Unexpected AppleKeyStoreState FV anchor: {before[:60]}')
        events = events.replace(before, after, 1)

    # The decoder reads sr as an OCTET STRING into an eight-byte field, then
    # checks kt and f[27]. The original provider only describes verifiers.
    change('// DER SET matching macOS 27.3 _aks_fv_get_blob_state (selector 85) schema (13 keys).',
           '// macOS 26C5035r FV blob state (selector 85).')
    change('const uint8_t kid16[16], const uint8_t id16[16]) {',
           'const uint8_t kid16[16], const uint8_t id16[16], uint32_t kind, uint32_t flags) {')
    change('{"kt", 0}, {"f", 0}, {"kv", 1}, {"sr", 0},',
           '{"kt", kind}, {"f", flags}, {"kv", 1},')
    change('size_t total = octetEntrySize("kid", 16) + octetEntrySize("id", 16);',
           'const uint8_t sr[8] = {};\n'
           '    size_t total = octetEntrySize("kid", 16) + octetEntrySize("id", 16) + octetEntrySize("sr", sizeof sr);')
    change('putIntEntry(w, "kt", 0);', 'putIntEntry(w, "kt", kind);')
    change('putOctetEntry(w, "id", id16, 16);',
           'putOctetEntry(w, "id", id16, 16);\n    putOctetEntry(w, "sr", sr, sizeof sr);')
    change('size_t n = native_aks_encode_fv_blob_state(der, sizeof der, kid, id);',
           'uint32_t kind = 0, flags = 0;\n'
           '            rc = tb710fu_fv::state(args, kind, flags);\n'
           '            if (rc != kIOReturnSuccess) break;\n'
           '            size_t n = native_aks_encode_fv_blob_state(der, sizeof der, kid, id, kind, flags);')

    # Inline the adapter into the generated TU, so the existing receipt hash
    # also covers the board implementation. Keep the pinned submodule intact.
    adapter = (device / 'package/Tb710fuFvToken.h').read_text()
    cls = 'class AppleKeyStoreUserClient final : public IOUserClient {'
    change(cls, adapter + '\n' + cls)
    change('    IOReturn clientClose() override { terminate(); return kIOReturnSuccess; }',
           '    tb710fu_fv::Pending pendingFV{};\n'
           '    IOReturn clientClose() override { pendingFV.clear(); terminate(); return kIOReturnSuccess; }')
    # Requests without a DER envelope carry no binding provenance. Leave
    # those on the original path and never upgrade their ambiguous UXATs.
    start = events.index('        case kSelFvNewAccessToken: {')
    end = events.index('        case kSelFvNewVerifier: {', start)
    issue = events[start:end]
    anchor = '            uint8_t devKey[32];'
    change(issue, issue.replace(anchor,
           '            if (args->scalarInput[0] || args->scalarInput[1]) {\n'
           '                rc = pendingFV.issue(args, false); break;\n'
           '            }\n' + anchor, 1))
    start = events.index('        case kSelFvNewVerifier: {')
    end = events.index('        case kSelFvGetSize: {', start)
    verifier = events[start:end]
    change(verifier, verifier.replace('rc = writeOutput(args, der, sizeof der);',
                                      'rc = pendingFV.publishVerifier(args, der, sizeof der);', 1))
    change('if (subOp == kFvOpOwnersExist) {',
           'if (subOp == 3) { rc = pendingFV.issue(args, true); break; }\n'
           '            if (subOp == kFvOpOwnersExist) {')
    return events


def adapt_aks_grace(events, device):
    """Bind the board's grace policy only to the hash-verified f08daaac provider."""
    def change(before, after):
        nonlocal events
        if events.count(before) != 1:
            raise SystemExit(f'Unexpected AppleKeyStoreState grace anchor: {before[:72]}')
        events = events.replace(before, after, 1)

    # Include each board dependency in the generated translation unit so the
    # existing receipt covers the complete implementation, including policy.
    def board_header(name, dependency=None):
        path = device / 'package' / f'Tb710fuAksGrace{name}.h'
        code = path.read_text(encoding='utf-8').replace('#pragma once\n', '', 1)
        if dependency is not None:
            include = f'#include "Tb710fuAksGrace{dependency}.h"'
            if code.count(include) != 1:
                raise SystemExit(f'{path.name} must include {include}')
            code = code.replace(include, '', 1)
        return code + '\n'

    headers = board_header('') + board_header('Config', '') + board_header('Backend', 'Config')
    first = events.index('//   8, 32    aks_lock_device')
    last = events.index('//   14       aks_get_system', first)
    change(events[first:last],
           '//   8        aks_lock_device       authenticated device session grace for screen or keybag locks\n'
           '//   32       aks_lock_device_now   immediate, independent of configured grace\n'
           '//   9        aks_unlock_device     existing passcode check or authorized in-window wake\n'
           '//            The existing screen latch enforces expiry without a separate keybag passcode.\n')
    change('//   31       aks_get_configuration',
           '//   30       aks_set_configuration                 device grace configuration\n'
           '//   31       aks_get_configuration')
    change('bd, [uuuid], gp=0, cpg=0;', 'bd, [uuuid], gp, cpg=0;')
    anchor = 'struct KeybagLockGuard {\n    KeybagLockGuard() { native_aks_keybag_lock(); }'
    change(anchor, '} // namespace\n' + headers +
           'namespace tb710fu_aks_grace {\n'
           'static uint8_t notificationStateLocked();\n'
           'static void noteChangesLocked(uint8_t before);\n'
           'static bool deviceLocked();\n'
           'static IOReturn settleLocked(uint32_t limit = kNever);\n'
           'static bool lockingLocked();\n'
           '}\nnamespace {\n'
           'struct KeybagLockGuard {\n'
           '    IOReturn error;\n'
           '    uint8_t before;\n'
           '    explicit KeybagLockGuard(uint32_t limit = tb710fu_aks_grace::kNever) {\n'
           '        native_aks_keybag_lock();\n'
           '        before = tb710fu_aks_grace::notificationStateLocked();\n'
           '        error = tb710fu_aks_grace::settleLocked(limit);\n'
           '        tb710fu_aks_grace::noteChangesLocked(before);\n'
           '        before = tb710fu_aks_grace::notificationStateLocked();\n'
           '    }')
    change('    ~KeybagLockGuard() { native_aks_keybag_unlock(); }',
           '    ~KeybagLockGuard() {\n'
           '        tb710fu_aks_grace::noteChangesLocked(before);\n'
           '        native_aks_keybag_unlock();\n'
           '    }')
    # f08daaac can return the same status for an active wait and the failure
    # that started it. Only the engine's counter distinguishes those cases.
    declaration = 'extern "C" void native_aks_call(uint32_t selector, int32_t result);'
    change(declaration, declaration + '\nextern "C" void tb710fu_aks_record_failure(uint32_t operation);')
    # The board integration fixture also defines KERNEL, but has no live capture.
    capture_guard = AKS_CAPTURE_GUARD
    change(declaration, capture_guard +
           'extern "C" uint64_t tb710fu_aks_capture_begin(uint32_t selector, uint64_t *start_ticks);\n'
           'extern "C" void tb710fu_aks_capture_end(uint64_t epoch, uint64_t start_ticks, uint32_t selector, int32_t result);\n'
           '#endif\n' + declaration)
    dispatch = '        IOReturn rc = kAksUnsupported;\n        if (!args) rc = kAksError;'
    change(dispatch, capture_guard +
           '        uint64_t captureStart = 0;\n'
           '        const uint64_t captureEpoch = (selector == 12 || selector == 13) ? 0 :\n'
           '            tb710fu_aks_capture_begin(selector, &captureStart);\n'
           '#endif\n' + dispatch)
    completion = '        native_aks_call(selector, (int32_t)rc);'
    change(completion, capture_guard +
           '        if (captureEpoch != 0)\n'
           '            tb710fu_aks_capture_end(captureEpoch, captureStart, selector, (int32_t)rc);\n'
           '#endif\n' + completion)
    change('struct KeybagSnapshot {', '''// Both counter reads and the report run under the same KeybagLockGuard.
// Unsigned subtraction includes wraparound. Exclude successful resets to zero.
// Operation codes also cover kernel calls, independent of IOKit traffic.
static inline int32_t observeKeybagFailure(uint32_t operation, uint32_t before, int32_t result) {
    const uint32_t after = gKeybag.failedAttempts();
    if (result != 0 && static_cast<uint32_t>(after - before) == 1u)
        tb710fu_aks_record_failure(operation);
    return result;
}

struct KeybagSnapshot {''')
    for indent, operation, expression in (
            (4, 'kSelVerifyPassword', 'gKeybag.verifyWithPrepared(prep, cb)'),
            (4, 'kSelChangeSecret', 'gKeybag.commitPasscodeChange(oldPtr, newPrep, cb)'),
            (4, 'kSelChangeSecret', 'gKeybag.removePasscode(oldPrep, cb)'),
            (12, 'kSelVerifyPassword', 'gKeybag.verifyWithPrepared(prep, cb)')):
        guard = ' ' * indent + 'KeybagLockGuard guard;\n'
        statement = ' ' * indent + ('return {};' if indent == 4 else 'rc = static_cast<IOReturn>({});')
        observed = f'observeKeybagFailure({operation}, failuresBefore, {expression})'
        change(guard + statement.format(expression),
               guard + ' ' * indent + 'const uint32_t failuresBefore = gKeybag.failedAttempts();\n'
               + statement.format(observed))
    change('        registerService();\n        return true;\n    }',
           '        tb710fu_aks_grace::startNotifications(this);\n'
           '        registerService();\n        return true;\n    }\n'
           '    void stop(IOService *provider) override {\n'
           '        tb710fu_aks_grace::stopNotifications(this);\n'
           '        IOService::stop(provider);\n'
           '    }')
    cls = 'class AppleKeyStoreUserClient final : public IOUserClient {'
    login = (device / 'package/Tb710fuAksLogin.h').read_text(encoding='utf-8')
    change(cls, board_header('Dispatch', 'Backend') + login.replace('#pragma once\n', '', 1) + '\n' + cls)

    # OnePlus 8ba1bacd changeDeviceSecret: the trailing options scalar is
    # optional for an ordinary macOS password change. Keep the original
    # verifier, slot commit and all 12-scalar operations intact.
    change('        case kSelChangeSecret: {\n'
           '            if (!keybagModeEnabled()) break;\n'
           '            if (args->scalarInputCount != 12 || !args->scalarInput ||',
           '        case kSelChangeSecret: {\n'
           '            if (!keybagModeEnabled()) break;\n'
           '            const bool shortChange = args->scalarInputCount == 11;\n'
           '            if (shortChange && (!args->scalarInput || !args->scalarInput[4] ||\n'
           '                    !args->scalarInput[6] || args->scalarInput[10] || args->scalarOutputCount != 1)) {\n'
           '                rc = kIOReturnBadArgument; break;\n'
           '            }\n'
           '            if (shortChange && (!tb710fu_aks_login::permitted(args->scalarInput[0]) ||\n'
           '                    !snapshotKeybag().hasPasscode)) { rc = kAksNotPermitted; break; }\n'
           '            if ((!shortChange && args->scalarInputCount != 12) || !args->scalarInput ||')

    # Keep the existing keybag lock, unlock verification, and no-passcode soft lock.
    # All timed transitions run under that same mutex, including the timer callback.
    start = events.index('        case kSelLockDevice:\n        case kSelLockDeviceNow: {')
    end = events.index('        case kSelUnlockDevice: {', start)
    change(events[start:end],
           '        case kSelLockDevice:\n'
           '            rc = tb710fu_aks_grace::screenLock(args, false);\n'
           '            break;\n'
           '        case kSelLockDeviceNow:\n'
           '            rc = tb710fu_aks_grace::screenLock(args, true);\n'
           '            break;\n')
    # 26C5035r supplies a user address and length for login. An empty call
    # must still pass the separate wake checks, including the grace deadline.
    change('                    if (!pass || passLen == 0u) {',
           '                    const bool scalarPass = args->scalarInputCount >= 3 && args->scalarInput &&\n'
           '                                            args->scalarInput[2] != 0;\n'
           '                    if (!scalarPass && (!pass || passLen == 0u)) {')
    change('                        KeybagLockGuard guard;\n'
           '                        rc = gKeybag.isLocked() ? kAksNotPermitted : kIOReturnSuccess;',
           '                        if (!tb710fu_aks_grace::emptyWake(args)) { rc = kAksNotPermitted; break; }\n'
           '                        const auto wake = tb710fu_aks_grace::deviceRequest(args);\n'
           '                        KeybagLockGuard guard;\n'
           '                        rc = guard.error ? guard.error : tb710fu_aks_grace::wakeLocked(wake);')
    change('                    if (!unixnu::aks_keybag::KeybagEngine::derivePasscodeKey(\n'
           '                            cb, pass, passLen, snap.salt, snap.kdf, prep)) {',
           '                    tb710fu_aks_user::LoginBinding login;\n'
           '                    if (scalarPass) {\n'
           '                        login.capture(userStore.store, args->scalarInput[0]);\n'
           '                        rc = tb710fu_aks_login::prepare(args, snap, cb, prep);\n'
           '                        if (rc != kIOReturnSuccess) break;\n'
           '                        if (login.binding && !tb710fu_aks_grace::sameSession(\n'
           '                                login.session, tb710fu_aks_login::auditSession())) login.binding = 0;\n'
           '                    } else if (!unixnu::aks_keybag::KeybagEngine::derivePasscodeKey(\n'
           '                            cb, pass, passLen, snap.salt, snap.kdf, prep)) {')
    change('                    KeybagLockGuard guard;\n'
           '                    rc = static_cast<IOReturn>(gKeybag.unlockWithPrepared(prep, cb));\n'
           '                    if (rc == kIOReturnSuccess) __atomic_store_n(&gSoftDeviceLocked, 0u, __ATOMIC_RELEASE);',
           '                    KeybagLockGuard guard;\n'
           '                    if (guard.error) { rc = guard.error; break; }\n'
           '                    // The passwordless fast path is not verification if the bag changed during KDF.\n'
           '                    if (scalarPass && !gKeybag.hasPasscode()) { rc = kAksNotPermitted; break; }\n'
           '                    const uint32_t failuresBefore = gKeybag.failedAttempts();\n'
           '                    rc = static_cast<IOReturn>(observeKeybagFailure(kSelUnlockDevice, failuresBefore, gKeybag.unlockWithPrepared(prep, cb)));\n'
           '                    if (rc == kIOReturnSuccess) tb710fu_aks_grace::didUnlockLocked(true);\n'
           '                    if (rc == kIOReturnSuccess && scalarPass) login.completeLocked(userStore.store);')
    change('        case kSelUnlockDevice: {\n            args->scalarOutputCount = 0;',
           '        case kSelUnlockDevice: {\n'
           '            args->scalarOutputCount = 0;\n'
           '            if (args->scalarInputCount >= 4 && args->scalarInput && args->scalarInput[3]) {\n'
           '                rc = kAksUnsupported; break; // ACM cannot authenticate a device unlock.\n'
           '            }\n'
           '            bool softBag = false;')
    change('            const uint64_t packedAddr = args->scalarInput[2];',
           '            if (args->scalarInput[4]) {\n'
           '                rc = kAksUnsupported; break; // An ACM handle is not a failed password attempt.\n'
           '            }\n'
           '            const uint64_t packedAddr = args->scalarInput[2];')
    change('                KeybagSnapshot snap = snapshotKeybag();\n'
           '                if (snap.initialized && snap.hasPasscode) {',
           '                KeybagSnapshot snap = snapshotKeybag();\n'
           '                softBag = snap.initialized && !snap.corrupted && !snap.hasPasscode;\n'
           '                if (snap.initialized && snap.hasPasscode) {')
    soft_check = '            if (__atomic_load_n(&gSoftDeviceLocked, __ATOMIC_ACQUIRE) != 0 && !hasPasscode) {'
    change(soft_check,
           '            if (softBag) {\n'
           '                rc = tb710fu_aks_grace::softWake(args, hasPasscode);\n'
           '                break;\n'
           '            }\n' + soft_check)

    # A failed expiry must not expose unlocked class keys or unlocked state.
    for indent, anchor in ((8, 'if (gKeybag.isInitialized() && gKeybag.hasPasscode()) {'),
                           (12, 'if (!gKeybag.isInitialized()) return kAksError;')):
        pad = ' ' * indent
        change(pad + 'KeybagLockGuard guard;\n' + pad + anchor,
               pad + 'KeybagLockGuard guard;\n' + pad + 'if (guard.error) return guard.error;\n' + pad + anchor)
    change('if (lockedOut) *lockedOut = gKeybag.isInitialized() && gKeybag.isLocked();',
           'if (lockedOut) *lockedOut = guard.error || (gKeybag.isInitialized() && tb710fu_aks_grace::deviceLocked());')
    change('if (gKeybag.isInitialized()) outFlags = static_cast<uint64_t>(gKeybag.stateFlags());',
           'if (guard.error) { rc = guard.error; break; }\n'
           '                    if (gKeybag.isInitialized()) outFlags = static_cast<uint64_t>(gKeybag.stateFlags());\n'
           '                    if (tb710fu_aks_grace::deviceLocked()) outFlags |= unixnu::aks_keybag::kStateLocked;')
    change('args->scalarOutput[0] = gKeybag.isLocked() ? 0u : 1u;',
           'args->scalarOutput[0] = (guard.error || gKeybag.isLocked()) ? 0u : 1u;')
    for encoder in ('native_aks_encode_state', 'native_aks_encode_internal_state'):
        start = events.index('size_t ' + encoder + '(')
        end = events.index('\n}', start)
        body = events[start:end]
        anchor = '            sls = gKeybag.lockState();'
        if body.count(anchor) != 1:
            raise SystemExit(f'Unexpected grace state encoder: {encoder}')
        change(body, body.replace(anchor,
               '            const bool locked = guard.error || tb710fu_aks_grace::deviceLocked();\n'
               '            if (locked) flags |= unixnu::aks_keybag::kStateLocked;\n'
               '            sls = locked ? unixnu::aks_keybag::kLockLocked :\n'
               '                  tb710fu_aks_grace::lockingLocked() ? 2u : gKeybag.lockState();'))

    # Preserve all original UUIDs, flags and bag checks in selector 31.
    change('// Matches macOS AppleKeyStore defaults (gp=0 -> MKBDeviceGetGracePeriod returns { GracePeriod = 0; }).',
           '// gp is the effective grace period of the active device session.')
    signature = ('extern "C" size_t native_aks_encode_config(uint8_t *out, size_t capacity, '
                 'const uint8_t *groupUuid, const uint8_t *userUuid) {')
    change(signature,
           'static size_t encodeGraceConfig(uint8_t *out, size_t capacity, const uint8_t *groupUuid,\n'
           '                                const uint8_t *userUuid, uint32_t seconds) {')
    change('entrySize("gp", 0)', 'entrySize("gp", seconds)')
    change('putIntEntry(w, "gp", 0);', 'putIntEntry(w, "gp", seconds);')
    change(cls, signature + '\n'
           '    tb710fu_aks_grace::Backend backend;\n'
           '    uint32_t seconds = 0;\n'
           '    if (tb710fu_aks_grace::effectiveSeconds(backend, seconds)) return 0;\n'
           '    return encodeGraceConfig(out, capacity, groupUuid, userUuid, seconds);\n'
           '}\n\n' + cls)
    change('        case kSelGetConfiguration: {',
           '        case 30: {\n'
           '            if (args->structureInputSize || args->structureInputDescriptor) {\n'
           '                rc = kIOReturnBadArgument; break;\n'
           '            }\n'
           '            tb710fu_aks_grace::Backend backend;\n'
           '            rc = static_cast<IOReturn>(tb710fu_aks_grace::setConfiguration(backend, *args));\n'
           '            break;\n'
           '        }\n'
           '        case kSelGetConfiguration: {')
    change('            size_t n = native_aks_encode_config(der, sizeof der, gp, up);',
           '            tb710fu_aks_grace::Backend backend;\n'
           '            uint32_t seconds = 0;\n'
           '            rc = static_cast<IOReturn>(tb710fu_aks_grace::effectiveSeconds(backend, seconds));\n'
           '            if (rc) break;\n'
           '            size_t n = encodeGraceConfig(der, sizeof der, gp, up, seconds);')
    return events


def adapt_aks_user_bags(events, device):
    """Extend the verified provider, retaining its single completion path."""
    def change(before, after):
        nonlocal events
        if events.count(before) != 1:
            raise SystemExit(f'Unexpected AKS user bag anchor: {before[:72]}')
        events = events.replace(before, after, 1)

    def guarded(code):
        return '#if TB710FU_AKS_KEYBAG\n' + code + '\n#endif\n'

    headers = []
    for name in ('Identity', 'Bags'):
        path = device / 'package' / f'Tb710fuAksUser{name}.h'
        headers.append(path.read_text(encoding='utf-8').replace('#pragma once\n', '', 1))
    reference = device / 'package/Tb710fuAksReference.h'
    headers.append(reference.read_text(encoding='utf-8').replace('#pragma once\n', '', 1))
    cls = 'class AppleKeyStoreUserClient final : public IOUserClient {'
    change(cls, guarded('\n'.join(headers)) + cls)
    # The device switch accepts the same numbers. Observe only requests the
    # existing dispatcher sent to user management, without examining arguments.
    manage = '        rc = manage(*store, stage, c, sel, h, a);\n'
    change(manage, '    {\n' + AKS_CAPTURE_GUARD +
           '        uint64_t userStart = 0;\n'
           '        const uint64_t userEpoch = (sel == 12 || sel == 13) ?\n'
           '            tb710fu_aks_capture_begin(sel, &userStart) : 0;\n'
           '#endif\n' + manage + AKS_CAPTURE_GUARD +
           '        if (userEpoch != 0)\n'
           '            tb710fu_aks_capture_end(userEpoch, userStart, sel, (int32_t)rc);\n'
           '#endif\n'
           '    }\n')
    pending = '    tb710fu_fv::Pending pendingFV{};'
    change(pending, guarded('    tb710fu_aks_user::StoreRef userStore{};\n'
                            '    tb710fu_aks_user::Stage userStage{};') + pending)
    switch = '        else switch (selector) {'
    change(switch, '        else\n' +
           guarded('        if (!tb710fu_aks_user::dispatch(userStore.store, userStage, selector, args, rc))') +
           '        switch (selector) {')
    refkey = '        case kSelRefKey: rc = refKeyCall(args); break;'
    change(refkey, '#if TB710FU_AKS_KEYBAG && defined(TB710FU_AKS_EC)\n'
           '        case kSelRefKey: rc = tb710fu_aks_reference::call(userStore.store, args); break;\n'
           '#else\n' + refkey + '\n#endif')
    service = '    OSDeclareDefaultStructors(AppleKeyStore)\n'
    change(service, service + guarded('    tb710fu_aks_user::Store userBags{};'))
    alloc = '        if (!client) return kIOReturnNoMemory;\n'
    change(alloc, alloc + guarded('        client->userStore.attach(this, &userBags);'))
    stop = '        tb710fu_aks_grace::stopNotifications(this);'
    change(stop, guarded('        userBags.stop();') + stop)
    return events


def stage_aks(device, output, legacy, gitlink):
    """Select only verified local inputs. The framework submodule stays pinned."""
    source = os.environ.get('TB710FU_AKS_KEYBAG_SOURCE')
    if not source:
        generated = output / 'NativeKeyStoreEvents.cpp'
        generated.write_text(legacy)
        return generated, [], {'aks_revision': gitlink}

    lock = json.loads((device / 'manifests/applekeystore-state.lock.json').read_text())
    files = {}
    for name, digest in lock['files'].items():
        data = (Path(source) / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit(f'{name} differs from {lock["repository"]}@{lock["commit"]}')
        files[name] = data

    # Keep the board's notification handshake. The newer component already
    # implements macOS bag queries, descriptor wiring and selector 107 itself.
    events = files.pop('NativeKeyStoreEvents.cpp').decode()
    events = adapt_fv_tokens(events, device)
    # arm64e.kernel cannot leave weak imports unresolved. This board supplies
    # neither policy override. Keep the component's XNU_TARGET_OS_OSX branches
    # and the normal selector/result counter, without optional scalar tracing.
    for name in ('native_aks_per_user_not_found', 'native_aks_soft_screen_lock'):
        events = events.replace(f'extern "C" int {name}(void) __attribute__((weak_import));\n', '', 1)
        start = events.index(f'    if (&{name}) {{\n')
        end = events.index('#if defined(XNU_TARGET_OS_OSX)', start)
        events = events[:start] + events[end:]
    start = events.index('extern "C" void native_aks_call_detail(')
    events = events[:start] + events[events.index('\n', start) + 1:]
    start = events.index('        uint32_t reportedInCount = ')
    events = events[:start] + events[events.index('        native_aks_call(selector,', start):]
    start = events.index('        if (&native_aks_call_detail) ')
    events = events[:start] + events[events.index('\n', start) + 1:]
    cls = 'class AppleKeyStoreUserClient final : public IOUserClient {'
    events = events.replace('case 101: case 102: case kSelCacheFlow:',
                            'case 100: case 101: case kSelCacheFlow:', 1)
    events = events.replace(cls, 'static uint32_t sNotifyStateArmed = 0;\n' + cls, 1)
    events = events.replace('        case kSelLockDevice:\n', AKS_NOTIFY_CASES + '        case kSelLockDevice:\n', 1)
    events = adapt_aks_grace(events, device)
    events = adapt_aks_user_bags(events, device)
    stage = output / 'keybag'
    stage.mkdir(exist_ok=True)
    # Adapt only the verified copy. The original lock and source hashes stay
    # intact. Both compiled users resolve their quoted includes in this stage.
    compat = helper('tb710fu_aks_keybag_compat', device / 'scripts/tb710fu_aks_keybag_compat.py')
    keybag_header = 'NativeKeyStoreKeybag.h'
    header = compat.adapt_keybag_header(files[keybag_header].decode('utf-8'))
    # The board's single static gKeybag is locked across encode, synchronous
    # write and wipe. Keep its 4 KiB slot off the kernel stack. An array
    # reference preserves sizeof raw in the wipe on both write outcomes.
    member = '    uint8_t classKey_[kNumClasses][kKeyBytes] = {};'
    for old, new in (
        (member, member + '\n    mutable uint8_t persistScratch_[kSlotSize] = {};'),
        ('uint8_t raw[kSlotSize];\n        next.encode(raw);',
         'auto &raw = persistScratch_;\n        next.encode(raw);'),
        ('uint8_t zeros[kSlotSize];\n            memset(zeros, 0, sizeof zeros);',
         'static const uint8_t zeros[kSlotSize] = {};'),
    ):
        if header.count(old) != 1:
            raise SystemExit('unexpected AKS slot storage in adapted keybag header')
        header = header.replace(old, new)
    user_keys = helper('tb710fu_aks_user_keys', device / 'scripts/tb710fu_aks_user_keys.py')
    header = user_keys.adapt_user_keys(header, device)
    files[keybag_header] = header.encode('utf-8')
    # Like reset's zero slot, initial file padding is read-only. It is an
    # input to vn_rdwr(UIO_WRITE), whose buffer type is char *.
    file_helper = 'NativeKeyStoreKeybagFile.h'
    files[file_helper] = files[file_helper].replace(
        b'uint8_t zeros[unixnu::aks_keybag::kSlotSize];\n        memset(zeros, 0, sizeof zeros);',
        b'static const uint8_t zeros[unixnu::aks_keybag::kSlotSize] = {};',
    ).replace(b'reinterpret_cast<char *>(zeros)',
              b'const_cast<char *>(reinterpret_cast<const char *>(zeros))')
    for name, data in files.items():
        (stage / name).write_bytes(data)
    generated = stage / 'NativeKeyStoreEvents.cpp'
    generated.write_text(events)
    flags = ['-DTB710FU_AKS_KEYBAG=1', '-DXNU_TARGET_OS_OSX=1', '-iquote', str(stage)]
    return generated, flags, {
        'aks_revision': lock['commit'], 'aks_framework_gitlink': gitlink,
        'aks_source_sha256': lock['files'], 'aks_generated_sha256': sha(generated),
        'aks_file_helper_sha256': sha(stage / file_helper),
        'aks_keybag_header_sha256': sha(stage / keybag_header),
    }


def compile_aks_ec(tree, device, output, target):
    """Use the compiler record of the same provider linked by build-xnu-4k-baseline."""
    provider = tree / 'build/corecrypto-2023'
    archive = provider / 'libcorecrypto_kernel_noasm-namespaced.a'
    report = json.loads((provider / 'build-report-namespaced.json').read_text())
    record = provider / 'compile-command-namespaced.json'
    command = json.loads(record.read_text())
    if (os.environ.get('XNU_SOURCE_CORECRYPTO14') != '1' or
            command[:4] != ['xcrun', '--sdk', 'iphoneos', 'clang'] or
            command[-2:] != ['-include', str(provider / 'namespace.h')] or
            report['archive_sha256'] != sha(archive)):
        raise SystemExit('AKS EC requires the linked namespaced corecrypto provider')
    source = device / 'package/Tb710fuAksEC.c'
    obj = output / 'Tb710fuAksEC.o'
    result = subprocess.run([*command, '-c', str(source), '-o', str(obj)], cwd=tree,
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (output / 'Tb710fuAksEC.log').write_text(result.stdout)
    if result.returncode:
        raise SystemExit(f'{source.name}:\n{result.stdout[-6000:]}')
    target.check_object(obj.read_bytes(), source.name)

    def symbols(path, mode):
        names = subprocess.check_output(['xcrun', 'nm', '-g', mode, '-j', str(path)], text=True)
        return {n.strip() for n in names.splitlines() if n.startswith('_')}

    needed = {name for name in symbols(obj, '-u') if name.startswith(('_cc', '_cc14_'))}
    missing = needed - symbols(archive, '-U')
    if missing or not needed or '_tb710fu_aks_ec' not in symbols(obj, '-U'):
        raise SystemExit(f'Incomplete AKS EC provider symbols: {sorted(missing)}')
    return obj, {'aks_ec_source_sha256': sha(source), 'aks_ec_provider_sha256': report['archive_sha256'],
                 'aks_ec_provider_symbols': sorted(needed)}


def adapt_native_aes_iv(source):
    """Backport the optional CBC IV contract to SoftwareAES@da07dd5c."""
    # UniXNU/SoftwareAES@f0a748968973a1eb865d431e358cf1be902dbb11,
    # NativeAES.cpp:433,485-486,498 and test_software_aes.py:331-337.
    # Our provider accepts only CBC operations 0/1 before reaching the loop.
    for before, after in (
        ('  if (!input || !output || !key || !iv || !bytes || (bytes & 15) ||',
         '  if (!input || !output || !key || !bytes || (bytes & 15) ||'),
        ('  memcpy(chaining, iv->bytes, 16);',
         '  if (iv) memcpy(chaining, iv->bytes, 16);\n'
         '  else memset(chaining, 0, 16);'),
        ('    memcpy(iv->bytes, chaining, 16);',
         '    if (iv) memcpy(iv->bytes, chaining, 16);'),
    ):
        if source.count(before) != 1:
            raise SystemExit('NativeAES.cpp CBC IV anchor changed')
        source = source.replace(before, after, 1)
    return source


def main():
    device = Path(os.environ['UNIXNU_DEVICE']).resolve()
    tree = Path.cwd().resolve()
    catalog = tree / 'components.toml'
    if not catalog.is_symlink():
        raise SystemExit('Expected the fixed framework catalog link in the resolved tree')
    framework = catalog.resolve().parent
    lock = json.loads((device / 'upstream.lock.json').read_text())
    if revision(framework) != lock['unixnu']['commit']:
        raise SystemExit('Framework revision differs from upstream.lock.json')
    aks_dir = framework / 'drivers/AppleKeyStoreState'
    expected_aks = subprocess.check_output(
        ['git', '-C', str(framework), 'rev-parse', lock['unixnu']['commit'] + ':drivers/AppleKeyStoreState'],
        text=True).strip()
    if revision(aks_dir) != expected_aks:
        raise SystemExit('Initialize the pinned drivers/AppleKeyStoreState submodule before native build')

    aes_dir = framework / 'drivers/SoftwareAES'
    expected_aes = subprocess.check_output(
        ['git', '-C', str(framework), 'rev-parse', lock['unixnu']['commit'] + ':drivers/SoftwareAES'],
        text=True).strip()
    if revision(aes_dir) != expected_aes:
        raise SystemExit('Initialize the pinned drivers/SoftwareAES submodule before native build')

    records = tree / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
    cpp_record_path = records / 'iokit/DEVELOPMENT/IOPlatformExpert.cpo.json'
    if not cpp_record_path.is_file():
        raise SystemExit(f'Missing compile record: {cpp_record_path}')
    cpp_record = json.loads(cpp_record_path.read_text().strip().rstrip(','))

    adapter = helper('tb710fu_ufs_adapter', device / 'scripts/build-tb710fu-ufs-adapter.py')
    target = helper('tb710fu_source_target', framework / 'scripts/kernel_target.py')

    output = tree / 'build/tb710fu-macos27-services'
    output.mkdir(parents=True, exist_ok=True)
    archive = output / 'libTb710fuMacos27Services.a'
    archive.unlink(missing_ok=True)
    (output / 'build-report.json').unlink(missing_ok=True)

    # Generate build-local OriginalAESABI.h & NativeAES.cpp bound dynamically to the
    # live 26C5035r IOAESAccelerator metaclass (verified 0x120 on hardware) without
    # modifying fetched source caches or emitting duplicate/undefined IOAESAccelerator symbols.
    orig_abi = (aes_dir / 'OriginalAESABI.h').read_text()
    abi_text = orig_abi.replace(
        'class IOCryptoAccelerator : public IOService {',
        'class __attribute__((visibility("hidden"))) IOCryptoAccelerator : public IOService {',
        1,
    ).replace(
        'class IOAESAccelerator : public IOCryptoAccelerator {',
        'class __attribute__((visibility("hidden"))) IOAESAccelerator : public IOCryptoAccelerator {',
        1,
    ).replace(
        'OSDeclareDefaultStructors(IOCryptoAccelerator)',
        'protected:\n  IOCryptoAccelerator(const OSMetaClass *meta) : IOService(meta) {}\n  ~IOCryptoAccelerator() override = default;',
        1,
    ).replace(
        'OSDeclareDefaultStructors(IOAESAccelerator)',
        'protected:\n  IOAESAccelerator(const OSMetaClass *meta) : IOCryptoAccelerator(meta) { memset(originalFields, 0, sizeof(originalFields)); }\n  ~IOAESAccelerator() override = default;',
        1,
    )
    for decl in (
        'bool start(IOService *) override;',
        'IOWorkLoop *getWorkLoop() const override;',
        'IOReturn callPlatformFunction(const OSSymbol *, bool, void *, void *, void *, void *) override;',
        'virtual const char *getAlgorithmName();',
        'const char *getAlgorithmName() override;',
        'virtual IOReturn performAES(void *, void *, task_t, unsigned long long, IOAESIV *,\n                             IOAESOperation, IOAESKeyData *, IOAESCompletion, void *);',
        'virtual IOReturn performAES(IOMemoryDescriptor *, IOMemoryDescriptor *, unsigned long long,\n                             IOAESIV *, IOAESOperation, IOAESKeyData *, unsigned long long,\n                             unsigned long long, IOAESCompletion, void *);',
        'virtual bool isKeySupported(unsigned);',
        'virtual unsigned getSupportedOptions();',
        'virtual IOReturn performAESQuantum(IOAESAcceleratorCommand *);',
        'virtual void completeAESQuantum(IOAESAcceleratorCommand *);',
        'virtual IOReturn performImmediateAES(IOAESAcceleratorCommand *);',
        'virtual void disableHardwareKey(unsigned);',
        'virtual void createSpecialKeys();',
        'virtual IOReturn _queueLocked(IOAESAcceleratorCommand *);',
        'virtual void _startCommand();',
        'virtual void _completeAES(IOAESAcceleratorCommand *);',
    ):
        if decl not in abi_text:
            raise SystemExit(f'OriginalAESABI.h changed; missing: {decl}')
        abi_text = abi_text.replace(decl, decl[:-1] + ' = 0;')
    (output / 'OriginalAESABI.h').write_text(abi_text)

    orig_aes = (aes_dir / 'NativeAES.cpp').read_text()
    anchor_methods = '  IOReturn performAES(IOMemoryDescriptor *, IOMemoryDescriptor *, unsigned long long,\n                     IOAESIV *, IOAESOperation, IOAESKeyData *, unsigned long long,\n                     unsigned long long, IOAESCompletion, void *) override;'
    if orig_aes.count(anchor_methods) != 1:
        raise SystemExit('NativeAES.cpp class declaration changed')
    hw_overrides = anchor_methods + '''
  IOReturn performAESQuantum(IOAESAcceleratorCommand *) override { return kIOReturnUnsupported; }
  void completeAESQuantum(IOAESAcceleratorCommand *) override {}
  IOReturn performImmediateAES(IOAESAcceleratorCommand *) override { return kIOReturnUnsupported; }
  void disableHardwareKey(unsigned) override {}
  void createSpecialKeys() override {}
  IOReturn _queueLocked(IOAESAcceleratorCommand *) override { return kIOReturnUnsupported; }
  void _startCommand() override {}
  void _completeAES(IOAESAcceleratorCommand *) override {}'''
    macro_aes = 'OSDefineMetaClassAndStructors(NativeAES, IOAESAccelerator)'
    if orig_aes.count(macro_aes) != 1:
        raise SystemExit('NativeAES.cpp metaclass macro changed')
    aes_binding = '''extern "C" const OSMetaClass *native_tb710fu_aes_parent(void);
NativeAES::MetaClass NativeAES::gMetaClass;
const OSMetaClass * const NativeAES::metaClass = &NativeAES::gMetaClass;
const OSMetaClass * const NativeAES::superClass = &IOService::gMetaClass;
NativeAES::NativeAES(const OSMetaClass *meta) : IOAESAccelerator(meta) {}
NativeAES::~NativeAES() {}
const OSMetaClass *NativeAES::getMetaClass() const { return &gMetaClass; }
NativeAES::MetaClass::MetaClass()
    : OSMetaClass("NativeAES", native_tb710fu_aes_parent(), sizeof(NativeAES)) {}
OSDefineBasicStructors(NativeAES, IOAESAccelerator)
OSDefineOperatorMethods(NativeAES)
extern "C" IOService *native_aes_allocate(void) { return OSTypeAlloc(NativeAES); }'''
    aes_text = orig_aes.replace(anchor_methods, hw_overrides, 1).replace(macro_aes, aes_binding, 1)

    # Backport UniXNU/SoftwareAES@e060206f: per-device 0x899 wrapping key for FairPlayIOKit
    # (/private/var/db/adi & /private/var/db/fpsd), RAII key scrubbing, and unsupported selector tracking.
    aes_counters_old = (
        'volatile uint32_t native_aes_unsupported_key = 0;\n'
        'volatile uint32_t native_aes_nonce_key_uses = 0;'
    )
    aes_counters_new = (
        'volatile uint32_t native_aes_unsupported_key = 0;\n'
        'volatile uint32_t native_aes_last_unsupported_selector = 0;\n'
        'volatile uint32_t native_aes_nonce_key_uses = 0;\n'
        'volatile uint32_t native_aes_fairplay_key_uses = 0;'
    )
    aes_keyfn_old = (
        'enum : uint32_t { kNonceEntangleSelector = 0x8a4 };\n'
        'static bool nonceEntangleKey(IOAESKeyData *out)\n'
        '{\n'
        '  uint64_t chip = 0;\n'
        '  if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {\n'
        '    OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));\n'
        '    if (id && id->getLength() >= sizeof(chip)) memcpy(&chip, id->getBytesNoCopy(), sizeof(chip));\n'
        '    chosen->release();\n'
        '  }\n'
        '  if (!chip) return false;\n'
        '  static const char label[] = "UniXNU software AES key 0x8a4";\n'
        '  unsigned char digest[SHA256_DIGEST_LENGTH];\n'
        '  SHA256_CTX context;\n'
        '  SHA256_Init(&context);\n'
        '  SHA256_Update(&context, label, sizeof(label));\n'
        '  SHA256_Update(&context, &chip, sizeof(chip));\n'
        '  SHA256_Final(digest, &context);\n'
        '  memset(out, 0, sizeof(*out));\n'
        '  out->bits = 128;\n'
        '  memcpy(out->bytes, digest, 16);\n'
        '  cc_clear(sizeof(digest), digest);\n'
        '  return true;\n'
        '}'
    )
    aes_keyfn_new = (
        'enum : uint32_t { kFairPlayLocalKeySelector = 0x899, kNonceEntangleSelector = 0x8a4 };\n'
        'static const char kFairPlayKeyLabel[] = "UniXNU software AES key 0x899";\n'
        'static const char kNonceKeyLabel[] = "UniXNU software AES key 0x8a4";\n'
        'static bool readUniqueChipId(uint64_t *chipOut)\n'
        '{\n'
        '  uint64_t chip = 0;\n'
        '  if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {\n'
        '    OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));\n'
        '    if (id && id->getLength() >= sizeof(chip)) memcpy(&chip, id->getBytesNoCopy(), sizeof(chip));\n'
        '    chosen->release();\n'
        '  }\n'
        '  if (!chip) return false;\n'
        '  if (chipOut) *chipOut = chip;\n'
        '  return true;\n'
        '}\n'
        'static bool derivedDeviceKey(const char *label, size_t labelBytes, IOAESKeyData *out)\n'
        '{\n'
        '  uint64_t chip = 0;\n'
        '  if (!readUniqueChipId(&chip)) return false;\n'
        '  unsigned char digest[SHA256_DIGEST_LENGTH];\n'
        '  SHA256_CTX context;\n'
        '  SHA256_Init(&context);\n'
        '  SHA256_Update(&context, label, labelBytes);\n'
        '  SHA256_Update(&context, &chip, sizeof(chip));\n'
        '  SHA256_Final(digest, &context);\n'
        '  memset(out, 0, sizeof(*out));\n'
        '  out->bits = 128;\n'
        '  memcpy(out->bytes, digest, 16);\n'
        '  cc_clear(sizeof(digest), digest);\n'
        '  cc_clear(sizeof(context), &context);\n'
        '  cc_clear(sizeof(chip), &chip);\n'
        '  return true;\n'
        '}'
    )
    aes_sup_old = '  bool isKeySupported(unsigned selector) override { return selector == 0 || selector == kNonceEntangleSelector; }'
    aes_sup_new = (
        '  bool isKeySupported(unsigned selector) override {\n'
        '    if (selector == 0) return true;\n'
        '    if (selector == kFairPlayLocalKeySelector || selector == kNonceEntangleSelector)\n'
        '      return readUniqueChipId(nullptr);\n'
        '    return false;\n'
        '  }'
    )
    aes_perform_old = (
        '  IOAESKeyData derived = {};\n'
        '  if (key->selector == kNonceEntangleSelector && key->bits == 128 && nonceEntangleKey(&derived)) {\n'
        '    __atomic_fetch_add(&native_aes_nonce_key_uses, 1, __ATOMIC_RELAXED);\n'
        '    key = &derived;\n'
        '  }\n'
        '  if (key->selector || (operation != IOAESEncrypt && operation != IOAESDecrypt)) {\n'
        '    __atomic_fetch_add(&native_aes_unsupported_key, 1, __ATOMIC_RELAXED);\n'
        '    return kIOReturnUnsupported;\n'
        '  }'
    )
    aes_perform_new = (
        '  IOAESKeyData derived = {};\n'
        '  struct DerivedKeyScrubber {\n'
        '    IOAESKeyData *data;\n'
        '    ~DerivedKeyScrubber() { cc_clear(sizeof(*data), data); }\n'
        '  } derivedScrubber{&derived};\n'
        '  if (key->selector == kNonceEntangleSelector && key->bits == 128 &&\n'
        '      derivedDeviceKey(kNonceKeyLabel, sizeof(kNonceKeyLabel), &derived)) {\n'
        '    __atomic_fetch_add(&native_aes_nonce_key_uses, 1, __ATOMIC_RELAXED);\n'
        '    key = &derived;\n'
        '  } else if (key->selector == kFairPlayLocalKeySelector && key->bits == 128 &&\n'
        '             derivedDeviceKey(kFairPlayKeyLabel, sizeof(kFairPlayKeyLabel), &derived)) {\n'
        '    __atomic_fetch_add(&native_aes_fairplay_key_uses, 1, __ATOMIC_RELAXED);\n'
        '    key = &derived;\n'
        '  }\n'
        '  if (key->selector || (operation != IOAESEncrypt && operation != IOAESDecrypt)) {\n'
        '    if (key->selector) __atomic_store_n(&native_aes_last_unsupported_selector, key->selector, __ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&native_aes_unsupported_key, 1, __ATOMIC_RELAXED);\n'
        '    return kIOReturnUnsupported;\n'
        '  }'
    )
    for label, old, new in (
        ('counters', aes_counters_old, aes_counters_new),
        ('keyfn', aes_keyfn_old, aes_keyfn_new),
        ('isKeySupported', aes_sup_old, aes_sup_new),
        ('performAES', aes_perform_old, aes_perform_new),
    ):
        if aes_text.count(old) != 1:
            raise SystemExit(f'NativeAES.cpp {label} anchor changed')
        aes_text = aes_text.replace(old, new, 1)
    gen_aes = output / 'NativeAES.cpp'
    gen_aes.write_text(adapt_native_aes_iv(aes_text))

    # Generate Tb710fuEthernetSlots.h from the verified 26C5035r IONetworkingFamily ABI fixture.
    eth_fixture = device / 'scripts/net-ether-26C5035r.json'
    if not eth_fixture.is_file():
        raise SystemExit(f'Missing Ethernet ABI fixture: {eth_fixture}')
    eth_abi = json.loads(eth_fixture.read_text())
    eth_slots = eth_abi['slots']
    eth_bindings = eth_abi['bindings']
    eth_divs = ', '.join(f'{int(d, 16):#06x}' for _, d in eth_slots)
    (output / 'Tb710fuEthernetSlots.h').write_text(
        '#pragma once\n'
        '#include <stdint.h>\n'
        f'#define TB710FU_ETH_METACLASS_VA {int(eth_bindings["__ZN20IOEthernetController10gMetaClassE"], 16):#x}ULL\n'
        f'#define TB710FU_ETH_VTABLE_VA {int(eth_abi["vtable"], 16):#x}ULL\n'
        f'#define TB710FU_ETH_C2_VA {int(eth_bindings["__ZN20IOEthernetControllerC2EPK11OSMetaClass"], 16):#x}ULL\n'
        f'#define TB710FU_ETH_INSTANCE_SIZE {int(eth_abi["instance_size"], 16):#x}U\n'
        f'#define TB710FU_ETH_SLOT_COUNT {len(eth_slots)}U\n'
        f'static const uint16_t tb710fu_eth_slot_diversity[{len(eth_slots)}] = {{ {eth_divs} }};\n'
    )

    # Patch NativeKeyStoreEvents.cpp at build time (never editing the pinned submodule)
    # with macOS 26C5035r AKS selector completion and per-user keybag handling (ported
    # from UniXNU-caihong PadKeyStoreDeviceState.inc & PadKeyStoreConfiguration.inc).
    orig_aks = (aks_dir / 'NativeKeyStoreEvents.cpp').read_text()
    aks_noop_anchor = 'case 0: case 4: case 5: case 9: case 12: case 13: case 26: case 27: case 55: case 101: case 102: case kSelCacheFlow:'
    aks_state_anchor = '        case kSelExtendedDeviceState: {\n            if (args->scalarInputCount > 1 || args->scalarOutputCount != 0) { rc = kIOReturnBadArgument; break; }\n'
    aks_default_anchor = '        default: break;\n        }\n        native_aks_call(selector, (int32_t)rc);'
    for label, anchor in (('noop', aks_noop_anchor), ('device_state', aks_state_anchor), ('default', aks_default_anchor)):
        if orig_aks.count(anchor) != 1:
            raise SystemExit(f'NativeKeyStoreEvents.cpp {label} anchor changed')
    patched_aks = orig_aks.replace(
        aks_noop_anchor,
        'case 0: case 4: case 5: case 8: case 9: case 12: case 13: case 26: case 27: case 32: case 55: case 100: case 101: case kSelCacheFlow:',
        1,
    ).replace(
        aks_state_anchor,
        '        case kSelExtendedDeviceState: {\n'
        '            if (args->scalarInputCount > 1 || args->scalarOutputCount != 0) { rc = kIOReturnBadArgument; break; }\n'
        '            if (args->scalarInputCount == 1 && args->scalarInput) {\n'
        '                const int32_t handle = static_cast<int32_t>(args->scalarInput[0]);\n'
        '                if (handle != 0 && handle != -2 && handle != -3 && handle != kSystemKeychainHandle) {\n'
        '                    rc = kIOReturnNotFound;\n'
        '                    break;\n'
        '                }\n'
        '            }\n',
        1,
    ).replace(
        aks_default_anchor,
        '        case 31: {\n'
        '            if (args->scalarInputCount != 1 || !args->scalarInput || args->scalarOutputCount != 0 ||\n'
        '                args->structureInputSize != 0 || args->structureInputDescriptor) {\n'
        '                rc = kIOReturnBadArgument;\n'
        '                break;\n'
        '            }\n'
        '            // Match device-state queries for absent macOS per-user bags.\n'
        '            // Never return the device grace period for a missing user bag.\n'
        '            const int32_t handle = static_cast<int32_t>(args->scalarInput[0]);\n'
        '            if (handle < -3 && handle != kSystemKeychainHandle) {\n'
        '                rc = kIOReturnNotFound;\n'
        '                break;\n'
        '            }\n'
        '            /* DER SET { SEQUENCE { UTF8String "gp", INTEGER 0 } }\n'
        '             * MobileKeyBag maps wire key "gp" to kMKBConfigGracePeriod ("GracePeriod");\n'
        '             * an empty SET causes LockScreen.appex fetchDeviceGracePeriod() to trap. */\n'
        '            static constexpr uint8_t defaultCfg[] = {\n'
        '                0x31, 0x09,\n'
        '                0x30, 0x07,\n'
        '                0x0c, 0x02, \'g\', \'p\',\n'
        '                0x02, 0x01, 0x00,\n'
        '            };\n'
        '            rc = writeOutput(args, defaultCfg, sizeof(defaultCfg));\n'
        '            break;\n'
        '        }\n'
        + AKS_NOTIFY_CASES +
        '        case 107:\n'
        '            if (args->scalarInputCount != 0 || args->scalarOutputCount != 1 || !args->scalarOutput) { rc = kIOReturnBadArgument; break; }\n'
        '            args->scalarOutput[0] = 0;\n'
        '            rc = kIOReturnSuccess;\n'
        '            break;\n'
        '        default: break;\n'
        '        }\n'
        '        native_aks_call(selector, (int32_t)rc);',
        1,
    )
    # Wire the out-of-line structure output descriptor around the copy.
    #
    # IOUserClient::is_io_connect_method() builds this descriptor with
    #   IOMemoryDescriptor::withAddressRange(ool_output, *ool_output_size, kIODirectionIn, current_task())
    # so it is a kIOMemoryTypeVirtual descriptor over the *calling task's* memory and carries
    # kIOMemoryAsReference. Only kernel_task descriptors get kIOMemoryAutoPrepare
    # (IOGeneralMemoryDescriptor::initWithRanges); a user task's descriptor therefore arrives with
    # _wireCount == 0. IOMemoryDescriptor::writeBytes() resolves segments through
    # getPhysicalSegment(kIOMemoryMapperNone), which reaches
    # IOGeneralMemoryDescriptor::dmaCommandOperation() and panics there with
    # "IOGMD: not wired for the IODMACommand". The header contract for writeBytes is explicit that
    # the descriptor must already be prepared, so prepare/complete it here and honour both results.
    aks_writeout_anchor = (
        '    if (args->structureOutputDescriptor) {\n'
        '        if (n > args->structureOutputDescriptor->getLength()) return kIOReturnNoSpace;\n'
        '        args->structureOutputDescriptor->writeBytes(0, data, n);\n'
        '        args->structureOutputDescriptorSize = (uint32_t)n;\n'
        '        return kIOReturnSuccess;\n'
        '    }\n'
    )
    if patched_aks.count(aks_writeout_anchor) != 1:
        raise SystemExit('NativeKeyStoreEvents.cpp writeOutput anchor changed')
    patched_aks = patched_aks.replace(
        aks_writeout_anchor,
        '    if (args->structureOutputDescriptor) {\n'
        '        if (n > args->structureOutputDescriptor->getLength()) return kIOReturnNoSpace;\n'
        '        IOReturn wireResult = args->structureOutputDescriptor->prepare(kIODirectionIn);\n'
        '        if (wireResult != kIOReturnSuccess) return wireResult;\n'
        '        IOByteCount wrote = args->structureOutputDescriptor->writeBytes(0, data, n);\n'
        '        args->structureOutputDescriptor->complete(kIODirectionIn);\n'
        '        if (wrote != n) return kIOReturnNoSpace;\n'
        '        args->structureOutputDescriptorSize = (uint32_t)n;\n'
        '        return kIOReturnSuccess;\n'
        '    }\n',
        1,
    )

    aks_cls_anchor = 'class AppleKeyStoreUserClient final : public IOUserClient {'
    if patched_aks.count(aks_cls_anchor) != 1:
        raise SystemExit('NativeKeyStoreEvents.cpp class anchor changed')
    patched_aks = patched_aks.replace(
        aks_cls_anchor,
        'static uint32_t sNotifyStateArmed = 0;\n'
        '// AppleKeyStoreState f08daaac: macOS system keychain, not a -uid session.\n'
        'static constexpr int32_t kSystemKeychainHandle = -6;\n' + aks_cls_anchor,
        1,
    )
    gen_aks, aks_flags, aks_report = stage_aks(device, output, patched_aks, expected_aks)

    includes = [output, aks_dir, aes_dir, tree / '.cache/xnu-work/osfmk', tree / '.cache/xnu-work/libkern']
    sources = [
        (gen_aks, aks_flags),
        (gen_aes, ['-DNATIVE_AES_DARWIN26=1']),
        (device / 'package/AppleKeyStoreHooks.cpp', aks_flags),
        (device / 'package/Tb710fuEthernet.cpp', []),
        (device / 'package/Tb710fuCpuFreq.cpp', []),
        (device / 'package/Tb710fuWatchdog.cpp', []),
        (device / 'package/Tb710fuRpmhXnu.cpp', []),
        (device / 'package/Tb710fuIris/Tb710fuIrisPower.cpp', []),
        (device / 'package/Tb710fuIris/Tb710fuIrisClock.cpp', []),
        (device / 'package/Tb710fuIris/Tb710fuIrisHfi.cpp', []),
        (device / 'package/Tb710fuIris/Tb710fuIrisSmmu.cpp', []),
        (device / 'package/Macos27Services.cpp', []),
    ]
    objects = []
    if aks_flags:
        ec_obj, ec_report = compile_aks_ec(tree, device, output, target)
        objects.append(ec_obj)
        aks_report.update(ec_report)
        aks_flags.append('-DTB710FU_AKS_EC=1')
        sources.append((device / 'package/Tb710fuKeybag.cpp', aks_flags))
    for path, extra_flags in sources:
        obj = output / (path.stem + '.o')
        command = adapter.compile_command(cpp_record, path, obj, includes, extra_flags)
        if any('TB710FU_AKS_GRACE_HOST_TEST' in option for option in command):
            raise SystemExit('AKS host fixtures cannot be used for native builds')
        command = ['--target=arm64e-apple-ios27.0' if v.startswith('--target=') else v for v in command]
        result = subprocess.run(command, cwd=cpp_record['directory'], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (output / (path.stem + '.log')).write_text(result.stdout)
        if result.returncode:
            raise SystemExit(f'{path.name}:\n{result.stdout[-6000:]}')
        target.check_object(obj.read_bytes(), path.name)
        if path.name in ('NativeKeyStoreEvents.cpp', 'NativeAES.cpp'):
            init = '__GLOBAL__sub_I_' + path.name
            late = obj.with_suffix('.late.o')
            defer_constructor(obj, late, init)
            target.check_object(late.read_bytes(), path.name + ' deferred')
            if path.name == 'NativeAES.cpp':
                undef = subprocess.check_output(['xcrun', 'nm', '-u', str(late)], text=True)
                bad = [line for line in undef.splitlines()
                       if 'IOAESAccelerator' in line or 'IOCryptoAccelerator' in line]
                if bad:
                    raise SystemExit('Unexpected undefined IOAESAccelerator symbols:\n' + '\n'.join(bad))
            obj = late
        objects.append(obj)

    subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *map(str, objects)], check=True)
    digest = sha(archive)
    (output / 'build-report.json').write_text(json.dumps({
        'archive': str(archive),
        'archive_sha256': digest,
        **aks_report,
        'aes_revision': expected_aes,
        'objects_sha256': {o.name: sha(o) for o in objects},
    }, indent=2) + '\n')

    # Invalidate final XNU link target when archive changes
    link_target = records / 'mach.development.bcm2837.unstripped.noctf'
    stamp = records / '.tb710fu-macos27-services-link-input.json'
    stamp_text = json.dumps({'archive_sha256': digest}, indent=2) + '\n'
    prev = stamp.read_text() if stamp.is_file() else ''
    if prev != stamp_text:
        link_target.unlink(missing_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', dir=records, prefix=stamp.name + '.', delete=False) as tf:
            tmp = Path(tf.name)
            tf.write(stamp_text)
        os.replace(tmp, stamp)
        print(f'TB710FU macOS 27 services archive changed: invalidated {link_target}')
    print(f'TB710FU macOS 27 services archive passed: {archive} ({digest[:12]})')


if __name__ == '__main__':
    main()
