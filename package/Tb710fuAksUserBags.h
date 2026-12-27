// SPDX-License-Identifier: BSD-2-Clause-Patent
// User-bag ABI reference: onepluspad-2pro-macos v0.8.0 (7aad8cf6),
// KeyStoreStandIn.cpp. See LICENSE.OnePlusKeyStore. Inlined after the device
// implementation. UID metadata alone never unlocks the underlying keybag.
#pragma once
namespace tb710fu_aks_user {
namespace grace = tb710fu_aks_grace;

// XNU ac9718f IOUserClient.cpp:4132, IOService.cpp:7574-7580. Each
// console-user publication installs a newly deserialized array on the root.
// Keep the old object alive to catch switching away and back to the same
// audit session. A same-named property on IOResources is not authoritative.
#ifdef TB710FU_AKS_GRACE_HOST_TEST
extern uint64_t testConsolePublication;
#endif
struct ConsolePin {
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    uint64_t value = 0;
    void capture() { value = testConsolePublication; }
#else
    OSObject *value = nullptr;
    void capture() {
        IORegistryEntry *root = IORegistryEntry::getRegistryRoot();
        value = root ? root->copyProperty(kIOConsoleUsersKey) : nullptr;
    }
    ~ConsolePin() { if (value) value->release(); }
#endif
    ConsolePin() = default;
    ConsolePin(const ConsolePin &) = delete;
    ConsolePin &operator=(const ConsolePin &) = delete;
    void swap(ConsolePin &other) {
        auto prior = value;
        value = other.value;
        other.value = prior;
    }
};

struct StageState {
    bool active, unlocked;
    uint32_t uid;
    uint64_t binding;
    bool authorized = false;
    uint64_t source = 0, revision = 0, device = 0;
    uint32_t effective = 0;
    grace::authority::Caller issuer{};
    bool awaitingLogin = false;
};

struct Stage : StageState {
    ConsolePin console;
    void replace(StageState state, ConsolePin &replacement) {
        static_cast<StageState &>(*this) = state;
        console.swap(replacement); // the displaced reference is released outside the guard
    }
};

struct Record {
    Record *next;
    uint32_t uid;
    bool registered, unlocked;
    uint64_t binding;
    uint64_t revision = 0;
    bool awaitingLogin = false;
    // Zero binding denotes an implicit session. Unload preserves the last
    // nonzero binding and invalidates any handles staged against it.
    bool unloaded() const { return !registered && binding != 0; }
};

struct Store {
    Record *head;
    uint64_t serial;
    bool stopped;

    Record *find(uint32_t uid) {
        for (Record *r = head; r; r = r->next)
            if (r->uid == uid) return r;
        return nullptr;
    }

    void stop() {
        Record *list;
        {
            KeybagLockGuard guard;
            stopped = true;
            list = head;
            head = nullptr;
        }
        while (list) {
            Record *next = list->next;
            native_aks_keybag_free_scratch(list, sizeof(Record));
            list = next;
        }
    }
};

// A connection can outlive stop/detach. Keep the embedded store alive until
// final client destruction. No release occurs inside the keybag guard.
struct StoreRef {
    IOService *owner = nullptr;
    Store *store = nullptr;
    StoreRef() = default;
    StoreRef(const StoreRef &) = delete;
    StoreRef &operator=(const StoreRef &) = delete;
    void attach(IOService *provider, Store *data) {
        provider->retain();
        owner = provider;
        store = data;
    }
    ~StoreRef() { if (owner) owner->release(); }
};

static bool handle(uint64_t raw, int32_t &value) {
    value = static_cast<int32_t>(static_cast<uint32_t>(raw));
    return !(raw >> 32) || (value < 0 && (raw >> 32) == UINT32_MAX);
}

static bool validUid(uint32_t uid) { return uid >= 500 && uid <= 0x7fffffffu; }

static bool readyLocked() {
    return gKeybag.isInitialized() && !gKeybag.isCorrupted() && gKeybag.unlockedSinceBoot();
}

static bool openLocked() { return readyLocked() && !tb710fu_aks_grace::deviceLocked(); }

// OnePlus be95309b, KeyStoreStandIn.cpp:2582-2617. After a cold load,
// macOS may send only the password-bearing device unlock, without a
// separate user unlock. Keep the board's verifier and the original binding.
struct LoginBinding {
    grace::Session session{};
    uint64_t binding = 0, device = 0;

