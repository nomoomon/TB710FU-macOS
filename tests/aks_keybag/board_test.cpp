// Host-only driver for the staged component, board hooks and simulated Data.
#include "IOKit/IOUserClient.h"
#include "NativeKeyStoreKeybag.h"
#include "NativeKeyStoreRefKey.h"
#include <initializer_list>

extern "C" unsigned native_ufs_store_mode(void) { return fixture::store; }
extern "C" const uint8_t *test_get_slot(uint32_t i) { return fixture::image + 4096 * i; }
extern "C" void test_set_fail_copyin(bool fail) { fixture::denyCopy = fail; }
extern "C" void tb710fu_aks_data_ready(dev_t);
extern "C" int native_aks_keybag_enabled(void);
extern "C" bool native_aks_state_enabled(void);
extern "C" bool native_aks_keybag_write_slot(uint32_t, const uint8_t *);
extern "C" int32_t tb710fu_aks_grace_read(uint32_t, uint32_t *);
extern "C" int32_t tb710fu_aks_grace_write(uint32_t, uint32_t, bool (*)(void *), void *);
extern "C" IOService *native_keyevents_allocate(void);
extern "C" int32_t native_aks_set_passcode_kernel(const uint8_t *, size_t, const uint8_t *, size_t, uint32_t);
extern "C" int32_t native_aks_verify_passcode_kernel(const uint8_t *, size_t);
extern "C" void native_aks_query_keybag_state(bool *, bool *, uint32_t *, uint32_t *);
int upstream_integration();
#include "grace_dispatch_test.h"
#include "login_dispatch_test.h"
#include "auth_counters_test.h"
#include "user_bag_dispatch_test.h"

