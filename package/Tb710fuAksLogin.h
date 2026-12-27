// SPDX-License-Identifier: BSD-2-Clause-Patent
// macOS 27.3 (26C5035r) input ABI, referenced from:
// UniXNU/AppleKeyStoreState PR 10, a2792adaff7b216daeeee464578a5e910872b112
// and 6edf30c84439799ef2a70f0bca208677e51fca08 (selectors 9 and 42).
// Device right and handle reference: yzddmr6/onepluspad-2pro-macos
// c5dee36fa8637bc6b558168fc0609f5ae8750547, drivers/common/platform/
// KeyStoreStandIn.cpp:2512-2528,2578-2611. See LICENSE.OnePlusKeyStore.
// TB710FU keeps the original single software bag and its passcode verifier.
// The UID is an admission check, never a separate bag or proof of a password.
// The kernel cannot authenticate an ACM handle as a passcode.
#pragma once

namespace tb710fu_aks_login {

// loginwindow can still be root before LoginDone. Use the calling audit
// session, never the effective UID or the user who opened the connection.
static tb710fu_aks_grace::Session auditSession() {
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    const auto &id = fixture::graceIdentity;
    return {id.auditUid, id.auditAsid};
#else
    proc_t process = current_proc();
    if (!process || proc_task(process) != current_task()) return {};
    audit_token_t token{};
    vfs_context_t context = vfs_context_create(nullptr);
    if (!context) return {};
    const int err = vfs_context_copy_audit_token(context, &token);
    vfs_context_rele(context);
    if (err || token.val[5] != static_cast<uint32_t>(proc_pid(process)) ||
        token.val[7] != static_cast<uint32_t>(proc_pidversion(process))) return {};
    return {token.val[0], token.val[6]};
#endif
}

// Login happens before LoginDone. Check the current calling task, not the
// connection opener or the Settings delegation used by selector 30.
static bool permitted(uint64_t raw) {
    const uint32_t low = static_cast<uint32_t>(raw);
    const uint32_t uid = 0u - low;
    if ((raw >> 32) != 0 && (raw >> 32) != UINT32_MAX) return false;
    if (uid != 3 && (uid < 500 || uid > 0x7fffffffu)) return false;
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    const auto &id = fixture::graceIdentity;
    return id.validSignature && id.platform && id.device && id.pid && id.version &&
           (uid == 3 || uid == id.auditUid);
#else
    proc_t process = current_proc();
    if (!process || !cs_valid(process) || !csproc_get_platform_binary(process)) return false;
    task_t task = proc_task(process);
    if (!task || task != current_task()) return false;
    OSObject *right = IOUserClient::copyClientEntitlement(task, "com.apple.keystore.device");
    const bool granted = right == kOSBooleanTrue;
    if (right) right->release();
    if (!granted || uid == 3) return granted;

    return auditSession().uid == uid;
#endif
}

// Only the new scalar path reaches this method. Derive outside the bag
// mutex and erase the bounded copy before the original unlock operation.
static IOReturn prepare(const IOExternalMethodArguments *args, const KeybagSnapshot &snap,
                        const unixnu::aks_keybag::KeybagCallbacks &cb,
                        unixnu::aks_keybag::PreparedKey &prep) {
    if ((args->scalarInputCount != 3 && args->scalarInputCount != 4) || !args->scalarInput ||
        args->structureInputDescriptor || args->structureInputSize) return kIOReturnBadArgument;
    const uint64_t *in = args->scalarInput;
    if (!permitted(in[0])) return kAksNotPermitted;
    if (!in[1] || !in[2] || in[2] > kMaxPasscodeBytes) return kIOReturnBadArgument;
    uint8_t bytes[kMaxPasscodeBytes];
    const size_t length = static_cast<size_t>(in[2]);
    const bool derived = native_aks_keybag_copyin(in[1], bytes, length) == 0 &&
        unixnu::aks_keybag::KeybagEngine::derivePasscodeKey(cb, bytes, length, snap.salt, snap.kdf, prep);
    unixnu::aks_crypto::wipeMemory(bytes, sizeof bytes);
    return derived ? kIOReturnSuccess : kIOReturnBadArgument;
}

} // namespace tb710fu_aks_login
