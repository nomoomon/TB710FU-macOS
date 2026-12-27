// Host only. Exercise staged IOUserClient dispatch using synthetic callers and Data.
#pragma once
#ifdef TB710FU_AKS_EC
#include <vector>
#endif
namespace tb710fu_aks_user { uint64_t testConsolePublication = 1; }
namespace user_bag_dispatch_test {
using namespace fixture;
using namespace unixnu::aks_refkey;
constexpr uint64_t alice = uint64_t(-501), bob = uint64_t(-502);
constexpr uint64_t session = uint64_t(-2), system = uint64_t(-3);
constexpr uint32_t notFound = 0xe00002f0u;
struct Registration { uint8_t bytes[24]; };
struct Uuid { uint8_t bytes[16]; };
struct Envelope { uint8_t bytes[64]; };
struct Corpus {
    Registration unbound;
    Uuid uuid;
    Envelope unlockedOnly, afterFirstUnlock, device;
#ifdef TB710FU_AKS_EC
    struct { uint32_t size; uint8_t bytes[1024]; } ec[2];
#endif
};
#ifndef TB710FU_AKS_EC
static_assert(sizeof(Corpus) == 24 + 16 + 3 * 64);
#endif

struct Client {
    IOUserClient *client = nullptr;
    GraceIdentity id{501, 1001, 501, 1001, true, true, false, true, true};

    void open(IOService *dev, uint32_t uid, bool manage, bool keys) {
        id.effectiveUid = uid;
        id.administrator = id.domainSelect = id.configSetUserUuid = manage;
        id.accessKeychainKeys = keys;
        graceIdentity = id;
        assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &client) == kIOReturnSuccess);
    }
    void close() {
        graceIdentity = id;
        assert(client->clientClose() == kIOReturnSuccess);
        client->release();
    }
    IOReturn call(unsigned selector, IOExternalMethodArguments &args) const {
        graceIdentity = id;
        return client->externalMethod(selector, &args);
    }
    IOReturn scalar(unsigned sel, std::initializer_list<uint64_t> inputs, uint64_t *out = nullptr) const {
        uint64_t in[6]{};
        assert(inputs.size() <= 6);
        unsigned n = 0;
        for (auto v : inputs) in[n++] = v;
        IOExternalMethodArguments args{in, n, out, out ? 1u : 0u};
        auto rc = call(sel, args);
        if (rc == kIOReturnSuccess && out) assert(args.scalarOutputCount == 1);
        return rc;
    }
    template <class T>
    void exportBytes(unsigned sel, uint64_t handle, T &out) const {
        IOExternalMethodArguments args{&handle, 1, nullptr, 0, out.bytes, sizeof out.bytes};
        assert(call(sel, args) == kIOReturnSuccess && args.structureOutputSize == sizeof out.bytes);
    }
    IOReturn load(const Registration &bag, uint64_t &stage) const {
        IOMemoryDescriptor descriptor{};
        memcpy(descriptor.bytes, bag.bytes, sizeof bag.bytes);
        descriptor.length = sizeof bag.bytes;
        IOExternalMethodArguments args{nullptr, 0, &stage, 1};
        args.structureInputDescriptor = &descriptor;
        auto rc = call(6, args);
        assert(descriptor.prepared == 1 && descriptor.completed == 1);
        return rc;
    }
    void state(uint64_t handle, bool locked) const {
        uint64_t flags = 0;
        assert(scalar(7, {handle}, &flags) == kIOReturnSuccess);
        assert(bool(flags & unixnu::aks_keybag::kStateLocked) == locked);
        for (unsigned sel : {17u, 35u}) {
            uint8_t out[384]{};
            IOExternalMethodArguments args{&handle, 1, nullptr, 0, out, sizeof out};
            assert(call(sel, args) == kIOReturnSuccess);
            DerView dict{out, args.structureOutputSize}, item;
            int64_t v;
            assert(dictFind(dict, "bh", item) && readInt(item, v) && v == -501);
            assert(dictFind(dict, "sls", item) && readInt(item, v) && v == (locked ? 1 : 0));
        }
    }
};

