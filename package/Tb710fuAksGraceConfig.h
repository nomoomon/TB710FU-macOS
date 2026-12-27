// SPDX-License-Identifier: BSD-2-Clause-Patent
// Wire format reference (see LICENSE.OnePlusKeyStore):
// https://github.com/yzddmr6/onepluspad-2pro-macos/blob/c5dee36fa8637bc6b558168fc0609f5ae8750547/drivers/common/platform/KeyStoreStandIn.cpp
// Lines 125-130, 1541-1592 and 2821-2864 describe the configuration request.
// TB710FU uses the pinned AppleKeyStoreState DER reader and keeps selector 31's
// existing encoder. Both selectors use seconds, with 0 immediate and kNever off.
#pragma once

#include "NativeKeyStoreRefKey.h"
#include "Tb710fuAksGrace.h"

namespace tb710fu_aks_grace {

constexpr size_t kMaxConfigBytes = 1024;
enum class CredentialKind : uint8_t { None, Passcode, AcmContext };

struct ConfigRequest {
    uint32_t seconds = 0;
    CredentialKind kind = CredentialKind::None;
    unixnu::aks_refkey::DerView credential{};
};

// Selector 30 only. The credential borrows the caller's bounded kernel copy.
// Consume it synchronously and wipe the backing buffer on every exit. The
// reference cannot verify ACM contexts (lines 2557-2563). A well-formed blob
// or platform binary alone proves no authorization. The caller must enforce
// session identity, authorization for the change and managed policy separately.
inline bool decodeConfig(const uint8_t *der, size_t size, ConfigRequest &out) {
    using namespace unixnu::aks_refkey;
    out = {};
    DerView body;
    if (size > kMaxConfigBytes || !readExactTlv({der, size}, kTagSet, body)) return false;

    ConfigRequest request;
    bool haveSeconds = false;
    // Accept either field order. Reject duplicate fields and mixed credentials.
    // Walking at most two usable fields avoids a general dictionary's key array.
    while (body.len) {
        uint8_t tag = 0;
        size_t length = 0;
        DerView pair, key;
        if (!readTlv(body, tag, pair, length) || tag != kTagSeq) return false;
        body = {body.data + length, body.len - length};

        if (!readTlv(pair, tag, key, length) || tag != kTagUtf8) return false;
        const DerView value{pair.data + length, pair.len - length};
        if (strEq(key, "gp")) {
            int64_t seconds = 0;
            if (haveSeconds || !readInt(value, seconds) || seconds < 0 || seconds > kNever)
                return false;
            request.seconds = static_cast<uint32_t>(seconds);
            haveSeconds = true;
        } else {
            if (request.kind != CredentialKind::None) return false;
            if (strEq(key, "p")) request.kind = CredentialKind::Passcode;
            else if (strEq(key, "acmh")) request.kind = CredentialKind::AcmContext;
            else return false;
            if (!readExactTlv(value, kTagOctet, request.credential) || !request.credential.len)
                return false;
        }
    }
    if (!haveSeconds) return false;
    out = request;
    return true;
}

// Selector 30 receives three scalars (device bag, user address, byte count).
// Only the backend can authorize the actual issuer and publish a command
// after durable verification. No credential view may outlive this call.
template <class Backend, class Args>
int32_t setConfiguration(Backend &backend, const Args &args) {
    using namespace unixnu::aks_refkey;
    if (args.scalarInputCount != 3 || !args.scalarInput || args.scalarOutputCount)
        return kReturnBadArgument;
    const uint64_t handle = args.scalarInput[0];
    // AKS DeviceHandle (-3) can arrive as a zero- or sign-extended int32_t.
    if (handle != 0 && handle != 0xfffffffdu && handle != 0xfffffffffffffffdULL)
        return kReturnNotFound;
    const uint64_t address = args.scalarInput[1], length = args.scalarInput[2];
    if (!address || !length || length > kMaxConfigBytes) return kReturnBadArgument;

    struct Input {
        uint8_t bytes[kMaxConfigBytes];
        ~Input() { unixnu::aks_refkey::wipeBytes(bytes, sizeof bytes); }
    } input;
    const int32_t rc = backend.copyIn(address, input.bytes, static_cast<size_t>(length));
    if (rc) return rc;
    ConfigRequest request;
    if (!decodeConfig(input.bytes, static_cast<size_t>(length), request)) return kReturnBadArgument;
    return backend.commitCommand(handle, request);
}

// Selectors 31 and 8 share the same setting supplied by macOS. The lock
// state machine separately prevents a pending deadline from being extended.
// Propagate errors to the getter and leave zero for immediate locking.
template <class Backend>
int32_t effectiveSeconds(Backend &backend, uint32_t &out) {
    using namespace unixnu::aks_refkey;
    out = 0;
    uint32_t saved = UINT32_MAX;
    const int32_t rc = backend.readCurrent(saved);
    if (rc) return rc;
    if (saved > kNever) return kReturnError;
    out = saved;
    return kReturnSuccess;
}

} // namespace tb710fu_aks_grace
