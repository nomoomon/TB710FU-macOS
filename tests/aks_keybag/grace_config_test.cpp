// Standalone host test. Only synthetic DER in memory, no account or device access.
#include "Tb710fuAksGraceConfig.h"
#include <cassert>
#include <initializer_list>

using namespace tb710fu_aks_grace;
using namespace unixnu::aks_refkey;

namespace {
struct Wire {
    uint8_t bytes[kMaxConfigBytes + 1]{};
    size_t size = 0;

    explicit Wire(std::initializer_list<DictEntrySpec> fields) {
        uint8_t pairs[sizeof bytes];
        DerBuf body{pairs, sizeof pairs}, dst{bytes, sizeof bytes};
        for (auto field : fields) {
            DerView entry;
            assert(encodeDictEntry(body, field, entry));
        }
        writeTlv(dst, kTagSet, pairs, body.len);
        assert(dst.ok);
        size = dst.len;
    }
};

void reject(const uint8_t *data, size_t size) {
    ConfigRequest out{kNever, CredentialKind::AcmContext, {data, size}};
    assert(!decodeConfig(data, size, out));
    assert(out.seconds == 0 && out.kind == CredentialKind::None);
    assert(!out.credential.data && !out.credential.len);
}
void reject(const Wire &wire) { reject(wire.bytes, wire.size); }

// Exercise only the wire boundary and error propagation here. The staged
// IOUserClient tests exercise the actual issuer checks and durable store.
struct Backend {
    int32_t copyError = 0, commitError = 0, readError = 0;
    unsigned commits = 0;
    uint32_t saved = 0;
    int32_t copyIn(uint64_t address, uint8_t *dst, size_t size) {
        memcpy(dst, reinterpret_cast<const void *>(address), copyError ? 1 : size);
        return copyError;
    }
    int32_t commitCommand(uint64_t handle, const ConfigRequest &r) {
        assert(handle == 0 || static_cast<uint32_t>(handle) == 0xfffffffdu);
        assert(r.kind == CredentialKind::None && !r.credential.len);
        ++commits;
        if (!commitError) saved = r.seconds;
        return commitError;
    }
    int32_t readCurrent(uint32_t &value) {
        value = saved;
        return readError;
    }
};

void dispatch() {
    Backend b;
    const uint8_t integer[] = {2, 1, 5};
    const Wire wire{{"gp", {integer, sizeof integer}}};
    struct Args {
        uint32_t scalarInputCount, scalarOutputCount;
        const uint64_t *scalarInput;
    };
    uint64_t in[] = {0, reinterpret_cast<uintptr_t>(wire.bytes), wire.size};
    const Args args{3, 0, in};
    assert(setConfiguration(b, Args{2, 0, in}) == kReturnBadArgument);
    assert(setConfiguration(b, Args{3, 1, in}) == kReturnBadArgument);
    assert(setConfiguration(b, Args{3, 0, nullptr}) == kReturnBadArgument);
    in[0] = 0xfffffffeu;
    assert(setConfiguration(b, args) == kReturnNotFound);
    in[0] = 0xfffffffdu;
    in[2] = kMaxConfigBytes + 1;
    assert(setConfiguration(b, args) == kReturnBadArgument);
    in[2] = wire.size - 1;
    assert(setConfiguration(b, args) == kReturnBadArgument);
    in[2] = wire.size;
    b.copyError = -1;
    assert(setConfiguration(b, args) == -1 && b.commits == 0);
    b.copyError = 0;
    b.commitError = -2;
    assert(setConfiguration(b, args) == -2 && b.commits == 1 && b.saved == 0);
    b.commitError = 0;
    in[0] = 0xfffffffffffffffdULL;
    assert(setConfiguration(b, args) == 0 && b.commits == 2 && b.saved == 5);

    uint32_t effective;
    assert(effectiveSeconds(b, effective) == 0 && effective == 5);
    b.saved = 0;
    assert(effectiveSeconds(b, effective) == 0 && effective == 0);
    b.saved = kNever;
    assert(effectiveSeconds(b, effective) == 0 && effective == kNever);
    b.saved = UINT32_MAX;
    assert(effectiveSeconds(b, effective) == kReturnError && effective == 0);
    b.readError = -6;
    effective = kNever;
    assert(effectiveSeconds(b, effective) == -6 && effective == 0);
}
} // namespace

