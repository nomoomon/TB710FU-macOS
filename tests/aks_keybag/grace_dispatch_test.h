// Host-only, isolated process. Exercise the staged IOUserClient, board Data
// callbacks and real software test bag. Only identity, time and vnodes are fakes.
#pragma once
#include "grace_identity_fixture.h"
#include "grace_kernel_fixture.h"

namespace grace_dispatch_test {
using namespace unixnu::aks_refkey;
constexpr uint64_t sec = 1000000000ULL;
constexpr uint32_t never = 0x7fffffffu;

enum class Input { Direct, Context, Empty, InvalidTag, Duplicate, Mixed };
static IOReturn set(IOUserClient *client, uint32_t seconds, Input input = Input::Direct) {
    // Synthetic opaque bytes test transport only. The driver cannot attest
    // whether a real ACM context was approved, expired or cancelled.
    uint8_t integer[10], body[96], wire[100], context[18] = {4, 16, 1};
    DerBuf value{integer, sizeof integer}, entries{body, sizeof body}, encoded{wire, sizeof wire};
    writeInt(value, seconds);
    DerView entry;
    assert(value.ok && encodeDictEntry(entries, {"gp", value.view()}, entry));
    if (input != Input::Direct) {
        if (input == Input::InvalidTag) context[0] = 2;
        if (input == Input::Empty) context[1] = 0;
        const DerView bytes{context, input == Input::Empty ? size_t{2} : sizeof context};
        assert(encodeDictEntry(entries, {"acmh", bytes}, entry));
        if (input == Input::Duplicate || input == Input::Mixed)
            assert(encodeDictEntry(entries, {input == Input::Mixed ? "p" : "acmh", bytes}, entry));
    }
    writeTlv(encoded, kTagSet, body, entries.len);
    assert(encoded.ok);
    uint64_t args[] = {0, reinterpret_cast<uintptr_t>(wire), encoded.len};
    IOExternalMethodArguments in{args, 3};
    return client->externalMethod(30, &in);
}

struct IdentityFields {
    uint8_t uuids[2][16]{};
    bool initialized = false;
    void expect(IOUserClient *client, uint32_t seconds) {
        uint64_t handle = 0;
        uint8_t out[192] = {};
        IOExternalMethodArguments args{&handle, 1, nullptr, 0, out, sizeof out};
        assert(client->externalMethod(31, &args) == kIOReturnSuccess);
        DerView dict{out, args.structureOutputSize}, value, bytes;
        int64_t n;
        assert(dictFind(dict, "gp", value) && readInt(value, n) && n == seconds);
        assert(dictFind(dict, "cf", value) && readInt(value, n) && (n & 1));
        unsigned i = 0;
        for (const char *name : {"guuid", "uuuid"}) {
            assert(dictFind(dict, name, value) && readExactTlv(value, kTagOctet, bytes) && bytes.len == 16);
            if (initialized) assert(!memcmp(bytes.data, uuids[i], 16));
            else memcpy(uuids[i], bytes.data, 16);
            ++i;
        }
        initialized = true;
    }
};

static void exercise(const uint8_t *sample, uint32_t length, bool usePasscode) {
    using namespace fixture;
    graceIdentity = {501, 1001, 501, 1001, true, true, true, true, true};
    const auto issuer = graceIdentity;
    IOService *dev = native_keyevents_allocate();
    assert(dev && dev->start(nullptr));
    IOUserClient *client = nullptr;
    assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &client) == kIOReturnSuccess);
    IdentityFields config;
    config.expect(client, 0);
    assert(!graceExists && !graceWrites && !exists && !writes);
    if (usePasscode)
        assert(native_aks_set_passcode_kernel(nullptr, 0, sample, length,
                                            unixnu::aks_keybag::kKdfPbkdf2Sha256) == 0);
    auto locked = [=] {
        bool hasPasscode = false, isLocked = false;
        native_aks_query_keybag_state(&hasPasscode, &isLocked, nullptr, nullptr);
        assert(hasPasscode == usePasscode);
        return isLocked;
    };
    auto device = [&](uint32_t selector, bool credential = false) {
        uint64_t handle = 0xfffffffffffffffdULL;
        IOExternalMethodArguments args{&handle, 1};
        if (credential) {
            args.structureInput = sample;
            args.structureInputSize = length;
        }
        return client->externalMethod(selector, &args);
    };
    auto emptyWake = [&](uint32_t count) {
        uint64_t scalars[] = {0xfffffffffffffffdULL, 0, 0, 0};
        IOExternalMethodArguments args{scalars, count};
        return client->externalMethod(9, &args);
    };
    auto expectState = [&](uint32_t status) {
        using namespace unixnu::aks_keybag;
        uint64_t handle = 0, flags = 0;
        IOExternalMethodArguments state{&handle, 1, &flags, 1};
        assert(client->externalMethod(7, &state) == kIOReturnSuccess);
        assert(state.scalarOutputCount == 1);
        assert(bool(flags & kStateLocked) == (status == kLockLocked));
        assert(bool(flags & kStateNoPasscode) == !usePasscode);
        for (uint32_t selector : {17u, 35u}) {
            uint8_t output[192]{};
            IOExternalMethodArguments get{&handle, 1, nullptr, 0, output, sizeof output};
            assert(client->externalMethod(selector, &get) == kIOReturnSuccess);
            DerView dict{output, get.structureOutputSize}, item;
            int64_t value;
            assert(dictFind(dict, "ss", item) && readInt(item, value) && uint64_t(value) == flags);
            assert(dictFind(dict, "sls", item) && readInt(item, value) && value == status);
        }
    };
    const auto awake = usePasscode ? unixnu::aks_keybag::kLockUnlocked : unixnu::aks_keybag::kLockDisabled;

    config.expect(client, 0);
    const GraceIdentity panel{501, 1001, 501, 1001, true, true, false, false, false, 212, 1};
    const GraceIdentity query{501, 1001, 501, 1001, true, true, false, false, false, 213, 1};
    assert(set(client, 0) == kIOReturnSuccess);
    for (const uint32_t seconds : {5u, 60u, 300u, 3600u, never, 0u, never, 5u}) {
        graceIdentity = panel;
        assert(set(client, seconds, Input::Context) == kIOReturnSuccess);
        config.expect(client, seconds);
        assert(client->clientClose() == kIOReturnSuccess);
        client->release();
        client = nullptr;
        graceIdentity = query;
        assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &client) == kIOReturnSuccess);
        config.expect(client, seconds);
    }
    // Closing a panel without submitting is the only cancellation observable
    // here. No user-space preference or opaque invalidation bit is consulted.
    graceIdentity = panel;
    const auto before = graceWrites;
    graceIdentity = query;
    config.expect(client, 5);
    graceIdentity = panel;
    for (Input input : {Input::Direct, Input::Empty, Input::InvalidTag, Input::Duplicate, Input::Mixed})
        assert(set(client, never, input) != kIOReturnSuccess);
    for (auto failure : {&GraceIdentity::validSignature, &GraceIdentity::platform}) {
        graceIdentity = panel;
        graceIdentity.*failure = false;
        assert(set(client, never, Input::Context) != kIOReturnSuccess);
    }
    graceIdentity = panel;
    graceIdentity.auditUid = 502;
    assert(set(client, never, Input::Context) != kIOReturnSuccess);
    graceIdentity = panel;
    ++graceIdentity.auditAsid;
    assert(set(client, never, Input::Context) != kIOReturnSuccess);
    graceIdentity = panel;
    graceIdentity.pid = 0;
    assert(set(client, never, Input::Context) != kIOReturnSuccess);
    graceIdentity = issuer;
    graceIdentity.config = false;
    assert(set(client, never) != kIOReturnSuccess);
    graceIdentity = issuer;
    graceIdentity.validSignature = false;
    assert(set(client, never) != kIOReturnSuccess);
    graceIdentity = issuer;
    graceIdentity.platform = false;
    assert(set(client, never) != kIOReturnSuccess);
    graceIdentity = issuer;
    ++graceIdentity.auditAsid;
    assert(set(client, never) != kIOReturnSuccess);
    graceIdentity = issuer;
    assert(graceWrites == before);
    config.expect(client, 5);

    nowNs = sec;
    expectState(awake);
    assert(device(8) == kIOReturnSuccess && !locked() && graceTimer.deadline == 6*sec);
    expectState(2); // locking, timer pending
    advanceGraceTo(4*sec);
    assert(device(8) == kIOReturnSuccess && graceTimer.deadline == 6*sec);
    graceIdentity.device = false;
    assert(device(9) != kIOReturnSuccess && graceTimer.deadline == 6*sec);
    graceIdentity = issuer;
    uint64_t malformed[] = {0, 1, 0, 0};
    IOExternalMethodArguments wake{malformed, 3};
    assert(client->externalMethod(9, &wake) != kIOReturnSuccess && graceTimer.deadline == 6*sec);
    malformed[1] = 0;
    malformed[3] = 1;
    wake.scalarInputCount = 4;
    assert(client->externalMethod(9, &wake) != kIOReturnSuccess && graceTimer.deadline == 6*sec);
    advanceGraceTo(6*sec-1);
    assert(!locked());
    advanceGraceTo(6*sec);
    assert(locked() && !graceTimer.deadline && device(9) != kIOReturnSuccess);
    expectState(unixnu::aks_keybag::kLockLocked);
    assert(emptyWake(3) != kIOReturnSuccess && emptyWake(4) != kIOReturnSuccess && locked());
    assert(device(9, true) == kIOReturnSuccess && !locked());
    assert(device(8) == kIOReturnSuccess && graceTimer.deadline == 11*sec);
    advanceGraceTo(7*sec);
    assert(device(9) == kIOReturnSuccess && !graceTimer.deadline);
    expectState(awake);
    advanceGraceTo(12*sec);
    assert(!locked());
    graceIdentity = {501, 1001, 501, 1001, true, true, false, false, true, 214, 1};
    assert(set(client, never) != kIOReturnSuccess);
    for (uint32_t count : {3u, 4u}) {
        assert(device(8) == kIOReturnSuccess && graceTimer.deadline == 17*sec);
        assert(emptyWake(count) == kIOReturnSuccess && !graceTimer.deadline && !locked());
    }
    graceIdentity = issuer;

    // A paused callback must not extend the deadline across sleep.
    assert(device(8) == kIOReturnSuccess && graceTimer.deadline == 17*sec);
    nowNs = 17*sec;
    assert(device(9) != kIOReturnSuccess && locked());
    assert(device(9, true) == kIOReturnSuccess);
    assert(set(client, never) == kIOReturnSuccess);
    config.expect(client, never);
    assert(device(8) == kIOReturnSuccess && !graceTimer.deadline);
    expectState(awake);
    advanceGraceTo(3600*sec);
    assert(!locked());
    assert(device(32) == kIOReturnSuccess && locked() && device(9) != kIOReturnSuccess);
    expectState(unixnu::aks_keybag::kLockLocked);
    assert(emptyWake(3) != kIOReturnSuccess && emptyWake(4) != kIOReturnSuccess && locked());
    assert(device(9, true) == kIOReturnSuccess);

    // Policy tightening applies even when Never had no timer.
    assert(set(client, never) == kIOReturnSuccess);
    assert(device(8) == kIOReturnSuccess && !locked());
    assert(set(client, 0) == kIOReturnSuccess && locked());
    config.expect(client, 0);
    assert(device(9, true) == kIOReturnSuccess);
    assert(set(client, 5) == kIOReturnSuccess && device(8) == kIOReturnSuccess);
    graceIdentity.asid = graceIdentity.auditAsid = 1002;
    assert(device(9) != kIOReturnSuccess && locked());
    config.expect(client, 5); // same user setting, no inherited pending wake
    graceIdentity.uid = graceIdentity.auditUid = 502;
    config.expect(client, 0);
    graceIdentity = issuer;
    config.expect(client, 5);
    assert(set(client, 5) == kIOReturnSuccess);
    failGraceSyncAt = graceSyncs + 2;
    assert(set(client, never) != kIOReturnSuccess);
    uint8_t out[192] = {};
    uint64_t handle = 0;
    IOExternalMethodArguments read{&handle, 1, nullptr, 0, out, sizeof out};
    assert(client->externalMethod(31, &read) != kIOReturnSuccess);
    assert(set(client, 5) == kIOReturnSuccess);
    config.expect(client, 5);
    assert(client->clientClose() == kIOReturnSuccess);
    client->release();
    dev->stop(nullptr);
    dev->release();
}
} // namespace grace_dispatch_test