// Capture the wire shape of the 26C5035r client. No disk or user data.
namespace fv {
using namespace unixnu::aks_refkey;
struct Reply {
    uint8_t bytes[256] = {};
    uint32_t size = 0;
    DerView payload() const {
        assert((size == 80 || size == 72) && bytes[0] == kTagSeq && bytes[1] == size - 2);
        assert(bytes[2] == kTagOctet && bytes[3] == 68);
        return {bytes + 4, 68};
    }
};

static IOReturn call(IOUserClient *c, unsigned sel, std::initializer_list<DerView> parts,
                     Reply &reply, uint32_t capacity = 256) {
    uint8_t body[512], wire[520];
    DerBuf entries{body, sizeof body}, request{wire, sizeof wire};
    for (auto v : parts) writeTlv(entries, kTagOctet, v.data, v.len);
    writeTlv(request, kTagSeq, body, entries.len);
    assert(entries.ok && request.ok);
    uint64_t in[4] = {3, 0, reinterpret_cast<uintptr_t>(wire), request.len};
    uint32_t count = sel == 85 ? 0 : sel == 76 ? 3 : sel == 74 ? 2 : 4;
    IOExternalMethodArguments args{count ? in + 4 - count : nullptr, count, nullptr, 0,
                                   reply.bytes, capacity};
    if (sel == 85) {
        args.structureInput = wire;
        args.structureInputSize = request.len;
    }
    auto rc = c->externalMethod(sel, &args);
    reply.size = rc == kIOReturnSuccess ? args.structureOutputSize : 0;
    return rc;
}

// Mirror the required decodes, not merely the presence of the field names.
static void checkState(IOUserClient *c, DerView blob, int kind, bool unbound) {
    uint8_t context[24] = {};
    Reply reply;
    assert(call(c, 85, {{context, sizeof context}, blob}, reply) == kIOReturnSuccess);
    DerView dict{reply.bytes, reply.size}, item, value;
    for (const char *key : {"kid", "id", "sr"}) {
        assert(dictFind(dict, key, item) && readExactTlv(item, kTagOctet, value));
        assert(value.len == (strcmp(key, "sr") ? 16u : 8u));
    }
    int64_t number;
    assert(dictFind(dict, "kt", item) && readInt(item, number) && number == kind);
    assert(dictFind(dict, "f", item) && readInt(item, number));
    assert(number == (unbound ? 1 << 27 : 0));
}

static void exercise(IOService *dev, IOUserClient *c) {
    uint8_t options[24] = {}, host[16] = {7}, sample[] = {0x41, 0, 0x42};
    options[8] = 2;
    DerView context{options, sizeof options}, uuid{host, sizeof host}, password{sample, sizeof sample};
    Reply original, verifier, bound, result;
    assert(call(c, 74, {context, {}, {}, uuid}, original) == kIOReturnSuccess);
    assert(original.size == 80);
    checkState(c, original.payload(), 1, true);
    auto prepare = [&] {
        assert(call(c, 76, {{}, password, uuid}, verifier) == kIOReturnSuccess);
        checkState(c, verifier.payload(), 0, false);
    };
    auto bind = [&](IOUserClient *client, DerView token, Reply &out) {
        return call(client, 84, {{}, password, verifier.payload(), token}, out);
    };
    prepare();
    IOUserClient *other = nullptr;
    assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &other) == kIOReturnSuccess);
    assert(bind(other, original.payload(), result) != kIOReturnSuccess);
    fixture::denyCopy = true;
    assert(bind(c, original.payload(), result) == kIOReturnBadArgument);
    fixture::denyCopy = false;
    original.bytes[30] ^= 1;
    assert(call(c, 85, {context, original.payload()}, result) != kIOReturnSuccess);
    assert(bind(c, original.payload(), result) != kIOReturnSuccess);
    original.bytes[30] ^= 1;
    verifier.bytes[44] ^= 1;
    assert(bind(c, original.payload(), result) != kIOReturnSuccess);
    verifier.bytes[44] ^= 1;
    sample[2] ^= 1;
    assert(bind(c, original.payload(), result) != kIOReturnSuccess);
    sample[2] ^= 1;
    assert(bind(c, original.payload(), result) != kIOReturnSuccess);
    prepare();
    assert(bind(c, original.payload(), bound) == kIOReturnSuccess && bound.size == 72);
    checkState(other, bound.payload(), 1, false);
    assert(!viewEq(original.payload(), bound.payload()));
    assert(bind(c, original.payload(), result) != kIOReturnSuccess);
    prepare();
    assert(bind(c, bound.payload(), result) != kIOReturnSuccess);
    assert(call(c, 74, {context, password, verifier.payload(), uuid}, result) == kIOReturnSuccess);
    checkState(c, result.payload(), 1, false);
    // A real old-format token from the upstream no-envelope call has no
    // authenticated binding bit. Neither query nor bind may claim it.
    uint64_t legacyIn[2] = {};
    Reply legacy;
    IOExternalMethodArguments old{legacyIn, 2, nullptr, 0, legacy.bytes, sizeof legacy.bytes};
    assert(c->externalMethod(74, &old) == kIOReturnSuccess);
    legacy.size = old.structureOutputSize;
    assert(!memcmp(legacy.payload().data, "UXAT", 4));
    prepare();
    assert(call(c, 85, {context, legacy.payload()}, result) != kIOReturnSuccess);
    assert(bind(c, legacy.payload(), result) != kIOReturnSuccess);
    // 26C5035r starts a *new* first-record request when the directory
    // service finds no unlock records. Replay the subsequent client calls
    // without mutating or assigning a state to the stale UXAT. A successful
    // 74 does not prove an APFS write or establish volume ownership.
    const Reply stale = legacy;
    const auto writesBefore = fixture::writes;
    Reply fresh;
    assert(call(other, 85, {context, legacy.payload()}, result) != kIOReturnSuccess);
    assert(call(other, 76, {{}, password, uuid}, verifier) == kIOReturnSuccess);
    assert(call(other, 74, {context, password, verifier.payload(), uuid}, fresh) == kIOReturnSuccess);
    assert(!memcmp(fresh.payload().data, "UXAB", 4));
    checkState(c, fresh.payload(), 1, false);
    assert(viewEq(stale.payload(), legacy.payload()));
    assert(call(other, 74, {context, password, verifier.payload(), uuid}, result) != kIOReturnSuccess);
    assert(fixture::writes == writesBefore);
    assert(call(c, 84, {{}, password, verifier.payload()}, result) == kIOReturnBadArgument);
    assert(call(c, 76, {{}, password, uuid}, verifier, 4) != kIOReturnSuccess);
    assert(other->clientClose() == kIOReturnSuccess);
    other->release();
}
} // namespace fv