    void capture(Store *store, uint64_t raw) {
        if (!store) return;
        session = tb710fu_aks_login::auditSession();
        int32_t h;
        if (!validUid(session.uid) || !handle(raw, h) ||
            (h != -3 && h != -static_cast<int32_t>(session.uid))) return;
        KeybagLockGuard guard;
        if (guard.error || store->stopped) return;
        Record *r = store->find(session.uid);
        if (r && r->registered && r->awaitingLogin) {
            binding = r->binding;
            device = grace::deviceStateGeneration;
        }
    }

    // Called under the same guard as a successful passcode verification.
    void completeLocked(Store *store) const {
        if (!binding || store->stopped || device != grace::deviceStateGeneration || !openLocked()) return;
        Record *r = store->find(session.uid);
        if (!r || !r->registered || r->binding != binding || !r->awaitingLogin) return;
        r->awaitingLogin = false;
        r->unlocked = true;
        ++r->revision;
    }
};

// Management is checked independently by manage(). Use the same signed
// caller and audit-session check as the per-user configuration reader.
struct LoadCaller {
    grace::authority::Caller identity{};
    ConsolePin first, last;
    bool valid = false;
    void capture() {
        first.capture();
        valid = first.value && grace::authority::caller(grace::authority::Role::UserConfigRead, identity);
    }
    bool current(uint32_t uid) {
        if (!valid || identity.session.uid != uid) return false;
        last.capture();
        return first.value == last.value;
    }
    bool matches(const Stage &stage, const Record *r, const Caller &caller) {
        return r && r->registered && stage.source && r->binding == stage.source &&
               r->revision == stage.revision && stage.device == grace::deviceStateGeneration &&
               caller.manage && caller.uid == stage.effective &&
               stage.console.value == first.value && identity.pid == stage.issuer.pid &&
               identity.version == stage.issuer.version &&
               grace::sameSession(identity.session, stage.issuer.session) && current(stage.uid);
    }
};

static IOReturn input(IOExternalMethodArguments *a, uint8_t *out, size_t cap, size_t &size) {
    if (auto *mem = a->structureInputDescriptor) {
        size = mem->getLength();
        if (a->structureInput || !size || size > cap) return kIOReturnBadArgument;
        IOReturn rc = mem->prepare();
        if (rc != kIOReturnSuccess) return rc;
        const size_t copied = mem->readBytes(0, out, size);
        mem->complete();
        return copied == size ? kIOReturnSuccess : kIOReturnVMError;
    }
    size = a->structureInputSize;
    if (!a->structureInput || !size || size > cap) return kIOReturnBadArgument;
    __builtin_memcpy(out, a->structureInput, size);
    return kIOReturnSuccess;
}

// Device-bound consistency marker only. Neither a wrapping key nor a credential.
static bool metadataDigest(uint32_t uid, uint8_t domain, uint8_t digest[32]) {
    uint8_t device[32], encoded[4];
    if (!deviceKey(device)) return false;
    unixnu::aks_crypto::storeLe32(encoded, uid);
    Sha256 sha;
    static const uint8_t label[] = "TB710FU user bag v1";
    sha.update(label, sizeof(label) - 1);
    sha.update(&domain, 1);
    sha.update(device, sizeof(device));
    sha.update(encoded, sizeof(encoded));
    sha.final(digest);
    unixnu::aks_crypto::wipeMemory(device, sizeof(device));
    return true;
}

constexpr size_t markerBytes = 24;
static bool marker(uint32_t uid, uint8_t out[markerBytes]) {
    uint8_t digest[32];
    if (!metadataDigest(uid, 'B', digest)) return false;
    __builtin_memcpy(out, "UKB2", 4);
    unixnu::aks_crypto::storeLe32(out + 4, 1);
    unixnu::aks_crypto::storeLe32(out + 8, uid);
    unixnu::aks_crypto::storeLe32(out + 12, 0);
    __builtin_memcpy(out + 16, digest, 8);
    unixnu::aks_crypto::wipeMemory(digest, sizeof(digest));
    return true;
}

static IOReturn beginStage(Store &store, Stage &stage, const Caller &caller, bool load, IOExternalMethodArguments *a) {
    if (!a->scalarOutput || a->scalarOutputCount != 1 || a->scalarInputCount > (load ? 0u : 7u))
        return kIOReturnBadArgument;
    uint32_t uid = 0;
    if (load) {
        uint8_t blob[markerBytes], expected[markerBytes];
        size_t size;
        IOReturn rc = input(a, blob, sizeof(blob), size);
        if (rc != kIOReturnSuccess) return rc;
        if (size != markerBytes) return kIOReturnBadArgument;
        uid = unixnu::aks_crypto::loadLe32(blob + 8);
        if ((uid && !validUid(uid)) || !marker(uid, expected) ||
            __builtin_memcmp(blob, expected, markerBytes)) return kAksError;
    }
    LoadCaller issued;
    ConsolePin empty;
    if (load && uid) issued.capture();
    {
        KeybagLockGuard guard;
        if (guard.error || store.stopped) return kIOReturnNotReady;
        // Unknown optional scalar arguments are never interpreted as credentials.
        StageState next{true, !load && openLocked(), uid, 0};
        next.awaitingLogin = load;
        const Record *r = load && uid ? store.find(uid) : nullptr;
        if (r && r->registered && !r->unlocked && openLocked() && issued.current(uid)) {
            next.source = r->binding;
            next.revision = r->revision;
            next.device = grace::deviceStateGeneration;
            next.effective = caller.uid;
            next.issuer = issued.identity;
        }
        stage.replace(next, next.source ? issued.first : empty);
    }
    a->scalarOutput[0] = 1;
    return kIOReturnSuccess;
}

// Only authorized management can introduce a UID. Keep an unloaded
// record until service stop so an implicit lookup cannot revive its session.
static IOReturn bind(Store &store, Stage &stage, const Caller &caller, uint32_t uid) {
    if (!validUid(uid)) return kIOReturnBadArgument;
    LoadCaller now;
    now.capture();
    ConsolePin displaced;
    auto *spare = static_cast<Record *>(native_aks_keybag_alloc_scratch(sizeof(Record)));
    IOReturn rc = kIOReturnSuccess;
    {
        KeybagLockGuard guard;
        Record *r = store.find(uid);
        if (guard.error || store.stopped) rc = kIOReturnNotReady;
        else if (!stage.active || (stage.uid && stage.uid != uid)) rc = kAksError;
        else if (stage.binding) {
            if (!r || !r->registered || stage.binding != r->binding) rc = kAksNotFound;
        } else if (!r && !spare) rc = kIOReturnNoMemory;
        else {
            // First registration and retaining an already-open record use
            // their existing rules, including boot without a console. Only
            // reopening a locked registration needs a fresh grant.
            const bool unlocked = stage.unlocked && openLocked() &&
                (!r || r->unlocked || (stage.authorized && now.matches(stage, r, caller)));
            // A reload cannot turn an explicit lock or unload into a new login.
            const bool awaitingLogin = stage.awaitingLogin && !unlocked &&
                (!r || (r->registered && r->awaitingLogin));
            if (!r) {
                r = spare;
                spare = nullptr;
                *r = {store.head, uid, false, false, 0};
                store.head = r;
            }
            r->registered = true;
            r->unlocked = unlocked;
            r->awaitingLogin = awaitingLogin;
            r->binding = ++store.serial;
            stage.replace({true, unlocked, uid, r->binding}, displaced);
        }
    }
    if (spare) native_aks_keybag_free_scratch(spare, sizeof(Record));
    return rc;
}

static IOReturn setSession(Store &store, uint32_t uid, bool unlock) {
    if (!validUid(uid)) return kIOReturnBadArgument;
    auto *spare = static_cast<Record *>(native_aks_keybag_alloc_scratch(sizeof(Record)));
    IOReturn rc = kIOReturnSuccess;
    {
        KeybagLockGuard guard;
        Record *r = store.find(uid);
        if (guard.error || store.stopped) rc = kIOReturnNotReady;
        else if (r && r->unloaded()) rc = kAksNotFound;
        else if (unlock && !openLocked()) rc = kAksNotPermitted;
        else if (r) { r->awaitingLogin = false; r->unlocked = unlock; ++r->revision; }
        else if (!spare) rc = kIOReturnNoMemory;
        else {
            *spare = {store.head, uid, false, unlock, 0};
            store.head = spare;
            spare = nullptr;
        }
    }
    if (spare) native_aks_keybag_free_scratch(spare, sizeof(Record));
    return rc;
}

static IOReturn manage(Store &store, Stage &stage, const Caller &caller, uint32_t sel,
                       int32_t h, IOExternalMethodArguments *a) {
    if (!caller.manage) {
        // A transferred or no-longer-authorized client cannot preserve a
        // staged grant by retrying the bind after its authority changes back.
        if (h == 1 && (sel == 5 || sel == 12 || sel == 13)) {
            KeybagLockGuard guard;
            stage.authorized = false;
        }
        return kAksNotPermitted;
    }
    if (sel == 2 || sel == 6) return beginStage(store, stage, caller, sel == 6, a);
    const uint32_t count = a->scalarInputCount;
    if (a->scalarOutputCount || !count) return kIOReturnBadArgument;
    if (sel == 5) {
        int32_t target;
        if (h != 1 || count < 2 || count > 5 || !handle(a->scalarInput[1], target) ||
            (target != -3 && target < 500)) return kIOReturnBadArgument;
        return bind(store, stage, caller, target == -3 ? caller.uid : static_cast<uint32_t>(target));
    }
    if (count > (sel == 12 ? 5u : 1u)) return kIOReturnBadArgument;
    if (h < 0 && (sel == 12 || sel == 13))
        return setSession(store, 0u - static_cast<uint32_t>(h), sel == 12);
    uint32_t uid = 0;
    LoadCaller now;
    if (h == 1 && sel == 12) now.capture();
    ConsolePin displaced;
    {
        KeybagLockGuard guard;
        if (guard.error || store.stopped) return kIOReturnNotReady;
        if (h == 1) {
            if (!stage.active) return kAksNotFound;
            if (sel == 4) {
                stage.replace({}, displaced);
                return kIOReturnSuccess;
            }
            uid = stage.uid;
        } else {
            uid = 0u - static_cast<uint32_t>(h);
            if (h >= 0 || !validUid(uid)) return kIOReturnBadArgument;
        }
        Record *r = store.find(uid);
        if (h == 1 && !stage.binding) r = nullptr;
        else if (!r || !r->registered || (h == 1 && stage.binding != r->binding))
            return kAksNotFound;
        if (sel == 4) {
            r->registered = r->unlocked = false;
            return kIOReturnSuccess;
        }
        if (sel == 12 || sel == 13) {
            if (sel == 12 && !openLocked()) return kAksNotPermitted;
            if (r) { r->awaitingLogin = false; r->unlocked = sel == 12; ++r->revision; }
            else {
                stage.awaitingLogin = false;
                stage.unlocked = sel == 12;
                stage.authorized = sel == 12 && now.matches(stage, store.find(uid), caller);
            }
            return kIOReturnSuccess;
        }
    }
    uint8_t blob[markerBytes];
    return marker(uid, blob) ? writeOutput(a, blob, sizeof(blob)) : kAksError;
}

static IOReturn stateOutput(IOExternalMethodArguments *a, int32_t h, bool unlocked) {
    uint8_t der[160];
    DerWriter w{der, sizeof(der)};
    w.put(0x31); w.put(0); // All entries together fit the short DER length form.
    putIntEntry(w, "ss", unlocked ? kUnlockedSinceBoot : 1);
    putIntEntry(w, "sls", unlocked ? 0 : 1);
    const char *fields[] = {"sb", "sfa", "sgs", "sas", "sgpe", "srcd", "sms"};
    for (const char *field : fields) putIntEntry(w, field, 0);
    // Minimal signed, big-endian DER INTEGER for the canonical handle.
    const uint32_t bits = static_cast<uint32_t>(h);
    unsigned n = 4;
    while (n > 1 && (bits >> (8 * (n - 1)) & 255u) == (h < 0 ? 255u : 0u) &&
           ((bits >> (8 * (n - 1) - 1)) & 1u) == (h < 0 ? 1u : 0u)) --n;
    w.put(0x30); w.len(6 + n); w.put(0x0c); w.put(2); w.put('b'); w.put('h');
    w.put(2); w.len(n);
    while (n) w.put(static_cast<uint8_t>(bits >> (8 * --n)));
    if (!w.ok || w.n - 2 >= 128) return kIOReturnNoSpace;
    der[1] = static_cast<uint8_t>(w.n - 2);
    return writeOutput(a, der, w.n);
}

static bool own(const Caller &c, uint32_t uid) {
    return c.keys && validUid(c.uid) && c.uid == uid;
}

// A logged-in keys client may precede the daemon's first registration.
// An explicit lock or unload always takes precedence over this implicit view.
static IOReturn lookup(Store &store, const Caller &c, uint32_t uid, bool &unlocked,
                       uint64_t *binding = nullptr) {
    if (!validUid(uid) || (!c.manage && !own(c, uid))) return kAksNotFound;
    Record *r = store.find(uid);
    if ((r && r->unloaded()) || ((!r || !r->registered) && !own(c, uid))) return kAksNotFound;
    unlocked = !r || r->unlocked;
    if (binding) *binding = r ? r->binding : 0;
    return kIOReturnSuccess;
}

// OnePlus KeyStoreStandIn.cpp@c5dee36f:2808-2818,2852-2863. Configuration
// is readable independently of lock state. Never expose device UUIDs here.
static IOReturn configuration(Store &store, const Caller &c, uint32_t uid,
                              IOExternalMethodArguments *a) {
    namespace grace = tb710fu_aks_grace;
    if (a->scalarInputCount != 1 || a->scalarOutputCount) return kIOReturnBadArgument;
    grace::authority::Caller issued;
    if (!grace::authority::caller(grace::authority::Role::UserConfigRead, issued) ||
        issued.session.uid != uid) return kAksNotFound;
    auto snapshot = [&](const Caller &caller, uint64_t &binding) -> IOReturn {
        KeybagLockGuard guard;
        if (guard.error || store.stopped) return kIOReturnNotReady;
        bool unlocked;
        return lookup(store, caller, uid, unlocked, &binding);
    };
    uint64_t before, after;
    IOReturn rc = snapshot(c, before);
    if (rc) return rc;
    // Keep only the binding number across the unlocked Data read. Unload
    // followed by a new registration of the same UID changes this number.
    uint32_t seconds;
    rc = static_cast<IOReturn>(grace::Backend{}.readCurrent(seconds, &issued.session));
    if (rc) return rc;
    rc = snapshot(currentCaller(), after);
    if (rc) return rc;
    if (before != after || !grace::Backend::stillCurrent(&issued)) return kAksNotFound;

    uint8_t der[32];
    DerWriter w{der, sizeof(der)};
    w.put(0x31); w.len(entrySize("cf", 1) + entrySize("gp", seconds));
    putIntEntry(w, "cf", 1);
    putIntEntry(w, "gp", seconds);
    return w.ok ? writeOutput(a, der, w.n) : kIOReturnNoSpace;
}

static IOReturn query(Store &store, const Stage &stage, const Caller &c, uint32_t sel,
                      int32_t h, IOExternalMethodArguments *a) {
    if (sel == 14) {
        // GetSystem takes an output capacity and returns one handle, as in the device path.
        if (a->scalarInputCount != 1 || !a->scalarOutput || !a->scalarOutputCount)
            return kIOReturnBadArgument;
    } else if (sel != 160 && sel != 23) {
        const bool scalar = sel == 7 || sel == 40;
        if (a->scalarInputCount != (sel == 40 ? 2u : 1u) ||
            (scalar ? !a->scalarOutput || a->scalarOutputCount != 1 : a->scalarOutputCount != 0))
            return kIOReturnBadArgument;
    }
    if (sel == 23 && a->scalarInputCount != 1) return kIOReturnBadArgument;
    uint32_t uid = 0;
    bool unlocked = false;
    if (sel == 14) {
        if (h != -3 && h < 500) return kAksNotFound;
        uid = h == -3 ? c.uid : static_cast<uint32_t>(h);
    } else if (h == -2) {
        if (!own(c, c.uid)) return kAksNotFound;
        uid = c.uid;
    } else if (h != 1) {
        if (h >= 0) return kAksNotFound;
        uid = 0u - static_cast<uint32_t>(h);
    }
    {
        KeybagLockGuard guard;
        if (guard.error || store.stopped) return kIOReturnNotReady;
        if (h == 1) {
            if (!c.manage || !stage.active) return kAksNotFound;
            uid = stage.uid;
            unlocked = stage.unlocked;
            if (stage.binding) {
                Record *r = store.find(uid);
                if (!r || !r->registered || r->binding != stage.binding) return kAksNotFound;
                unlocked = r->unlocked;
            }
        } else {
            IOReturn rc = lookup(store, c, uid, unlocked);
            if (rc != kIOReturnSuccess) return rc;
            h = -static_cast<int32_t>(uid);
        }
        unlocked = unlocked && openLocked();
    }
    switch (sel) {
    case 7: a->scalarOutput[0] = unlocked ? kUnlockedSinceBoot : 1; break;
    case 14:
        a->scalarOutput[0] = static_cast<uint64_t>(static_cast<int64_t>(h));
        a->scalarOutputCount = 1;
        break;
    case 17: case 35: return stateOutput(a, h, unlocked);
    case 23: {
        uint8_t digest[32];
        if (!metadataDigest(uid, 'U', digest)) return kAksError;
        a->scalarOutputCount = 0;
        IOReturn rc = writeOutput(a, digest, 16);
        unixnu::aks_crypto::wipeMemory(digest, sizeof(digest));
        return rc;
    }
    case 40: a->scalarOutput[0] = 0; break; // no pending generation change
    case 160: a->scalarOutputCount = 0; break;
    default: return kAksUnsupported;
    }
    return kIOReturnSuccess;
}

struct KeyBuffers {
    uint8_t in[unixnu::aks_keybag::kWrapMaxBlobBytes], out[unixnu::aks_keybag::kWrapMaxBlobBytes];
    ~KeyBuffers() { unixnu::aks_crypto::wipeMemory(this, sizeof(*this)); }
};

// Pin descriptor output before any first-use persistence. Release it after
// the keybag guard, including on an authorization or slot-write failure.
struct WrapOutput {
    IOMemoryDescriptor *pinned = nullptr;
    ~WrapOutput() { if (pinned) pinned->complete(); }