// A user configuration is exactly two integers, never the device dictionary.
static void configuration(const Client &caller, uint64_t handle, int64_t seconds) {
    uint8_t out[192];
    memset(out, 0x55, sizeof out);
    IOExternalMethodArguments args{&handle, 1, nullptr, 0, out, sizeof out};
    const auto rc = caller.call(31, args);
    if (seconds < 0) {
        assert(rc != kIOReturnSuccess);
        for (uint8_t byte : out) assert(byte == 0x55);
        return;
    }
    assert(rc == kIOReturnSuccess);
    DerView dict{out, args.structureOutputSize}, item, body;
    int64_t value;
    assert(dictFind(dict, "cf", item) && readInt(item, value) && value == 1);
    assert(dictFind(dict, "gp", item) && readInt(item, value) && value == seconds);
    assert(readExactTlv(dict, kTagSet, body));
    for (int i = 0; i < 2; ++i) {
        uint8_t tag;
        size_t length;
        assert(readTlv(body, tag, item, length) && tag == kTagSeq);
        body = {body.data + length, body.len - length};
    }
    assert(!body.len);
}

static void fresh(bool reload, bool failWrite) {
    IOService *dev = native_keyevents_allocate();
    assert(dev && dev->start(nullptr));
    Client keys, local;
    keys.open(dev, 501, false, true);
    local.open(dev, 501, false, false);
    bool has = true, locked = true;
    native_aks_query_keybag_state(&has, &locked, nullptr, nullptr);
    assert(!has && !locked && !writes && !syncs && exists == reload);
    uint8_t plain[40] = {1, 2, 3}, legacy[48]{};
    Envelope saved{};
    auto wrap = [&](Client &c, uint64_t h, uint64_t cls, uint8_t *dest, uint32_t capacity, bool ok) {
        uint64_t in[] = {h, cls}, actual = 0;
        IOExternalMethodArguments args{in, 2, &actual, 1, dest, capacity, nullptr, 0, plain, sizeof plain};
        auto rc = c.call(10, args);
        if (ok) {
            assert(rc == kIOReturnSuccess && actual == cls && args.structureOutputSize == capacity);
        } else {
            assert(rc != kIOReturnSuccess);
            for (unsigned i = 0; i < capacity; ++i) assert(!dest[i]);
        }
    };
    auto read = [&](const uint8_t *bytes, uint32_t length) {
        uint64_t in[] = {alice, 7};
        uint8_t out[40]{};
        IOExternalMethodArguments args{in, 2, nullptr, 0, out, sizeof out, nullptr, 0, bytes, length};
        assert(keys.call(11, args) == kIOReturnSuccess && args.structureOutputSize == sizeof plain);
        assert(!memcmp(out, plain, sizeof plain));
    };
    if (reload) {
        assert(fread(legacy, 1, sizeof legacy, stdin) == sizeof legacy);
        assert(fread(&saved, 1, sizeof saved, stdin) == sizeof saved && getc(stdin) == EOF);
    } else {
        uint64_t out = 0;
        assert(keys.scalar(14, {501}, &out) == kIOReturnSuccess && out == alice);
        Uuid uuid{};
        keys.exportBytes(23, session, uuid);
        // The original device path produces the old pre-UXKW shape without touching slots.
        wrap(local, system, 7, legacy, sizeof legacy, true);
        assert(memcmp(legacy, "UXKW", 4));
        read(legacy, sizeof legacy);
        wrap(local, alice, 7, saved.bytes, sizeof saved.bytes, false);
        wrap(keys, session, 99, saved.bytes, sizeof saved.bytes, false);
        wrap(keys, session, 12, saved.bytes, sizeof saved.bytes, false);
        wrap(keys, session, 7, saved.bytes, sizeof saved.bytes - 1, false);
        assert(!exists && !writes && !syncs);
        failSync = failWrite;
        wrap(keys, session, 7, saved.bytes, sizeof saved.bytes, !failWrite);
        assert(writes && syncs);
        if (!failWrite) {
            assert(exists && size == sizeof image);
            assert(!memcmp(saved.bytes, "UXKW", 4) && saved.bytes[4] == 3);
        }
    }
    if (!failWrite) {
        const unsigned before = writes, synced = syncs;
        read(legacy, sizeof legacy);
        read(saved.bytes, sizeof saved.bytes);
        Envelope another{};
        wrap(keys, alice, 12, another.bytes, sizeof another.bytes, false);
        wrap(keys, alice, 7, another.bytes, sizeof another.bytes, true);
        read(saved.bytes, sizeof saved.bytes);
        assert(writes == before && syncs == synced);
        if (!reload) {
            assert(fwrite(image, 1, sizeof image, stdout) == sizeof image);
            assert(fwrite(legacy, 1, sizeof legacy, stdout) == sizeof legacy);
            assert(fwrite(&saved, 1, sizeof saved, stdout) == sizeof saved);
        }
    }
    local.close();
    keys.close();
    dev->stop(nullptr);
    drainNotices();
    dev->release();
}