static void checkGraceStorage() {
    using namespace fixture;
    constexpr uint32_t never = 0x7fffffffu;
    uint32_t value = 99;
    unsigned checks = 0;
    auto current = [](void *ctx) { return ++*static_cast<unsigned *>(ctx) <= 3; };
    auto save = [&](uint32_t seconds, unsigned prior = 0) {
        checks = prior;
        return tb710fu_aks_grace_write(501, seconds, current, &checks);
    };
    auto failedClosed = [&] {
        value = 99;
        assert(tb710fu_aks_grace_read(501, &value) != 0 && value == 0);
    };
    auto immediateOnDisk = [&] {
        assert(!memcmp(graceImage, graceImage + 4096, 4096));
        assert(unixnu::aks_crypto::loadLe32(graceImage + 8) == 0);
        assert(unixnu::aks_crypto::loadLe32(graceImage + 16) == UINT32_MAX);
    };
    assert(tb710fu_aks_grace_read(501, &value) == 0 && value == 0 && !graceExists);
    assert(save(5, 3) != 0 && !graceExists && !graceWrites);
    assert(save(never + 1) != 0 && !graceExists && !graceWrites);
    assert(save(5) == 0 && checks == 3 && graceSize == sizeof graceImage);
    assert(tb710fu_aks_grace_read(501, &value) == 0 && value == 5);
    assert(tb710fu_aks_grace_read(502, &value) == 0 && value == 0);
    assert(save(never) == 0);
    assert(tb710fu_aks_grace_read(501, &value) == 0 && value == never);
    graceImage[4096 + 8] ^= 1; // torn update cannot fall back to the older page
    failedClosed();
    assert(save(5) == 0);
    graceImage[8] ^= 1;
    graceImage[4096 + 8] ^= 1; // matching values, incorrect complements
    failedClosed();
    assert(save(5) == 0);
    graceDevice = 12;
    failedClosed();
    graceDevice = 7;
    assert(save(5) == 0);
    denyAlloc = true;
    failedClosed();
    denyAlloc = false;
    failedClosed(); // recovery alone must not reactivate a stale grace period
    assert(save(5) == 0);
    mode = 0644;
    failedClosed();
    mode = 0600;
    assert(save(5) == 0);
    for (unsigned prior : {2u, 1u}) { // stale before publication or after readback
        assert(save(never, prior) != 0);
        failedClosed();
        immediateOnDisk();
        assert(save(5) == 0);
    }
    failGraceSyncAt = graceSyncs + 2;
    assert(save(never) != 0);
    failedClosed();
    immediateOnDisk();
    assert(save(5) == 0);
    graceShortRead = true;
    assert(save(never) != 0);
    graceShortRead = false;
    failedClosed();
    immediateOnDisk();
    assert(save(0) == 0 && tb710fu_aks_grace_read(501, &value) == 0 && value == 0);
    assert(!exists && !writes && !allocations && graceWrites && graceSyncs);
}

static void checkSelectors(bool enabled) {
    IOService *dev = native_keyevents_allocate();
    assert(dev->start(nullptr));
    IOUserClient *c = nullptr;
    assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &c) == kIOReturnSuccess);
    uint64_t in[3] = {}, out = 0;
    uint8_t buffer[256] = {};
    IOExternalMethodArguments args{in, 3, nullptr, 0, buffer, sizeof buffer};
    auto rc = c->externalMethod(76, &args);
    if (enabled) {
        assert(rc == kIOReturnSuccess && args.structureOutputSize == 72);
        assert(buffer[0] == 0x30 && buffer[1] == 70 && buffer[2] == 4 && buffer[3] == 68);
        args.scalarInputCount = 2;
        assert(c->externalMethod(76, &args) == kIOReturnBadArgument);
        fv::exercise(dev, c);
    } else {
        assert(static_cast<uint32_t>(rc) == 0xe00002c7u);
    }
    for (uint32_t sel : {17, 31, 35}) {
        in[0] = -501;
        args = {in, 1, nullptr, 0, buffer, sizeof buffer};
        assert(static_cast<uint32_t>(c->externalMethod(sel, &args)) == 0xe00002f0u);
        in[0] = -6;
        assert(c->externalMethod(sel, &args) == kIOReturnSuccess);
    }
    args = {};
    assert(c->externalMethod(102, &args) == kIOReturnSuccess);
    args = {nullptr, 0, &out, 1};
    assert(c->externalMethod(103, &args) == kIOReturnSuccess && out == 1);
    assert(c->clientClose() == kIOReturnSuccess);
    c->release();
    dev->stop(nullptr);
    dev->release();
}

