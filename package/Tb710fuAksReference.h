// SPDX-License-Identifier: BSD-2-Clause-Patent
// Selector 43 wire format: onepluspad-2pro-macos 8ba1bacd, KeyStoreStandIn.cpp.
// Software EC only. No device attestation, biometric or presence operations.
// Use the existing AKS user-key envelope and the platform crypto provider.
#pragma once
#if defined(TB710FU_AKS_EC)
extern "C" int tb710fu_aks_ec(unsigned, size_t, uint8_t *, const uint8_t *, size_t, uint8_t *, size_t *);

namespace tb710fu_aks_reference {
namespace der = unixnu::aks_refkey;
namespace user = tb710fu_aks_user;
using der::DerView;
using der::DerBuf;

struct Workspace {
    uint8_t request[6144], response[5120], scratch[5120], inner[768];
    uint8_t clear[unixnu::aks_keybag::kWrapMaxPlainBytes];
    uint8_t sealed[unixnu::aks_keybag::kWrapMaxBlobBytes];
    uint8_t kid[16], result[128];
};
struct Scratch {
    Workspace *p = static_cast<Workspace *>(native_aks_keybag_alloc_scratch(sizeof(Workspace)));
    ~Scratch() {
        // The board's free hook wipes the entire allocation before IOFree.
        if (p) native_aks_keybag_free_scratch(p, sizeof(Workspace));
    }
};

// A user must have a bound, unlocked bag. Scope zero is the system bag.
// Recheck the binding and lock epoch after expensive operations outside the lock.
struct Scope {
    uint32_t uid = 0;
    uint64_t device = 0, binding = 0, revision = 0;

    bool resolve(const user::Caller &caller, int32_t h) {
        if (!caller.reference) return false;
        if (h == -6) return caller.keys;
        if (caller.uid < 500) return h == 0 || h == -3;
        if (!user::validUid(caller.uid) ||
            (h != 0 && h != -2 && h != -3 && h != -static_cast<int32_t>(caller.uid))) return false;
        uid = caller.uid;
        return true;
    }
    bool checkLocked(user::Store &store, bool first = false) {
        if (store.stopped || !user::openLocked()) return false;
        const auto *r = uid ? store.find(uid) : nullptr;
        if (uid && (!r || !r->registered || !r->unlocked)) return false;
        if (first) {
            device = tb710fu_aks_grace::deviceStateGeneration;
            if (r) { binding = r->binding; revision = r->revision; }
        }
        return device == tb710fu_aks_grace::deviceStateGeneration &&
               (!r || (binding == r->binding && revision == r->revision));
    }
    // Normal wrap/unwrap accepts UIDs through INT32_MAX only. A separate
    // derivation domain prevents a caller using those selectors on a private key.
    uint32_t wrapDomain() const { return 0x80000000u | uid; }
};

struct Field { const char *name; DerView *value; };
template<size_t N>
static bool fields(DerView dict, const Field (&entries)[N]) {
    return der::dictWalk(dict, [&](DerView k, DerView v) {
        for (const auto &e : entries) {
            if (der::strEq(k, e.name)) { *e.value = v; return true; }
        }
        return false;
    });
}

static bool permitted(DerView ed, const char *operation) {
    if (!ed.data) return true;
    DerView acl{};
    if (ed.len > 4096 || !fields(ed, {{"acl", &acl}})) return false;
    if (!acl.data) return true;
    bool any = false, allowed = false;
    const bool plain = der::dictWalk(acl, [&](DerView key, DerView value) {
        bool yes = false;
        if (!der::readBool(value, yes) || !yes) return false;
        if (!(der::strEq(key, "osgn") || der::strEq(key, "ock") || der::strEq(key, "odel") ||
              der::strEq(key, "oa") || der::strEq(key, "okd") || der::strEq(key, "dacl"))) return false;
        any = true;
        if (!operation || der::strEq(key, operation) || der::strEq(key, "dacl")) allowed = true;
        return true;
    });
    return plain && any && allowed;
}

struct Metadata {
    DerView bc{}, kt{}, rko{}, ed{}, kid{}, pub{}, pd{};
    size_t width = 0;
    uint32_t cls = 0;

