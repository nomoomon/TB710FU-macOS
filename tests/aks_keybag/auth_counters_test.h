// Synthetic slots reloaded in a fresh process, using the actual staged dispatch.
#pragma once
namespace auth_counters_test {
using namespace fixture;
using namespace unixnu::aks_keybag;
extern "C" uint64_t tb710fu_aks_lock_calls(uint32_t);
extern "C" uint64_t tb710fu_aks_auth_calls(uint32_t);
extern "C" uint32_t tb710fu_aks_failures(uint32_t);
extern "C" int32_t native_aks_remove_passcode_kernel(const uint8_t *, size_t);

struct Counter {
    uint32_t selector;
    uint64_t expected = 0;
    int32_t call(IOUserClient *client, IOExternalMethodArguments args) {
        const int32_t rc = client->externalMethod(selector, &args);
        expected = (((expected >> 32) + 1) << 32) | uint32_t(rc);
        assert(tb710fu_aks_auth_calls(selector) == expected);
        return rc;
    }
    void check(uint32_t failures) const {
        assert(tb710fu_aks_auth_calls(selector) == expected);
        assert(tb710fu_aks_failures(selector) == failures);
    }
};

static void exercise(const uint8_t *sample, uint32_t length) {
    graceIdentity = {501, 1001, 501, 1001, true, true, false, true, true};
    IOService *dev = native_keyevents_allocate();
    assert(dev && dev->start(nullptr));
    IOUserClient *client = nullptr;
    assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &client) == kIOReturnSuccess);
    Counter unlock{9}, verify{42}, change{15};
    uint64_t bag = uint64_t(-3), address = reinterpret_cast<uintptr_t>(sample);
    auto check = [&](uint32_t u, uint32_t v, uint32_t c, uint32_t failed, uint32_t wait = 0) {
        const auto before = writes;
        unlock.check(u);
        verify.check(v);
        change.check(c);
        uint32_t attempts = 0, blocked = 0;
        native_aks_query_keybag_state(nullptr, nullptr, &attempts, &blocked);
        assert(attempts == failed && blocked == wait);
        uint8_t der[384]{};
        IOExternalMethodArguments args{&bag, 1, nullptr, 0, der, sizeof der};
        assert(client->externalMethod(142, &args) == kIOReturnSuccess);
        assert(writes == before);
        unlock.check(u);
        verify.check(v);
        change.check(c);
    };
    auto login = [&](uint32_t n, bool context = false) {
        uint64_t in[] = {bag, address, n, context};
        return unlock.call(client, {in, 4});
    };
    auto validate = [&](bool correct, bool context = false) {
        uint8_t packed[8] = {4};
        assert(length == 4);
        memcpy(packed + 4, sample, length);
        if (!correct) packed[4] ^= 1;
        uint64_t in[] = {bag, 0, reinterpret_cast<uintptr_t>(packed), sizeof packed, context};
        return verify.call(client, {in, 5});
    };
    auto remove = [&](uint32_t n, uint32_t count = 12) {
        uint64_t in[12] = {bag, 0, 0, address, n}, out = 0;
        return change.call(client, {in, count, &out, 1});
    };
    assert(!tb710fu_aks_auth_calls(142) && !tb710fu_aks_failures(142) && !tb710fu_aks_lock_calls(9));
    check(0, 0, 0, 0);
    graceIdentity.device = false;
    assert(login(length) == kStatusNotPermitted);
    graceIdentity.device = true;
    assert(login(length, true) == kStatusUnsupported);
    assert(validate(false, true) == kStatusUnsupported);
    assert(remove(length, 11) == kIOReturnBadArgument);
    check(0, 0, 0, 0);
    assert(!writes);

    assert(login(length - 1) == kStatusWrongPasscode);
    check(1, 0, 0, 1);
    assert(validate(false) == kStatusWrongPasscode);
    check(1, 1, 0, 2);
    assert(remove(length - 1) == kStatusWrongPasscode);
    check(1, 1, 1, 3);
    assert(validate(true) == 0);
    check(1, 1, 1, 0);  // Successful verification resets the bag, not the totals.
    assert(login(length) == 0 && remove(length) == 0);
    assert(native_aks_set_passcode_kernel(nullptr, 0, sample, length, kKdfPbkdf2Sha256) == 0);
    check(1, 1, 1, 0);

    assert(grace_dispatch_test::set(client, 0) == 0);
    grace_dispatch_test::IdentityFields{}.expect(client, 0);
    for (auto op : {8u, 32u}) {
        IOExternalMethodArguments args{&bag, 1};
        assert(client->externalMethod(op, &args) == 0);
    }
    // Native operations add failures without issuing user client calls.
    assert(native_aks_verify_passcode_kernel(sample, length - 1) == kStatusWrongPasscode);
    check(1, 2, 1, 1);
    assert(native_aks_set_passcode_kernel(sample, length - 1, sample, length, kKdfPbkdf2Sha256)
           == kStatusWrongPasscode);
    check(1, 2, 2, 2);
    assert(native_aks_remove_passcode_kernel(sample, length - 1) == kStatusWrongPasscode);
    check(1, 2, 3, 3);
    assert(validate(false) == kStatusWrongPasscode);
    check(1, 3, 3, 4);
    assert(login(length - 1) == kStatusBlocked);
    check(2, 3, 3, 5, 60);
    const auto before = writes;
    assert(login(length) == kStatusBlocked);
    assert(validate(true) == kStatusBlocked);
    assert(remove(length) == kStatusBlocked);
    check(2, 3, 3, 5, 60);
    assert(writes == before);
    for (auto op : {30u, 31u, 8u, 32u}) {
        assert(tb710fu_aks_lock_calls(op) == (uint64_t(1) << 32));
        assert(!tb710fu_aks_auth_calls(op) && !tb710fu_aks_failures(op));
    }
    assert(client->clientClose() == kIOReturnSuccess);
    client->release();
    dev->stop(nullptr);
    drainNotices();
    dev->release();
}
} // namespace auth_counters_test
