// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included in the verified AppleKeyStoreState translation unit by stage_aks.
// macOS 26C5035r passes DER buffers by address for 74, 76 and 84/3, but
// supplies an inline structure for 85. Only the directory service stores
// the returned token. This adapter never writes a keybag or changes a password.
namespace tb710fu_fv {
using unixnu::aks_refkey::DerView;
using unixnu::aks_crypto::wipeMemory;
using unixnu::aks_crypto::ctEqual;
using unixnu::aks_crypto::hmacSha256;
constexpr uint32_t kUnbound = 0x55415855u; // UXAU
constexpr uint32_t kBound   = 0x42415855u; // UXAB
constexpr uint32_t kUnboundFlag = 1u << 27;
constexpr size_t kHeader = 4 + 32;
static_assert(kVerifierPayloadBytes == kHeader + 32);

template <size_t Size> struct Secret {
    uint8_t bytes[Size] = {};
    ~Secret() { wipeMemory(bytes, sizeof bytes); }
};

// The order is the on-wire order, not the order of the backwards DER writer.
static bool fields(DerView input, DerView *parts, unsigned count) {
    using namespace unixnu::aks_refkey;
    DerView seq;
    if (!readExactTlv(input, kTagSeq, seq)) return false;
    for (unsigned i = 0; i < count; ++i) {
        size_t size = 0;
        uint8_t tag = 0;
        if (!readTlv(seq, tag, parts[i], size) || tag != kTagOctet) return false;
        seq = {seq.data + size, seq.len - size};
    }
    return seq.len == 0;
}

struct Request {
    Secret<kMaxFvDerInBytes> storage;
    DerView part[4];
    bool read(const uint64_t *addressAndSize, unsigned count) {
        const uint64_t n = addressAndSize[1];
        return addressAndSize[0] && n && n <= sizeof storage.bytes &&
            !native_aks_keybag_copyin(addressAndSize[0], storage.bytes, static_cast<size_t>(n)) &&
            fields({storage.bytes, static_cast<size_t>(n)}, part, count);
    }
};

static bool authentic(DerView value, uint32_t type, const uint8_t *key) {
    if (value.len != kVerifierPayloadBytes || unixnu::aks_refkey::loadLe32(value.data) != type)
        return false;
    Secret<32> tag;
    hmacSha256(key, 32, value.data, kHeader, tag.bytes);
    return ctEqual(tag.bytes, value.data + kHeader, sizeof tag.bytes);
}

static IOReturn state(const IOExternalMethodArguments *args, uint32_t &kind, uint32_t &flags) {
    DerView input{static_cast<const uint8_t *>(args->structureInput), args->structureInputSize};
    DerView query[2];
    // Other blob queries (e.g. verifier records) retain their original type.
    if (!fields(input, query, 2)) return kIOReturnSuccess;
    const DerView token = query[1];
    if (token.len < 4) return kIOReturnSuccess;
    const uint32_t type = unixnu::aks_refkey::loadLe32(token.data);
    // UXAT authenticates an ID but does not authenticate a binding state.
    if (type == kAccessTokenMagic) return kAksNotPermitted;
    if (type != kBound && type != kUnbound) return kIOReturnSuccess;
    Secret<32> key;
    if (!deviceKey(key.bytes)) return kAksError;
    if (!authentic(token, type, key.bytes)) return kAksNotPermitted;
    kind = 1;
    flags = type == kUnbound ? kUnboundFlag : 0;
    return kIOReturnSuccess;
}

// Upstream UXFV authenticates the random verifier ID, not the supplied
// secret. Pair the two calls on this client without retaining the secret
// or altering the verifier persisted by APFS.
struct Proof {
    uint8_t key[32] = {};
    uint8_t tag[32] = {};
    bool valid = false;
    void erase() { wipeMemory(this, sizeof *this); }
    ~Proof() { erase(); }
    void compute(DerView secret, const uint8_t *verifier, uint8_t *out) const {
        Secret<kVerifierPayloadBytes + kMaxPasscodeBytes> pair;
        memcpy(pair.bytes, verifier, kVerifierPayloadBytes);
        memcpy(pair.bytes + kVerifierPayloadBytes, secret.data, secret.len);
        hmacSha256(key, sizeof key, pair.bytes, kVerifierPayloadBytes + secret.len, out);
    }
};

struct Pending {
    Proof proof;
    void clear() {
        KeybagLockGuard guard;
        proof.erase();
    }

    IOReturn publishVerifier(IOExternalMethodArguments *args, const uint8_t *der, size_t size) {
        Proof next;
        Request req;
        const uint64_t *in = args->scalarInput + 1;
        if ((in[0] || in[1]) && req.read(in, 3) && req.part[1].len &&
            req.part[1].len <= kMaxPasscodeBytes && req.part[2].len == 16) {
            if (!refKeyRandomBytes(next.key, sizeof next.key)) return kAksError;
            next.compute(req.part[1], der + 4, next.tag);
            next.valid = true;
        }
        IOReturn rc = writeOutput(args, der, size);
        KeybagLockGuard guard;
        proof.erase();
        if (rc == kIOReturnSuccess) proof = next;
        return rc;
    }

    IOReturn issue(IOExternalMethodArguments *args, bool bind) {
        Request req;
        if (!req.read(args->scalarInput + (bind ? 2 : 0), 4)) return kIOReturnBadArgument;
        const DerView context = req.part[0], secret = req.part[1];
        const DerView verifier = req.part[2], source = req.part[3];
        if (context.len != (bind ? 0u : 24u) || source.len != (bind ? kVerifierPayloadBytes : 16u))
            return kIOReturnBadArgument;
        const bool unbound = !bind && !secret.len && !verifier.len;
        Secret<32> key;
        if (!deviceKey(key.bytes)) return kAksError;
        if (bind && !authentic(source, kUnbound, key.bytes)) return kAksNotPermitted;
        if (!unbound) {
            if (!secret.len || secret.len > kMaxPasscodeBytes ||
                !authentic(verifier, kVerifierMagic, key.bytes)) return kAksNotPermitted;
            KeybagLockGuard guard;
            if (!gKeybag.isInitialized() || gKeybag.isCorrupted() || !proof.valid)
                return kAksNotPermitted;
            Secret<32> actual;
            proof.compute(secret, verifier.data, actual.bytes);
            const bool matches = ctEqual(actual.bytes, proof.tag, sizeof proof.tag);
            proof.erase();
            if (!matches) return kAksNotPermitted;
        }

        // Preserve the provider's 68-byte authenticated envelope. A bound
        // identifier commits to both the original token (or host UUID for
        // direct creation) and the exact authenticated verifier.
        Secret<80> output;
        uint8_t *der = output.bytes;
        der[0] = 0x30; der[1] = bind ? 70 : 78;
        der[2] = 4; der[3] = kVerifierPayloadBytes;
        uint8_t *payload = der + 4;
        unixnu::aks_crypto::storeLe32(payload, unbound ? kUnbound : kBound);
        if (unbound) {
            if (!refKeyRandomBytes(payload + 4, 32)) return kAksError;
        } else {
            Sha256 hash;
            hash.update(source.data, source.len);
            hash.update(verifier.data, verifier.len);
            hash.final(payload + 4);
        }
        hmacSha256(key.bytes, 32, payload, kHeader, payload + kHeader);
        if (bind) return writeOutput(args, der, 72);
        der[72] = 4; der[73] = 0;
        der[74] = 4; der[75] = 4;
        return writeOutput(args, der, sizeof output.bytes);
    }
};
} // namespace tb710fu_fv