    bool supported() {
        int64_t b = 0, k = 0, option = 0;
        if (!der::readInt(bc, b) || b <= 0 || (b & ~0x4000001fLL) || !der::readInt(kt, k)) return false;
        if (rko.data && (!der::readInt(rko, option) || (option != 0 && option != 0x10))) return false;
        width = k == 4 || k == 5 ? 32 : k == 7 || k == 8 ? 48 : 0;
        cls = static_cast<uint32_t>(b & 31);
        return width && cls >= 1 && cls <= 11;
    }
    size_t fullLength() const { return 1 + 3 * width; }
    bool parse(DerView outer) {
        DerView rk{}, kv{}, id{}, point{}, data{};
        int64_t version = 0;
        return fields(outer, {{"rk", &rk}, {"ed", &ed}}) &&
               fields(rk, {{"kt", &kt}, {"bc", &bc}, {"rko", &rko}, {"kv", &kv},
                           {"kid", &id}, {"pub", &point}, {"pd", &data}}) &&
               der::readInt(kv, version) && version == 1 && supported() &&
               der::readExactTlv(id, der::kTagOctet, kid) && kid.len == 16 &&
               der::readExactTlv(point, der::kTagOctet, pub) && pub.len == 1 + 2 * width && pub.data[0] == 4 &&
               der::readExactTlv(data, der::kTagOctet, pd) && pd.len <= unixnu::aks_keybag::kWrapMaxBlobBytes;
    }
    void digest(uint8_t out[32]) const {
        // Fixed tag, self-delimiting canonical integers, fixed ID and public
        // point, then the exact external policy. All are bound inside UXKW.
        static constexpr uint8_t domain[] = "TB710FU-EC-v1";
        Sha256 hash;
        hash.update(domain, sizeof(domain) - 1);
        hash.update(bc.data, bc.len);
        hash.update(kt.data, kt.len);
        const uint8_t hasOptions = rko.data ? 1 : 0;
        hash.update(&hasOptions, 1);
        if (rko.data) hash.update(rko.data, rko.len);
        hash.update(kid.data, kid.len);
        hash.update(pub.data, pub.len);
        if (ed.data) hash.update(ed.data, ed.len);
        hash.final(out);
    }
    bool encode(Workspace &w, DerBuf &output) const {
        const uint8_t one[] = {der::kTagInt, 1, 1};
        uint8_t id[18], point[100], data[unixnu::aks_keybag::kWrapMaxBlobBytes + 4];
        DerBuf i{id, sizeof(id)}, p{point, sizeof(point)}, d{data, sizeof(data)};
        der::writeOctet(i, kid.data, kid.len);
        der::writeOctet(p, pub.data, pub.len);
        der::writeOctet(d, pd.data, pd.len);
        der::DictEntrySpec inner[] = {{"bc", bc}, {"kt", kt}, {"kv", {one, sizeof(one)}},
            {"kid", i.view()}, {"pub", p.view()}, {"pd", d.view()}, {"rko", rko}};
        DerBuf blob{w.inner, sizeof(w.inner)};
        if (!i.ok || !p.ok || !d.ok ||
            !der::writeSortedDict(blob, inner, rko.data ? 7 : 6, w.scratch, sizeof(w.scratch))) return false;
        der::DictEntrySpec outer[] = {{"rk", blob.view()}, {"ed", ed}};
        return der::writeSortedDict(output, outer, ed.data ? 2 : 1, w.scratch, sizeof(w.scratch));
    }
};

static IOReturn create(user::Store &store, Scope &scope, DerView request, Workspace &w, DerBuf &out) {
    Metadata m{};
    DerView op{};
    if (!fields(request, {{"o", &op}, {"bc", &m.bc}, {"kt", &m.kt}, {"rko", &m.rko}, {"ed", &m.ed}}) ||
        !m.supported() || !permitted(m.ed, nullptr)) return kAksUnsupported;
    if (!refKeyRandomBytes(w.kid, sizeof(w.kid)) ||
        tb710fu_aks_ec(0, m.width, w.clear, nullptr, 0, nullptr, nullptr) || w.clear[0] != 4) return kAksError;
    m.kid = {w.kid, sizeof(w.kid)};
    m.pub = {w.clear, 1 + 2 * m.width};
    m.digest(w.clear + m.fullLength());
    size_t length = 0;
    {
        KeybagLockGuard guard;
        if (guard.error || !scope.checkLocked(store)) return kAksNotPermitted;
        IOReturn rc = user::initializeBlankLocked(m.cls);
        if (rc) return rc;
        rc = static_cast<IOReturn>(gKeybag.wrapUserKey(scope.wrapDomain(), m.cls, w.clear,
            m.fullLength() + 32, w.sealed, sizeof(w.sealed), length));
        if (rc) return rc;
    }
    m.pd = {w.sealed, length};
    return m.encode(w, out) ? kIOReturnSuccess : kIOReturnNoSpace;
}

static IOReturn use(user::Store &store, Scope &scope, DerView request, DerView op, Workspace &w, DerBuf &out) {
    const bool sign = der::strEq(op, "osgn"), agree = der::strEq(op, "ock");
    if (!sign && !agree && !der::strEq(op, "ovk")) return kAksUnsupported;
    DerView outer{}, name{}, payload{}, value{};
    if (!fields(request, {{"o", &name}, {"rk", &outer}, {sign ? "d" : "pub", &payload}}))
        return kIOReturnBadArgument;
    if (sign || agree) {
        if (!der::readExactTlv(payload, der::kTagOctet, value) || !value.len || value.len > 128)
            return kIOReturnBadArgument;
    } else if (payload.data) return kIOReturnBadArgument;
    Metadata m{};
    if (!m.parse(outer)) return kIOReturnBadArgument;
    if (!permitted(m.ed, sign ? "osgn" : agree ? "ock" : nullptr)) return kAksNotPermitted;
    size_t n = 0;
    {
        KeybagLockGuard guard;
        if (guard.error || !scope.checkLocked(store)) return kAksNotPermitted;
        if (gKeybag.unwrapUserKey(scope.wrapDomain(), m.cls, m.pd.data, m.pd.len,
                                   w.clear, sizeof(w.clear), n)) return kAksError;
    }
    uint8_t digest[32];
    m.digest(digest);
    if (n != m.fullLength() + 32 || !unixnu::aks_crypto::ctEqual(w.clear + m.fullLength(), digest, 32) ||
        !unixnu::aks_crypto::ctEqual(w.clear, m.pub.data, m.pub.len)) return kAksError;
    if (!sign && !agree) return kIOReturnSuccess;
    n = sizeof(w.result);
    if (tb710fu_aks_ec(sign ? 1 : 2, m.width, w.clear, value.data, value.len, w.result, &n) ||
        !n || n > sizeof(w.result) || (agree && n != m.width)) return kAksError;
    der::writeOctet(out, w.result, n);
    return out.ok ? kIOReturnSuccess : kIOReturnNoSpace;
}

static IOReturn call(user::Store *store, IOExternalMethodArguments *a) {
    uint32_t arg = 0;
    // Leave all explicit provider/boot policy decisions and the old non-keybag
    // path with the pinned implementation. Do not turn on its symmetric mode.
    if (!keybagModeEnabled() || native_aks_ref_key_enabled() >= 0 ||
        PE_parse_boot_argn("aks-refkey", &arg, sizeof(arg))) return refKeyCall(a);
    if (!store) return kIOReturnNotReady;
    int32_t h = 0;
    if (a->scalarInputCount != 1 || !a->scalarInput || a->scalarOutputCount ||
        !user::handle(a->scalarInput[0], h)) return kIOReturnBadArgument;
    Scope scope{};
    if (!scope.resolve(user::currentCaller(true), h)) return kAksNotPermitted;
    {
        KeybagLockGuard guard;
        if (guard.error || !scope.checkLocked(*store, true)) return kAksNotPermitted;
    }
    Scratch scratch{};
    if (!scratch.p) return kIOReturnNoMemory;
    Workspace &w = *scratch.p;
    size_t length = 0;
    IOReturn rc = user::input(a, w.request, sizeof(w.request), length);
    if (rc) return rc;
    DerView request{w.request, length}, name{}, op{};
    if (!der::dictFind(request, "o", name) || !der::readExactTlv(name, der::kTagUtf8, op))
        return kIOReturnBadArgument;
    DerBuf out{w.response, sizeof(w.response)};
    rc = der::strEq(op, "oc") ? create(*store, scope, request, w, out) : use(*store, scope, request, op, w, out);
    if (rc) return rc;
    {
        KeybagLockGuard guard;
        if (guard.error || !scope.checkLocked(*store)) return kAksNotPermitted;
    }
    return writeOutput(a, out.data, out.len);
}
} // namespace tb710fu_aks_reference
#endif
