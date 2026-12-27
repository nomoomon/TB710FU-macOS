# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Add UID-scoped UXKW v3 methods to the staged f08daaac KeybagEngine."""

from hashlib import sha256


# R13 after the PR #10 compatibility and per-instance slot scratch adaptations.
_BASE = "485a8f7667fcf53e617c4eb279619c686409149b26f3bda61691b946839f307c"

_DERIVE = """\
private:
    // SP 800-108 counter mode, one HMAC-SHA256 block. sizeof(label) includes
    // the separator. The caller has already authorized the UID and checked
    // class availability while holding the device bag lock.
    static constexpr uint8_t kUserWrapVersion = 3u;
    void deriveUserKek(ClassIndex idx, uint32_t uid, uint32_t rawClass, uint8_t *kek) const {
        static_assert(kKeyBytes == 32u, "UXKW v3 requires a 256-bit KEK");
        static constexpr char label[] = "TB710FU UXKW v3 user KEK";
        uint8_t input[4u + sizeof(label) + 12u];
        aks_crypto::storeBe32(input, 1u);
        memcpy(input + 4u, label, sizeof(label));
        uint8_t *context = input + 4u + sizeof(label);
        aks_crypto::storeBe32(context, uid);
        aks_crypto::storeBe32(context + 4u, rawClass);
        aks_crypto::storeBe32(context + 8u, 256u);
        aks_crypto::hmacSha256(classKey_[idx], kKeyBytes, input, sizeof(input), kek);
        aks_crypto::wipeMemory(input, sizeof(input));
    }

public:
"""


def adapt_user_keys(header: str, device) -> str:
    """Reuse the verified envelope code, leaving system v1/v2 methods intact."""
    header = header.replace("\r\n", "\n")
    if sha256(header.encode("utf-8")).hexdigest() != _BASE:
        raise SystemExit("unexpected staged keybag header for UXKW v3")

    def unique(text, anchor):
        if text.count(anchor) != 1:
            raise SystemExit(f"unexpected UXKW v3 anchor: {anchor[:72]}")
        return text.index(anchor)

    start = unique(header, "    int32_t wrapKey(uint32_t rawClass,")
    end = unique(header, "    static bool isKeybagBlob(")
    # Work on a copy only. All original class checks, padding, length checks,
    # output handling and plaintext erasure apply to the user operations too.
    methods = header[start:end]

    def change(before, after):
        nonlocal methods
        unique(methods, before)
        methods = methods.replace(before, after, 1)

    change("int32_t wrapKey(uint32_t rawClass,", "int32_t wrapUserKey(uint32_t uid, uint32_t rawClass,")
    change("unwrapKey(uint32_t rawClass,", "unwrapUserKey(uint32_t uid, uint32_t rawClass,")
    change("out[4] = kWrapVersion;", "out[4] = kUserWrapVersion;")
    change("if (!isKeybagBlob(blob, blobLen)) return kStatusError;",
           "if (aks_crypto::loadLe32(blob) != kWrapMagic || blob[4] != kUserWrapVersion ||\n"
           "            blob[6] != 0u || blob[7] != 0u) return kStatusError;")
    change("if (!(blob[4] == kWrapVersion1 ? mapVersion1Class(rawClass, idx) : mapProtectionClass(rawClass, idx))) {",
           "if (!mapProtectionClass(rawClass, idx)) {")

    # Limit the lifetime of the derived KEK to the RFC 3394 call, including
    # failures. No exit or status translation between the call and the wipe.
    derive = ("uint8_t kek[kKeyBytes];\n"
              "        deriveUserKek(idx, uid, rawClass, kek);\n        ")
    wipe = "aks_crypto::wipeMemory(kek, sizeof kek);"
    wrap = "const bool ok = aks_crypto::aes256KeyWrap(classKey_[idx], buf, paddedLen, out + kWrapHeaderBytes);"
    change(wrap, derive + wrap.replace("classKey_[idx]", "kek") + "\n        " + wipe)
    change("if (!aks_crypto::aes256KeyUnwrap(classKey_[idx], blob + kWrapHeaderBytes, wrappedLen, buf)) {",
           derive + "const bool ok = aks_crypto::aes256KeyUnwrap(kek, blob + kWrapHeaderBytes, wrappedLen, buf);\n"
           "        " + wipe + "\n        if (!ok) {")
    return header[:end] + _DERIVE + methods + header[end:]