    IOReturn prepare(IOExternalMethodArguments *a, size_t plainLen) {
        const size_t needed = unixnu::aks_keybag::kWrapHeaderBytes + 16u + ((plainLen + 7u) & ~size_t(7));
        auto *mem = a->structureOutputDescriptor;
        if (!mem) return a->structureOutput && a->structureOutputSize >= needed ?
                         kIOReturnSuccess : kIOReturnNoSpace;
        if (mem->getLength() < needed) return kIOReturnNoSpace;
        const IOReturn rc = mem->prepare();
        if (rc == kIOReturnSuccess) pinned = mem;
        return rc;
    }
};

static IOReturn initializeBlankLocked(uint32_t rawClass) {
    if (gKeybag.generation() || gKeybag.hasPasscode() || gKeybag.hasOwnership())
        return kIOReturnSuccess; // existing key material is exclusively the engine's responsibility
    if (!openLocked()) return kAksNotPermitted;
    unixnu::aks_keybag::ClassIndex idx;
    if (!unixnu::aks_keybag::mapProtectionClass(rawClass, idx) || idx == unixnu::aks_keybag::kIdxP)
        return kAksNotFound;
    // The provider's passwordless KEK derivation has no failure return. Check
    // its device callback explicitly before requesting any random slot keys.
    const auto cb = makeKeybagCallbacks();
    uint8_t material[unixnu::aks_keybag::kKeyBytes];
    const bool available = cb.deviceKey && cb.deviceKey(cb.ctx, material);
    unixnu::aks_crypto::wipeMemory(material, sizeof(material));
    if (!available) return kIOReturnNotReady;
    return static_cast<IOReturn>(gKeybag.initPasswordless(cb));
}

static IOReturn keys(Store &store, const Caller &c, bool wrap, int32_t h, IOExternalMethodArguments *a) {
    if (!own(c, c.uid) || (h != -2 && h != -static_cast<int32_t>(c.uid))) return kAksNotPermitted;
    if (a->scalarInputCount != 2 || a->scalarInput[1] > UINT32_MAX ||
        (wrap ? !a->scalarOutput || a->scalarOutputCount != 1 : a->scalarOutputCount != 0))
        return kIOReturnBadArgument;
    const uint32_t rawClass = static_cast<uint32_t>(a->scalarInput[1]);
    KeyBuffers b;
    size_t size, outLen = 0;
    IOReturn rc = input(a, b.in, wrap ? unixnu::aks_keybag::kWrapMaxPlainBytes : sizeof(b.in), size);
    if (rc != kIOReturnSuccess) return rc;
    WrapOutput output;
    if (wrap) {
        rc = output.prepare(a, size);
        if (rc != kIOReturnSuccess) return rc;
    }
    const bool legacy = !wrap && (size < 4 || unixnu::aks_crypto::loadLe32(b.in) != unixnu::aks_keybag::kWrapMagic);
    {
        KeybagLockGuard guard;
        bool unlocked = false;
        if (guard.error || store.stopped || !readyLocked() ||
            lookup(store, c, c.uid, unlocked) != kIOReturnSuccess || !unlocked) return kAksNotPermitted;
        // A passwordless soft lock leaves the engine's class keys resident.
        // Apply the same current lock policy as a passcode-backed session.
        if (tb710fu_aks_grace::deviceLocked() && !gKeybag.isLocked()) {
            unixnu::aks_keybag::ClassIndex idx;
            if (!unixnu::aks_keybag::mapProtectionClass(rawClass, idx) ||
                (idx != unixnu::aks_keybag::kIdxC && idx != unixnu::aks_keybag::kIdxD))
                return kAksNotPermitted;
        }
        if (legacy) {
            unixnu::aks_keybag::ClassIndex idx;
            if (!openLocked() || !unixnu::aks_keybag::mapProtectionClass(rawClass, idx) ||
                (idx == unixnu::aks_keybag::kIdxP && !gKeybag.hasPasscode())) return kAksNotPermitted;
        } else if (wrap) {
            rc = initializeBlankLocked(rawClass);
            if (rc != kIOReturnSuccess) return rc;
            rc = static_cast<IOReturn>(gKeybag.wrapUserKey(c.uid, rawClass, b.in, size, b.out, sizeof(b.out), outLen));
        } else if (size >= 5 && b.in[4] == 3) {
            rc = static_cast<IOReturn>(gKeybag.unwrapUserKey(c.uid, rawClass, b.in, size, b.out, sizeof(b.out), outLen));
        } else if (size >= 5 && (b.in[4] == 1 || b.in[4] == 2)) {
            rc = static_cast<IOReturn>(gKeybag.unwrapKey(rawClass, b.in, size, b.out, sizeof(b.out), outLen));
        } else return kAksError;
    }
    if (legacy) {
        // R13 pre-envelope read only. Use the checked copy, never re-read
        // the descriptor, and never try this path for an envelope failure.
        IOExternalMethodArguments copy = *a;
        copy.structureInputDescriptor = nullptr;
        copy.structureInput = b.in;
        copy.structureInputSize = static_cast<uint32_t>(size);
        rc = unwrapKey(&copy);
        if (rc == kIOReturnSuccess) {
            a->structureOutputSize = copy.structureOutputSize;
            a->structureOutputDescriptorSize = copy.structureOutputDescriptorSize;
        }
        return rc;
    }
    if (rc != kIOReturnSuccess) return rc;
    if (output.pinned) {
        if (output.pinned->writeBytes(0, b.out, outLen) != outLen) return kIOReturnVMError;
        a->structureOutputDescriptorSize = static_cast<uint32_t>(outLen);
    } else rc = writeOutput(a, b.out, outLen);
    if (wrap && rc == kIOReturnSuccess) a->scalarOutput[0] = rawClass;
    return rc;
}

// A false result preserves the original device selector. Once a user handle
// is identified, no error can fall through to device keys or slot operations.
static bool dispatch(Store *store, Stage &stage, uint32_t sel, IOExternalMethodArguments *a, IOReturn &rc) {
    int32_t h = 0;
    switch (sel) {
    case 31:
        if (!a->scalarInputCount || !a->scalarInput || !handle(a->scalarInput[0], h) ||
            h >= 0 || !validUid(0u - static_cast<uint32_t>(h))) return false;
        break;
    case 2: case 3: case 4: case 5: case 6: case 7: case 10: case 11: case 12:
    case 13: case 14: case 17: case 23: case 35: case 40: case 160: break;
    default: return false;
    }
    if (!keybagModeEnabled()) return false;
    rc = kIOReturnBadArgument;
    if (a->scalarInputCount && !a->scalarInput) return true;
    if (sel == 6) {
        if (!a->structureInputDescriptor && a->structureInputSize == unixnu::aks_keybag::kSlotSize)
            return false;
    } else if (sel != 2 && sel != 31) {
        if (!a->scalarInputCount)
            return sel != 14 && sel != 17 && sel != 35 && sel != 160 && sel != 23;
        if (!handle(a->scalarInput[0], h)) return true;
        if (h == 0 || h == -6 || (h == -3 && sel != 14)) return false;
    }
    if (!store) { rc = kIOReturnNotReady; return true; }
    const Caller c = currentCaller();
    if (sel == 14 && h == -3 && (c.manage || c.keys) && !c.uid) return false;
    if (sel == 2 || sel == 3 || sel == 4 || sel == 5 || sel == 6 || sel == 12 || sel == 13)
        rc = manage(*store, stage, c, sel, h, a);
    else if (sel == 10 || sel == 11)
        rc = keys(*store, c, sel == 10, h, a);
    else if (sel == 31)
        rc = configuration(*store, c, 0u - static_cast<uint32_t>(h), a);
    else rc = query(*store, stage, c, sel, h, a);
    return true;
}
} // namespace tb710fu_aks_user