#include "reference_dispatch_test.h"
static void exercise(const uint8_t *sample, uint32_t length, bool reload) {
    Corpus data{};
    if (reload) {
        assert(fread(&data, 1, sizeof data, stdin) == sizeof data && getc(stdin) == EOF);
    } else {
        assert(native_aks_set_passcode_kernel(nullptr, 0, sample, length,
               unixnu::aks_keybag::kKdfPbkdf2Sha256) == 0);
        assert(writes && syncs);
    }
    IOService *dev = native_keyevents_allocate();
    assert(dev && dev->start(nullptr));
    Client admin, second, a, b, local;
    a.id.config = a.id.device = b.id.config = b.id.device = false;
    admin.open(dev, 0, true, false);
    second.open(dev, 0, true, false);
    a.open(dev, 501, false, true);
    b.open(dev, 502, false, true);
    local.open(dev, 501, false, false);
    uint8_t plain[40];
    for (unsigned i = 0; i < sizeof plain; ++i) plain[i] = uint8_t(i + 1);
    auto wrap = [&](Client &c, uint64_t handle, uint64_t cls, Envelope &out, unsigned version) {
        uint64_t in[] = {handle, cls}, actual = 0;
        IOExternalMethodArguments args{in, 2, &actual, 1, out.bytes, sizeof out.bytes,
                                       nullptr, 0, plain, sizeof plain};
        auto rc = c.call(10, args);
        if (!version) { assert(rc != kIOReturnSuccess); return; }
        assert(rc == kIOReturnSuccess && actual == cls && args.structureOutputSize == sizeof out.bytes);
        assert(!memcmp(out.bytes, "UXKW", 4) && out.bytes[4] == version);
    };
    auto read = [&](Client &c, uint64_t handle, uint64_t cls, const Envelope &input, bool allowed) {
        uint64_t in[] = {handle, cls};
        uint8_t out[64]{};
        IOExternalMethodArguments args{in, 2, nullptr, 0, out, sizeof out,
                                       nullptr, 0, input.bytes, sizeof input.bytes};
        auto rc = c.call(11, args);
        if (allowed) {
            assert(rc == kIOReturnSuccess && args.structureOutputSize == sizeof plain);
            assert(!memcmp(out, plain, sizeof plain));
        } else {
            assert(rc != kIOReturnSuccess);
            for (auto byte : out) assert(byte == 0);
        }
    };
    auto unlockDevice = [&] {
        uint64_t h = system;
        IOExternalMethodArguments args{&h, 1};
        args.structureInput = sample;
        args.structureInputSize = length;
        assert(local.call(9, args) == kIOReturnSuccess);
    };
    uint64_t stage = 0, out = 0;
    assert(uint32_t(admin.scalar(14, {501}, &out)) == notFound);
    configuration(admin, alice, -1);
    assert(a.scalar(14, {501}, &out) == kIOReturnSuccess && out == alice);
    configuration(a, out, 0);
    assert(!graceExists && !graceWrites);
    assert(a.scalar(2, {1, 0, 0, 0, 0, 0}, &out) != kIOReturnSuccess);
    assert(local.scalar(2, {1, 0, 0, 0, 0, 0}, &out) != kIOReturnSuccess);
    second.id.domainSelect = false;
    assert(second.scalar(2, {1, 0, 0, 0, 0, 0}, &out) != kIOReturnSuccess);
    second.id.domainSelect = true;
    if (!reload) {
        assert(admin.scalar(2, {1, 0, 0, 0, 0, 0}, &stage) == kIOReturnSuccess && stage == 1);
        admin.exportBytes(3, stage, data.unbound);
        assert(!memcmp(data.unbound.bytes, "UKB2", 4));
        assert(unixnu::aks_crypto::loadLe32(data.unbound.bytes + 8) == 0);
        assert(second.scalar(5, {stage, 502, 0, 0}) != kIOReturnSuccess);
        assert(second.scalar(4, {stage}) != kIOReturnSuccess);
        assert(admin.scalar(5, {stage, 501, 0, 0}) == kIOReturnSuccess);
        assert(admin.scalar(14, {501}, &out) == kIOReturnSuccess && out == alice);
        assert(admin.scalar(4, {stage}) == kIOReturnSuccess);
        a.state(alice, false);
        a.exportBytes(23, session, data.uuid);
        wrap(a, session, 6, data.unlockedOnly, 3);
        wrap(a, alice, 7, data.afterFirstUnlock, 3);
        wrap(local, system, 7, data.device, 2);
    } else {
        Registration corrupt = data.unbound;
        corrupt.bytes[23] ^= 1;
        assert(admin.load(corrupt, stage) != kIOReturnSuccess);
        assert(admin.load(data.unbound, stage) == kIOReturnSuccess && stage == 1);
        assert(admin.scalar(5, {stage, 501, 0, 0}) == kIOReturnSuccess);
        Registration bound{};
        admin.exportBytes(3, alice, bound);
        assert(!memcmp(bound.bytes, "UKB2", 4) && memcmp(bound.bytes, data.unbound.bytes, 24));
        assert(unixnu::aks_crypto::loadLe32(bound.bytes + 8) == 501);
        admin.state(alice, true);
        assert(admin.scalar(12, {alice, 0, 0}) != kIOReturnSuccess);
        read(a, session, 7, data.afterFirstUnlock, false);
        read(local, system, 7, data.device, false);
        bool has = false, locked = false;
        native_aks_query_keybag_state(&has, &locked, nullptr, nullptr);
        assert(has && locked);
        unlockDevice(); // The legacy structure has no authenticated user target.
        read(a, alice, 7, data.afterFirstUnlock, false);
        assert(!local.scalar(32, {system}));
        // Cold login can have only a scalar device unlock after load/bind.
        // A second registered account must remain locked throughout.
        uint64_t otherStage = 0;
        assert(!second.load(data.unbound, otherStage));
        assert(!second.scalar(5, {otherStage, 504}));
        assert(!second.scalar(4, {otherStage}));
        auto login = [&](uint64_t h, uint32_t n) {
            return local.scalar(9, {h, reinterpret_cast<uintptr_t>(sample), n, 0});
        };
        assert(login(bob, length) != kIOReturnSuccess);
        assert(login(system, length - 1) != kIOReturnSuccess);
        a.state(alice, true);
        assert(!login(system, length));
        a.state(alice, false);
        read(a, session, 7, data.afterFirstUnlock, true);
        read(b, alice, 7, data.afterFirstUnlock, false);
        assert(!admin.scalar(7, {uint64_t(-504)}, &out) && (out & unixnu::aks_keybag::kStateLocked));
        assert(!admin.scalar(4, {uint64_t(-504)}));
        assert(!admin.scalar(13, {alice}));
        assert(!login(alice, length));
        a.state(alice, true);
        read(a, alice, 7, data.afterFirstUnlock, false);
        assert(admin.scalar(12, {alice, 0, 0}) == kIOReturnSuccess);
        assert(admin.scalar(4, {stage}) == kIOReturnSuccess);
        assert(second.load(bound, stage) == kIOReturnSuccess);
        assert(second.scalar(5, {stage, 502, 0, 0}) != kIOReturnSuccess);
        assert(second.scalar(4, {stage}) == kIOReturnSuccess);
    }
#ifdef TB710FU_AKS_EC
    reference_test::exercise(a, b, local, admin, data, reload);
#endif
    auto getSystem = [](Client &client, uint64_t target, uint32_t capacity, uint32_t expected) {
        constexpr uint64_t sentinel = 0xabcdef1234567890ull;
        uint64_t result[] = {sentinel, sentinel};
        IOExternalMethodArguments args{&target, 1, result, capacity};
        assert(uint32_t(client.call(14, args)) == expected);
        assert(result[1] == sentinel);
        if (expected == kIOReturnSuccess)
            assert(args.scalarOutputCount == 1 && result[0] == alice);
        else
            assert(result[0] == sentinel);
        return result[0];
    };
    graceIdentity = admin.id;
    assert(grace_dispatch_test::set(admin.client, 300) == kIOReturnSuccess);
    const auto configWrites = graceWrites;
    for (auto target : {system, uint64_t(501)}) {
        getSystem(a, target, 1, kIOReturnSuccess);
        auto handle = getSystem(a, target, 2, kIOReturnSuccess);
        configuration(a, handle, 300);
        a.state(handle, false);
        read(a, handle, 7, data.afterFirstUnlock, true);
    }
    configuration(admin, getSystem(admin, 501, 1, kIOReturnSuccess), 300);
    configuration(a, uint32_t(alice), 300);
    configuration(a, (uint64_t(1) << 32) | uint32_t(alice), -1);
    configuration(local, alice, -1);
    configuration(b, alice, -1);
    configuration(b, bob, -1);
    b.id.uid = b.id.auditUid = 502;
    configuration(b, bob, 0); // Alice's stored preference is not Bob's.
    b.id.uid = b.id.auditUid = 501;
    ++a.id.auditAsid;
    configuration(a, alice, -1);
    --a.id.auditAsid;
    duringGraceRead = [] { graceIdentity.accessKeychainKeys = false; };
    configuration(a, alice, -1);
    assert(!duringGraceRead);
    duringGraceRead = [] { ++graceIdentity.asid; ++graceIdentity.auditAsid; };
    configuration(a, alice, -1);
    assert(!duringGraceRead);
    graceShortRead = true;
    configuration(a, alice, -1);
    graceShortRead = false;
    configuration(a, alice, 300);
    assert(graceWrites == configWrites);
    uint8_t expected[192]{};
    IOExternalMethodArguments deviceConfig{nullptr, 0, nullptr, 0, expected, sizeof expected};
    assert(local.call(31, deviceConfig) == kIOReturnSuccess);
    DerView item;
    assert(dictFind({expected, deviceConfig.structureOutputSize}, "guuid", item));
    for (uint64_t handle : {uint64_t(0), session, system, uint64_t(-6), uint64_t(1), uint64_t(501)}) {
        uint8_t bytes[192]{};
        IOExternalMethodArguments args{&handle, 1, nullptr, 0, bytes, sizeof bytes};
        assert(a.call(31, args) == kIOReturnSuccess);
        assert(args.structureOutputSize == deviceConfig.structureOutputSize &&
               !memcmp(bytes, expected, args.structureOutputSize));
    }
    getSystem(a, 501, 0, kIOReturnBadArgument);
    getSystem(local, 501, 2, notFound);
    getSystem(b, 501, 2, notFound);
    uint64_t target = 501;
    IOExternalMethodArguments missing{&target, 1, nullptr, 2};
    assert(a.call(14, missing) == kIOReturnBadArgument);
    // The device selector keeps its original handle and the other user
    // selectors still require exactly one output slot.
    uint64_t deviceResult[] = {1, 2};
    IOExternalMethodArguments deviceQuery{nullptr, 0, deviceResult, 2};
    assert(admin.call(14, deviceQuery) == kIOReturnSuccess);
    assert(deviceQuery.scalarOutputCount == 1 && deviceResult[0] == 0 && deviceResult[1] == 2);
    for (unsigned sel : {7u, 40u}) {
        uint64_t in[] = {alice, 0}, result[] = {1, 2};
        IOExternalMethodArguments args{in, sel == 7 ? 1u : 2u, result, 2};
        assert(a.call(sel, args) == kIOReturnBadArgument && result[0] == 1 && result[1] == 2);
        args.scalarOutputCount = 1;
        assert(a.call(sel, args) == kIOReturnSuccess && args.scalarOutputCount == 1 && result[1] == 2);
    }
    Uuid self{}, other{};
    a.exportBytes(23, alice, self);
    b.exportBytes(23, session, other);
    assert(!memcmp(self.bytes, data.uuid.bytes, 16) && memcmp(self.bytes, other.bytes, 16));
    read(a, alice, 6, data.unlockedOnly, true);
    // A loaded registration stays locked until its own explicit staged
    // authorization is bound. Neither loading nor staged authorization alone
    // can change the registered view or write a slot.
    Registration saved{};
    admin.exportBytes(3, alice, saved);
    const auto originalManager = second.id;
    const unsigned beforeStage = writes;
    auto loadLocked = [&] {
        assert(!admin.scalar(13, {alice}));
        assert(!second.load(saved, stage) && stage == 1);
        a.state(alice, true);
    };
    auto authorize = [&] {
        assert(!second.scalar(12, {stage}));
        a.state(alice, true);
        read(a, alice, 7, data.afterFirstUnlock, false);
    };
    auto apply = [&](bool allowed) {
        assert(!second.scalar(5, {stage, 501}));
        a.state(alice, !allowed);
        read(a, alice, 7, data.afterFirstUnlock, allowed);
        read(b, alice, 7, data.afterFirstUnlock, false);
        read(second, alice, 7, data.afterFirstUnlock, false);
        assert(writes == beforeStage);
        second.id = originalManager;
    };
    // A boot manager with no console can retain an already-open record
    // and register a previously absent UID under the original rules.
    second.id.uid = second.id.asid = 0;
    assert(!second.load(saved, stage) && !second.scalar(12, {stage}));
    apply(true);
    second.id.uid = second.id.asid = 0;
    assert(!second.load(data.unbound, stage) && !second.scalar(12, {stage}));
    assert(!second.scalar(5, {stage, 503}));
    uint64_t initialFlags = 0;
    assert(!second.scalar(7, {uint64_t(-503)}, &initialFlags) &&
           !(initialFlags & unixnu::aks_keybag::kStateLocked));
    assert(!second.scalar(4, {uint64_t(-503)}));
    // An open record still becomes locked on load + bind without 12.
    assert(!second.load(saved, stage));
    apply(false);
    second.id.uid = second.id.asid = 0;
    loadLocked(); authorize(); apply(false);
    loadLocked(); apply(false);
    loadLocked(); authorize(); apply(true);
    loadLocked(); authorize(); ++second.id.pid; apply(false);
    loadLocked(); authorize(); ++second.id.version; apply(false);
    loadLocked(); authorize(); ++second.id.auditAsid; apply(false);
    loadLocked(); authorize(); ++second.id.uid; ++second.id.auditUid; apply(false);
    loadLocked(); authorize(); ++tb710fu_aks_user::testConsolePublication; apply(false);
    loadLocked(); ++second.id.pid; authorize(); second.id = originalManager; apply(false);
    loadLocked(); authorize(); assert(!admin.scalar(13, {alice})); apply(false);
    loadLocked(); authorize(); assert(!second.scalar(13, {stage})); apply(false);
    loadLocked(); authorize();
    assert(!local.scalar(32, {system}));
    unlockDevice();
    apply(false);
    loadLocked(); authorize();
    uint64_t alternate = 0;
    assert(!admin.load(saved, alternate) && !admin.scalar(5, {alternate, 501}));
    apply(false);
    loadLocked(); authorize();
    assert(!admin.scalar(4, {alice}));
    apply(false);
    loadLocked(); authorize();
    second.id.domainSelect = false;
    assert(second.scalar(5, {stage, 501}) != kIOReturnSuccess);
    a.state(alice, true);
    second.id = originalManager;
    apply(false);
    loadLocked(); authorize();
    assert(!second.scalar(4, {stage}));
    assert(second.scalar(5, {stage, 501}) != kIOReturnSuccess);
    assert(!admin.scalar(12, {alice}));
    read(a, session, 7, data.afterFirstUnlock, true);
    read(a, alice, 7, data.device, true);
    read(local, system, 7, data.device, true);
    read(a, bob, 7, data.afterFirstUnlock, false);
    read(a, (uint64_t(1) << 32) | uint32_t(alice), 7, data.afterFirstUnlock, false);
    read(b, session, 7, data.afterFirstUnlock, false);
    read(a, alice, 6, data.afterFirstUnlock, false);
    read(admin, alice, 7, data.afterFirstUnlock, false);
    read(local, alice, 7, data.afterFirstUnlock, false);
    a.id.validSignature = false;
    read(a, alice, 7, data.afterFirstUnlock, false);
    a.id.validSignature = true;
    const auto original = a.id;
    a.id = local.id; // Same open connection, different valid platform caller without keys.
    ++a.id.pid;
    read(a, alice, 7, data.afterFirstUnlock, false);
    a.id = original;
    read(a, alice, 7, data.afterFirstUnlock, true);
    Envelope modified = data.afterFirstUnlock;
    modified.bytes[63] ^= 1;
    read(a, alice, 7, modified, false);
    wrap(admin, alice, 7, modified, 0);
    wrap(a, bob, 7, modified, 0);
    assert(a.scalar(13, {alice}) != kIOReturnSuccess);
    assert(admin.scalar(13, {alice}) == kIOReturnSuccess);
    a.state(alice, true);
    configuration(a, alice, 300);
    a.state(alice, true);
    read(a, session, 7, data.afterFirstUnlock, false);
    wrap(a, alice, 7, modified, 0);
    wrap(b, session, 7, modified, 3);
    read(b, bob, 7, modified, true);
    // An implicit session can be locked without registering it for management queries.
    assert(uint32_t(admin.scalar(14, {502}, &out)) == notFound);
    assert(admin.scalar(13, {bob}) == kIOReturnSuccess);
    read(b, session, 7, modified, false);
    assert(admin.scalar(12, {bob, 0, 0}) == kIOReturnSuccess);
    read(b, bob, 7, modified, true);
    assert(uint32_t(admin.scalar(14, {502}, &out)) == notFound);
    assert(admin.scalar(12, {alice, 0, 0}) == kIOReturnSuccess);
    read(a, alice, 7, data.afterFirstUnlock, true);
    assert(local.scalar(32, {system}) == kIOReturnSuccess);
    read(a, alice, 6, data.unlockedOnly, false);
    read(a, alice, 7, data.afterFirstUnlock, true);
    unlockDevice();
    read(a, alice, 6, data.unlockedOnly, true);
    if (reload) {
        // OnePlus also accepts the macOS change-secret call without the final options word.
        uint8_t updated[4]{};
        assert(length == sizeof updated);
        memcpy(updated, sample, length);
        updated[0] ^= 1;
        auto change = [&](const Client &caller, uint32_t oldLength) {
            uint64_t in[11] = {system, 0, 0, reinterpret_cast<uintptr_t>(sample), oldLength,
                               reinterpret_cast<uintptr_t>(updated), length};
            uint64_t result = 1;
            IOExternalMethodArguments args{in, 11, &result, 1};
            const auto rc = caller.call(15, args);
            if (!rc) assert(args.scalarOutputCount == 1 && result == 0);
            return rc;
        };
        assert(change(a, length) != kIOReturnSuccess);
        assert(change(local, length - 1) != kIOReturnSuccess);
        assert(native_aks_verify_passcode_kernel(sample, length) == 0);
        assert(change(local, length) == kIOReturnSuccess);
        assert(native_aks_verify_passcode_kernel(updated, length) == 0);
        read(a, alice, 6, data.unlockedOnly, true);
        read(a, alice, 7, data.afterFirstUnlock, true);
    }
    duringGraceRead = [&] {
        const auto previous = graceIdentity;
        assert(admin.scalar(4, {alice}) == kIOReturnSuccess);
        assert(admin.scalar(2, {}, &stage) == kIOReturnSuccess);
        assert(admin.scalar(5, {stage, 501}) == kIOReturnSuccess);
        graceIdentity = previous;
    };
    configuration(a, alice, -1);
    assert(!duringGraceRead);
    configuration(a, alice, 300);
    duringGraceRead = [&] {
        const auto previous = graceIdentity;
        assert(admin.scalar(4, {alice}) == kIOReturnSuccess);
        graceIdentity = previous;
    };
    configuration(a, alice, -1);
    assert(!duringGraceRead);
    configuration(a, alice, -1);
    assert(uint32_t(admin.scalar(14, {501}, &out)) == notFound);
    assert(uint32_t(a.scalar(14, {501}, &out)) == notFound);
    getSystem(a, 501, 2, notFound);
    read(a, session, 7, data.afterFirstUnlock, false);
    read(local, system, 7, data.device, true);
    for (Client *c : {&local, &b, &a, &second, &admin}) c->close();
    dev->stop(nullptr);
    drainNotices();
    dev->release();
    if (!reload) {
        assert(fwrite(image, 1, sizeof image, stdout) == sizeof image);
        assert(fwrite(&data, 1, sizeof data, stdout) == sizeof data);
    }
}
} // namespace user_bag_dispatch_test