int main(int argc, char **argv) {
    using namespace fixture;
    assert(argc == 2);
    auto is = [&](const char *arg) { return !strcmp(argv[1], arg); };
    const bool loginRead = is("login-reload") || is("login-baseline") || is("login-legacy") || is("login-rollback");
    const bool reload = is("reload") || loginRead || is("auth-counters") || is("user-reload") ||
                        is("user-fresh-reload");
#ifdef _WIN32
    if (is("save") || is("login-save") || is("user-save") || is("user-fresh"))
        assert(_setmode(_fileno(stdout), _O_BINARY) != -1);
    if (reload) assert(_setmode(_fileno(stdin), _O_BINARY) != -1);
#endif
    const uint8_t sample[] = {0x21, 0x54, 0x62, 0x37};
    if (is("absent")) omitKeybagArg = true;
    if (is("disabled")) keybag = 0;
    if (is("aks-off")) aks = 0;
    if (is("ram")) store = 1;
    if (is("wrong-parent")) device = 12;
    if (is("readonly")) mountFlags = MNT_RDONLY;
    if (is("oom")) denyAlloc = true;
    if (is("wrong-device")) { exists = true; fileDevice = 12; }
    if (is("unsafe-mode")) { exists = true; mode = 0644; }
    if (is("truncated")) { exists = true; size = 4096; }
    if (is("short-read")) { exists = true; shortRead = true; }
    if (is("corrupt")) { exists = true; memset(image, 0x55, sizeof image); }
    if (reload) {
        exists = true;
        assert(fread(image, 1, sizeof image, stdin) == sizeof image);
    }
    assert(!native_aks_keybag_enabled());
    assert(native_aks_state_enabled() == (aks && (!keybag || omitKeybagArg)));
    tb710fu_aks_data_ready(is("nodev") ? NODEV : 7);
    assert(!allocations && !writes);
    if (omitKeybagArg || !keybag || !aks) {
        assert(!native_aks_keybag_enabled() && !opens && !lookups);
        if (aks) checkSelectors(false);
        assert(!native_aks_keybag_write_slot(0, image) && !opens);
    } else if (is("user-fresh") || is("user-fresh-reload") || is("user-fresh-write-failure")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled() && opens == 1);
        user_bag_dispatch_test::fresh(reload, is("user-fresh-write-failure"));
    } else if (is("user-save") || is("user-reload")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled() && opens == 1);
        user_bag_dispatch_test::exercise(sample, sizeof sample, is("user-reload"));
    } else if (is("auth-counters")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled() && opens == 1);
        auth_counters_test::exercise(sample, sizeof sample);
    } else if (loginRead || is("login-save")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled() && opens == 1);
        login_dispatch_test::exercise(sample, sizeof sample, argv[1]);
    } else if (is("grace-dispatch") || is("grace-soft")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled());
        grace_dispatch_test::exercise(sample, sizeof sample, is("grace-dispatch"));
    } else if (is("fresh") || is("reload") || is("save") || is("write-failure")) {
        assert(native_aks_state_enabled() && native_aks_keybag_enabled() && opens == 1);
        tb710fu_aks_data_ready(7);
        assert(opens == 1);
        if (is("save")) {
            assert(native_aks_set_passcode_kernel(nullptr, 0, sample, sizeof sample,
                   unixnu::aks_keybag::kKdfPbkdf2Sha256) == 0);
            assert(writes && syncs && size == sizeof image);
            assert(fwrite(image, 1, sizeof image, stdout) == sizeof image);
        } else if (is("reload")) {
            bool hasPw = false, locked = false;
            native_aks_query_keybag_state(&hasPw, &locked, nullptr, nullptr);
            assert(hasPw && locked);
            assert(native_aks_verify_passcode_kernel(sample, sizeof sample - 1) != 0);
            assert(native_aks_verify_passcode_kernel(sample, sizeof sample) == 0);
        } else if (is("write-failure")) {
            device = 11;
            assert(!native_aks_keybag_write_slot(0, image) && !writes && !exists);
            device = 7;
            failSync = true;
            assert(native_aks_set_passcode_kernel(nullptr, 0, sample, sizeof sample,
                   unixnu::aks_keybag::kKdfPbkdf2Sha256) != 0 && syncs);
        } else {
            checkSelectors(true);
            assert(!writes && !exists);
            checkGraceStorage();
            assert(upstream_integration() == 0 && writes && syncs);
        }
    } else {
        assert(!native_aks_state_enabled() && !native_aks_keybag_enabled());
        assert(!native_aks_keybag_write_slot(0, image) && !writes);
        IOService *dev = native_keyevents_allocate();
        IOUserClient *client = nullptr;
        assert(dev->start(nullptr));
        assert(dev->newUserClient(nullptr, nullptr, 0, nullptr, &client) == kIOReturnNotReady);
        assert(client == nullptr);
        dev->stop(nullptr);
        dev->release();
    }
    assert(!allocations);
}
