// Host-only synthetic save/reload, using the actual staged externalMethod.
#pragma once
namespace login_dispatch_test {
using namespace fixture;
using namespace unixnu::aks_refkey;
constexpr uint32_t changed = 0xe3ffd00d, first = 0xe3ffd00f;
constexpr uint64_t bag = uint64_t(-3);
constexpr uint32_t classes[] = {2, 6, 7, 8, 9, 10, 11, 12};
struct Envelope { uint8_t bytes[96]{}; uint32_t size{}; };

static void notices(std::initializer_list<uint32_t> expected) {
    drainNotices();
    assert(messageCount == expected.size());
    unsigned i = 0;
    for (auto type : expected) assert(messages[i++] == type);
    messageCount = 0;
}

static void state(IOUserClient *c, uint32_t sls, bool sinceBoot, uint32_t failures) {
    bool has = false, locked = false;
    uint32_t failed = 0, blocked = 0;
    native_aks_query_keybag_state(&has, &locked, &failed, &blocked);
    assert(has && locked == (sls == 1) && failed == failures && !blocked);
    for (uint64_t h : {bag, uint64_t(-6)}) {
        uint64_t flags = 0;
        IOExternalMethodArguments get{&h, 1, &flags, 1};
        assert(c->externalMethod(7, &get) == kIOReturnSuccess && get.scalarOutputCount == 1);
        assert(flags == ((locked ? 1u : 0u) | (sinceBoot ? 4u : 0u)));
        for (unsigned sel : {17u, 35u, 142u}) {
            uint8_t out[384]{};
            IOExternalMethodArguments args{&h, 1, nullptr, 0, out, sizeof out};
            assert(c->externalMethod(sel, &args) == kIOReturnSuccess);
            DerView dict{out, args.structureOutputSize}, item;
            int64_t n;
            assert(dictFind(dict, "ss", item) && readInt(item, n) && uint64_t(n) == flags);
            assert(dictFind(dict, "sls", item) && readInt(item, n) && n == sls);
            if (sel == 142) assert(dictFind(dict, "sfa", item) && readInt(item, n) && n == failures);
        }
    }
}

static void exercise(const uint8_t *sample, uint32_t length, const char *mode) {
    auto is = [&](const char *s) { return !strcmp(mode, s); };
    const bool baseline = is("login-baseline"), rollback = is("login-rollback");
    const bool oldInput = baseline || is("login-legacy");
    graceIdentity = {501, 1001, 501, 1001, true, true, false, true, true};
    IOService *dev = native_keyevents_allocate();
    assert(dev && dev->start(nullptr));
    IOUserClient *c = nullptr;
    assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &c) == kIOReturnSuccess);
    auto close = [&] {
        assert(c->clientClose() == kIOReturnSuccess);
        c->release();
        dev->stop(nullptr);
        drainNotices();
        assert(dev->refs == 1);
        dev->release();
    };
    Envelope corpus[sizeof classes / sizeof *classes]{};
    uint8_t data[32]{};
    for (unsigned i = 0; i < sizeof data; ++i) data[i] = uint8_t(i + 1);
    if (is("login-save")) {
        assert(native_aks_set_passcode_kernel(nullptr, 0, sample, length,
                                             unixnu::aks_keybag::kKdfPbkdf2Sha256) == 0);
        assert(writes && syncs && size == sizeof image);
        unsigned index = 0;
        for (auto cls : classes) {
            auto &entry = corpus[index++];
            uint64_t in[] = {bag, cls}, out = 0;
            IOExternalMethodArguments args{in, 2, &out, 1, entry.bytes, sizeof entry.bytes, nullptr, 0,
                                           data, sizeof data};
            auto rc = c->externalMethod(10, &args);
            if (unixnu::aks_keybag::kWrapVersion == 1 && (cls == 10 || cls == 11)) {
                assert(rc == unixnu::aks_keybag::kStatusNotFound);
                continue;
            }
            assert(rc == kIOReturnSuccess && out == cls);
            entry.size = args.structureOutputSize;
            assert(entry.size > 8 && entry.size <= sizeof entry.bytes && !memcmp(entry.bytes, "UXKW", 4));
            assert(entry.bytes[4] == unixnu::aks_keybag::kWrapVersion && entry.bytes[5] == cls);
        }
        assert(fwrite(image, 1, sizeof image, stdout) == sizeof image);
        assert(fwrite(corpus, 1, sizeof corpus, stdout) == sizeof corpus);
        close();
        return;
    }
    assert(fread(corpus, 1, sizeof corpus, stdin) == sizeof corpus);
    assert(getc(stdin) == EOF);
    enum Phase { Cold, Awake, Relocked };
    auto readData = [&](Phase phase) {
        unsigned index = 0;
        for (auto cls : classes) {
            auto &entry = corpus[index++];
            if (oldInput && (cls == 10 || cls == 11)) { assert(!entry.size); continue; }
            assert(entry.size > 8 && entry.size <= sizeof entry.bytes && entry.bytes[4] == (oldInput ? 1 : 2));
            uint64_t in[] = {bag, cls};
            uint8_t plain[64]{};
            IOExternalMethodArguments args{in, 2, nullptr, 0, plain, sizeof plain, nullptr, 0, entry.bytes, entry.size};
            auto rc = c->externalMethod(11, &args);
            const bool available = cls == 8 || (oldInput && cls == 9) ||
                                   (!baseline && (cls == 7 || cls == 10 || cls == 11));
            if (!rollback && (phase == Awake || (phase == Relocked && available))) {
                assert(rc == kIOReturnSuccess && args.structureOutputSize == sizeof data);
                assert(!memcmp(plain, data, sizeof data));
            } else {
                assert(rc != kIOReturnSuccess);
                for (auto byte : plain) assert(byte == 0);
            }
        }
    };
    auto scalar = [&](uint32_t count, const uint8_t *p, uint32_t n, uint64_t acm = 0, uint64_t h = bag) {
        uint64_t in[] = {h, reinterpret_cast<uintptr_t>(p), n, acm};
        IOExternalMethodArguments args{in, count};
        return c->externalMethod(9, &args);
    };
    auto operation = [&](uint32_t selector, bool original = false) {
        uint64_t handle = bag;
        IOExternalMethodArguments args{&handle, 1};
        if (original) { args.structureInput = sample; args.structureInputSize = length; }
        return c->externalMethod(selector, &args);
    };
    auto verify = [&](bool acm) {
        assert(length == 4);
        uint8_t packed[8] = {4};
        memcpy(packed + 4, sample, length);
        if (acm) packed[4] ^= 1; // synthetic opaque item, no real ACM context
        uint64_t in[] = {bag, 0, reinterpret_cast<uintptr_t>(packed), sizeof packed, acm};
        IOExternalMethodArguments args{in, 5};
        return c->externalMethod(42, &args);
    };
    notices({});
    state(c, 1, false, 0);
    readData(Cold);
    if (rollback) {
        assert(operation(9, true) == kIOReturnSuccess);
        state(c, 0, true, 0);
        readData(Awake); // authenticated R10 cannot interpret v2 envelopes
        close();
        return;
    }
    assert(scalar(3, nullptr, 0) != kIOReturnSuccess && scalar(4, nullptr, 0) != kIOReturnSuccess);
    const auto before = writes;
    assert(scalar(4, sample, length, 1) != kIOReturnSuccess && writes == before);
    const auto verifyResult = verify(true);
    if (baseline) {
        assert(verifyResult == unixnu::aks_keybag::kStatusWrongPasscode && writes > before);
        assert(scalar(3, sample, length) != kIOReturnSuccess && scalar(4, sample, length) != kIOReturnSuccess);
        state(c, 1, false, 1);
        readData(Cold);
        assert(operation(9, true) == kIOReturnSuccess);
        state(c, 0, true, 0);
        readData(Awake);
        assert(operation(32) == kIOReturnSuccess);
        readData(Relocked);
        notices({});
        close();
        return;
    }
    assert(uint32_t(verifyResult) == 0xe00002c7u && writes == before);
    assert(verify(false) == kIOReturnSuccess);
    state(c, 1, false, 0);
    const auto identity = graceIdentity;
    for (auto right : {&GraceIdentity::validSignature, &GraceIdentity::platform, &GraceIdentity::device}) {
        graceIdentity.*right = false;
        assert(scalar(3, sample, length) != kIOReturnSuccess);
        graceIdentity = identity;
    }
    assert(scalar(3, sample, length, 0, uint64_t(-502)) != kIOReturnSuccess);
    denyCopy = true;
    assert(scalar(3, sample, length) == kIOReturnBadArgument);
    denyCopy = false;
    assert(scalar(3, sample, unixnu::aks_keybag::kMaxPasscodeBytes + 1) == kIOReturnBadArgument);
    assert(scalar(3, nullptr, length) == kIOReturnBadArgument);
    assert(writes == before);
    for (unsigned n : {3u, 4u}) {
        assert(scalar(n, sample, length - 1) == unixnu::aks_keybag::kStatusWrongPasscode);
        state(c, 1, false, n - 2);
        const auto count = writes;
        assert(uint32_t(scalar(4, sample, length, 1)) == 0xe00002c7u);
        assert(uint32_t(verify(true)) == 0xe00002c7u && writes == count);
        state(c, 1, false, n - 2);
        readData(Cold);
        notices({});
    }
    graceIdentity.uid = graceIdentity.asid = 0; // pre-LoginDone device service
    assert(scalar(3, sample, length) == kIOReturnSuccess);
    graceIdentity = identity;
    state(c, 0, true, 0);
    notices({changed, first});
    readData(Awake);
    assert(scalar(4, sample, length) == kIOReturnSuccess);
    notices({});
    assert(operation(32) == kIOReturnSuccess);
    notices({changed});
    state(c, 1, true, 0);
    readData(Relocked);
    assert(operation(32) == kIOReturnSuccess && operation(8) == kIOReturnSuccess);
    notices({});
    assert(scalar(4, sample, length, 0, uint64_t(-501)) == kIOReturnSuccess);
    notices({changed});
    namespace grace = grace_dispatch_test;
    nowNs = grace::sec;
    assert(grace::set(c, 5) == kIOReturnSuccess);
    assert(operation(8) == kIOReturnSuccess && graceTimer.deadline == 6 * grace::sec);
    state(c, 2, true, 0);
    notices({changed});
    advanceGraceTo(2 * grace::sec);
    assert(operation(8) == kIOReturnSuccess && graceTimer.deadline == 6 * grace::sec);
    notices({});
    assert(scalar(4, nullptr, 0) == kIOReturnSuccess && !graceTimer.deadline);
    notices({changed});
    assert(operation(8) == kIOReturnSuccess);
    advanceGraceTo(7 * grace::sec);
    state(c, 1, true, 0);
    notices({changed, changed});
    assert(scalar(3, nullptr, 0) != kIOReturnSuccess);
    assert(scalar(4, sample, length, 0, uint32_t(-501)) == kIOReturnSuccess);
    notices({changed});
    assert(grace::set(c, grace::never) == kIOReturnSuccess && operation(8) == kIOReturnSuccess);
    assert(scalar(3, nullptr, 0) == kIOReturnSuccess);
    notices({});
    assert(operation(32) == kIOReturnSuccess);
    close();
    notices({}); // no stale delivery after stop
}
} // namespace login_dispatch_test