int main() {
    dispatch();
    ConfigRequest out;
    for (uint32_t seconds : {0u, 1u, 127u, 128u, 300u, 3600u, kNever - 1, kNever}) {
        uint8_t encoded[10];
        DerBuf value{encoded, sizeof encoded};
        writeInt(value, seconds);
        const Wire wire{{"gp", value.view()}};
        assert(decodeConfig(wire.bytes, wire.size, out));
        assert(out.seconds == seconds && out.kind == CredentialKind::None);
        assert(!out.credential.data && !out.credential.len);
    }

    const uint8_t integer[] = {2, 1, 5}, octets[] = {4, 2, 0, 0xff};
    const DictEntrySpec gp{"gp", {integer, sizeof integer}};
    const DictEntrySpec p{"p", {octets, sizeof octets}}, acm{"acmh", p.valDer};
    for (auto credential : {p, acm}) {
        for (const Wire &wire : {Wire{gp, credential}, Wire{credential, gp}}) {
            assert(decodeConfig(wire.bytes, wire.size, out));
            assert(out.seconds == 5 && out.credential.len == 2);
            assert(out.kind == (credential.key == p.key ? CredentialKind::Passcode
                                                        : CredentialKind::AcmContext));
            assert(out.credential.data >= wire.bytes && out.credential.data + 2 <= wire.bytes + wire.size);
            assert(!memcmp(out.credential.data, octets + 2, 2));
            for (size_t n = 0; n < wire.size; ++n) reject(wire.bytes, n);
        }
    }
    reject(nullptr, 0);
    reject(nullptr, 1);
    reject(Wire{p});
    reject(Wire{gp, gp});
    reject(Wire{gp, p, p});
    reject(Wire{gp, acm, acm});
    reject(Wire{gp, acm, p});
    reject(Wire{gp, {"other", p.valDer}});
    reject(Wire{gp, {"p", gp.valDer}});
    reject(Wire{{"gp", p.valDer}});
    const uint8_t empty[] = {4, 0}, negative[] = {2, 1, 0xff};
    const uint8_t padded[] = {2, 2, 0, 1}, tooLarge[] = {2, 5, 0, 0x80, 0, 0, 0};
    const uint8_t longLength[] = {2, 0x81, 1, 5}, extra[] = {2, 1, 5, 5, 0};
    reject(Wire{gp, {"acmh", {empty, sizeof empty}}});
    reject(Wire{{"gp", {negative, sizeof negative}}});
    reject(Wire{{"gp", {padded, sizeof padded}}});
    reject(Wire{{"gp", {tooLarge, sizeof tooLarge}}});
    reject(Wire{{"gp", {longLength, sizeof longLength}}});
    reject(Wire{{"gp", {extra, sizeof extra}}});
    Wire trailing{gp};
    reject(trailing.bytes, trailing.size + 1);

    // 4 bytes for SET + 9 for gp + 11 for the p entry and OCTET STRING headers.
    uint8_t payload[kMaxConfigBytes - 24 + 1]{}, encoded[sizeof payload + 4];
    for (size_t n : {sizeof payload - 1, sizeof payload}) {
        DerBuf value{encoded, sizeof encoded};
        writeOctet(value, payload, n);
        const Wire wire{gp, {"p", value.view()}};
        assert(wire.size == n + 24);
        if (wire.size == kMaxConfigBytes) {
            assert(decodeConfig(wire.bytes, wire.size, out));
            assert(out.credential.len == n);
        } else reject(wire);
    }
}
