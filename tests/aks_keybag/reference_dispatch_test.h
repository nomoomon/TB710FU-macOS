// Included inside user_bag_dispatch_test after the client fixture.
#pragma once
#ifdef TB710FU_AKS_EC
extern "C" void verify_ec_result(size_t, const uint8_t *, const uint8_t *, const uint8_t *, size_t);
namespace reference_test {
using Bytes = std::vector<uint8_t>;
static Bytes dict(std::initializer_list<std::pair<const char *, Bytes>> items) {
    uint8_t out[2048], temp[2048];
    DerBuf b{out, sizeof(out)};
    DictEntrySpec entries[8]{};
    unsigned n = 0;
    for (const auto &item : items) entries[n++] = {item.first, {item.second.data(), item.second.size()}};
    assert(writeSortedDict(b, entries, n, temp, sizeof(temp)));
    return Bytes(out, out + b.len);
}
static Bytes text(const char *s) {
    uint8_t buf[32];
    DerBuf b{buf, sizeof(buf)};
    writeUtf8(b, s);
    return Bytes(buf, buf + b.len);
}
static Bytes integer(int64_t k) {
    uint8_t buf[12];
    DerBuf b{buf, sizeof(buf)};
    writeInt(b, k);
    return Bytes(buf, buf + b.len);
}
static Bytes get(const Bytes &d, const char *key) {
    DerView v{};
    assert(dictFind({d.data(), d.size()}, key, v));
    return Bytes(v.data, v.data + v.len);
}
static Bytes octets(const Bytes &d) {
    DerView v{};
    assert(readExactTlv({d.data(), d.size()}, kTagOctet, v));
    return Bytes(v.data, v.data + v.len);
}
static Bytes call(Client &client, uint64_t h, const Bytes &d, bool allowed, bool descriptor = false) {
    IOMemoryDescriptor in{}, out{};
    assert(d.size() <= sizeof(in.bytes));
    IOExternalMethodArguments a{&h, 1};
    if (descriptor) {
        memcpy(in.bytes, d.data(), d.size());
        in.length = d.size();
        a.structureInputDescriptor = &in;
        a.structureOutputDescriptor = &out;
    } else {
        a.structureInput = d.data();
        a.structureInputSize = uint32_t(d.size());
        a.structureOutput = out.bytes;
        a.structureOutputSize = sizeof(out.bytes);
    }
    auto rc = client.call(43, a);
    if (!allowed) { assert(rc != kIOReturnSuccess); return {}; }
    assert(rc == kIOReturnSuccess);
    if (descriptor) assert(in.prepared == 1 && in.completed == 1 && out.prepared == 1 && out.completed == 1);
    return Bytes(out.bytes, out.bytes + (descriptor ? a.structureOutputDescriptorSize : a.structureOutputSize));
}
static void exercise(Client &a, Client &b, Client &local, Client &admin, Corpus &data, bool reload) {
    const Bytes yes{1, 1, 1};
    const auto ed = dict({{"acl", dict({{"osgn", yes}, {"ock", yes}, {"odel", yes}})}});
    auto create = [&](int type, const Bytes &policy, int options = 16) {
        return dict({{"o", text("oc")}, {"bc", integer(0x40000007)}, {"kt", integer(type)},
                     {"ed", policy}, {"rko", integer(options)}});
    };
    call(local, session, create(4, ed), false);
    call(a, bob, create(4, ed), false);
    call(a, alice, create(6, ed), false);
    call(a, alice, create(4, ed, 0x40), false);
    call(a, alice, create(4, dict({{"acl", dict({{"prp", yes}})}})), false);
    call(a, alice, create(4, dict({{"acl", dict({{"osgn", Bytes{1,1,0}}})}})), false);
    local.id.sikAccess = true;
    call(local, uint64_t(-6), create(4, ed), false);
    call(local, session, create(4, ed), true);
    local.id.sikAccess = false;
    for (auto &saved : data.ec) {
        const size_t width = &saved == &data.ec[0] ? 32 : 48;
        const auto request = create(width == 32 ? 4 : 7, ed);
        if (!reload) {
            auto blob = call(a, system, request, true, true);
            assert(blob.size() < sizeof(saved.bytes));
            saved.size = uint32_t(blob.size());
            memcpy(saved.bytes, blob.data(), blob.size());
        }
        assert(saved.size && saved.size < sizeof(saved.bytes));
        Bytes blob(saved.bytes, saved.bytes + saved.size);
        assert(get(blob, "ed") == ed);
        auto rk = get(blob, "rk"), point = get(rk, "pub"), pub = octets(point);
        assert(pub.size() == 1 + width * 2 && pub[0] == 4);
        Bytes digest(width + 2, 0x35);
        digest[0] = 4; digest[1] = uint8_t(width);
        auto sign = [&](const Bytes &key) {
            return dict({{"o", text("osgn")}, {"rk", key}, {"d", digest}});
        };
        auto sig = octets(call(a, session, sign(blob), true));
        verify_ec_result(width, pub.data(), digest.data() + 2, sig.data(), sig.size());
        call(a, alice, dict({{"o", text("ovk")}, {"rk", blob}}), true);
        call(b, alice, sign(blob), false);
        call(local, alice, sign(blob), false);
        call(a, uint64_t(-6), sign(blob), false);
        auto altered = blob;
        altered.back() ^= 1;
        call(a, alice, sign(altered), false);
        call(a, alice, sign(dict({{"rk", rk}})), false);
        auto peer = call(a, alice, request, true);
        auto other = get(get(peer, "rk"), "pub");
        auto agree = [&](const Bytes &key, const Bytes &p) {
            return dict({{"o", text("ock")}, {"rk", key}, {"pub", p}});
        };
        auto secret = octets(call(a, alice, agree(blob, other), true));
        assert(secret.size() == width && octets(call(a, session, agree(peer, point), true)) == secret);
        auto ciphertext = octets(get(rk, "pd"));
        uint64_t input[]{alice, 7};
        uint8_t output[256];
        IOExternalMethodArguments unwrap{input, 2, nullptr, 0, output, sizeof(output),
                                        nullptr, 0, ciphertext.data(), uint32_t(ciphertext.size())};
        assert(a.call(11, unwrap) != kIOReturnSuccess);
        assert(!admin.scalar(13, {alice}));
        call(a, alice, sign(blob), false);
        assert(!admin.scalar(12, {alice, 0, 0}));
    }
}
} // namespace reference_test
#endif
