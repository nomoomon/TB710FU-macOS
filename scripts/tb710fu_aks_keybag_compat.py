# SPDX-License-Identifier: BSD-2-Clause-Patent
# Copyright (c) 2026, NativeKeyStoreEvents contributors. All rights reserved.
# License terms and disclaimer: package/LICENSE.OnePlusKeyStore
"""Stage the class and envelope fixes from UniXNU/AppleKeyStoreState PR #10.

Source: https://github.com/UniXNU/AppleKeyStoreState/pull/10
Base f08daaacce161c5eb462c5fc29fc3aded248e1a9, NativeKeyStoreKeybag.h.
Apply ec6b33fb8d749d9302d1843809798fadae3d3de9 and
92c5580977106e923b4ba6cf4b9c48564b2f57b7 only. Full PR head header SHA-256:
5cb5568d511107dfd4d29dbc85552cd9f458b4fa5d6f6daf06d450e1b5d10718.
Omit f8e849a6d811420ed4bb25324364f833d147789c. TB710FU uses calendar
seconds and keeps the original deadline, failure count and slot layout.

Old drivers cannot read newly written v2 envelopes. As in the PR, v1 uses
its original class slots, including D for 9. Slot B stays in memory after
first unlock for v1 ck, with class 2 denied by both locked entry points.
"""

from hashlib import sha256

BASE_SHA256 = "32382132a381b690c9d99a1d6ad1328d8fc3727afd5b54365f4fa8c7d6682a60"
ADAPTED_SHA256 = "cbabf02eba80d67949bcc57d52a9a2aa94f1c29556c767f13fe3ebcece1e8b1a"

# Inclusive line ranges in the exact base, replaced with verbatim PR excerpts.
# Work backwards so line coordinates stay relative to the verified input.
_HUNKS = (
    (47, 60, """\
// Protection classes (AppleKeyStore numeric class IDs mapped onto 5 internal slots).
enum ClassIndex : uint32_t {
    kIdxA = 0,  // Complete / WhenUnlocked (1, 6, 9) - unavailable while locked
    kIdxB = 1,  // CompleteUnlessOpen (2) - unwrap denied while locked
    kIdxC = 2,  // AfterFirstUnlock (3, 7, 10) - unlocked after first unlock since boot
    kIdxD = 3,  // Always (4, 5, 8, 11) - always unlocked once loaded
    kIdxP = 4,  // WhenPasscodeSetThisDeviceOnly (12) - requires passcode, locked when locked
    kNumClasses = 5,
};

// Keychain classes from keyclass_t; the "u" variants are ThisDeviceOnly.
constexpr uint32_t kKeyClassAk = 6u;
constexpr uint32_t kKeyClassCk = 7u;
constexpr uint32_t kKeyClassDk = 8u;
constexpr uint32_t kKeyClassAku = 9u;
constexpr uint32_t kKeyClassCku = 10u;
constexpr uint32_t kKeyClassDku = 11u;
"""),
    (85, 85, """\
constexpr uint8_t kWrapVersion = 2u;
constexpr uint8_t kWrapVersion1 = 1u;         // read only: wrapped with mapVersion1Class()
"""),
    (113, 122, """\
inline bool mapProtectionClass(uint32_t rawClass, ClassIndex &outIdx) {
    switch (rawClass) {
    case 1u: case kKeyClassAk: case kKeyClassAku: outIdx = kIdxA; return true;
    case 2u: outIdx = kIdxB; return true;
    case 3u: case kKeyClassCk: case kKeyClassCku: outIdx = kIdxC; return true;
    case 4u: case 5u: case kKeyClassDk: case kKeyClassDku: outIdx = kIdxD; return true;
    case kKeyClassAkpu: outIdx = kIdxP; return true;
    default: return false;
    }
}

// Not migrated to the current table: a version 1 blob is only readable with the class key that wrapped it.
inline bool mapVersion1Class(uint32_t rawClass, ClassIndex &outIdx) {
    switch (rawClass) {
    case 7u: outIdx = kIdxB; return true;
    case 8u: outIdx = kIdxC; return true;
    case 9u: outIdx = kIdxD; return true;
    case kKeyClassCku: case kKeyClassDku: return false;
    default: return mapProtectionClass(rawClass, outIdx);
    }
}
"""),
    (312, 321, """\
    void lockVolatileClassesLocked() {
        // Class A and P keys are wiped from RAM while locked; C and D remain available after first unlock. B is not wiped:
        // version 1 wrapped AfterFirstUnlock items (ck) with it. classAvailable() closes class 2 instead.
        aks_crypto::wipeMemory(classKey_[kIdxA], kKeyBytes);
        aks_crypto::wipeMemory(classKey_[kIdxP], kKeyBytes);
        classLoaded_[kIdxA] = false;
        classLoaded_[kIdxP] = false;
        aks_crypto::wipeMemory(masterKey_, sizeof masterKey_);
    }

    bool classAvailable(ClassIndex idx, uint32_t rawClass) const {
        return classLoaded_[idx] && !(locked_ && rawClass == 2u);
    }
"""),
    (843, 843, """\
        if (!classAvailable(idx, rawClass)) return kStatusNotPermitted;
"""),
    (877, 882, """\
        if (!isKeybagBlob(blob, blobLen)) return kStatusError;
        ClassIndex idx;
        if (!(blob[4] == kWrapVersion1 ? mapVersion1Class(rawClass, idx) : mapProtectionClass(rawClass, idx))) {
            return kStatusNotFound;
        }
        if (blob[5] != static_cast<uint8_t>(rawClass & 0xffu)) return kStatusError;
        if (idx == kIdxP && !hasPasscode_) return kStatusNotFound;
        if (!classAvailable(idx, rawClass)) return kStatusNotPermitted;
"""),
    (910, 910, """\
               aks_crypto::loadLe32(blob) == kWrapMagic &&
               (blob[4] == kWrapVersion || blob[4] == kWrapVersion1);
"""),
)


def adapt_keybag_header(header_text: str) -> str:
    """Return a staged copy without touching the pinned source tree."""
    if sha256(header_text.encode("utf-8")).hexdigest() != BASE_SHA256:
        raise SystemExit("unexpected NativeKeyStoreKeybag.h input for PR #10")
    lines = header_text.splitlines(keepends=True)
    for first, last, replacement in reversed(_HUNKS):
        lines[first - 1:last] = [replacement]
    result = "".join(lines)
    if sha256(result.encode("utf-8")).hexdigest() != ADAPTED_SHA256:
        raise SystemExit("unexpected NativeKeyStoreKeybag.h output for PR #10")
    return result
