// SPDX-License-Identifier: BSD-2-Clause-Patent
// Reference: yzddmr6/onepluspad-2pro-macos@c5dee36fa8637bc6b558168fc0609f5ae8750547
// drivers/common/platform/KeyStoreStandIn.cpp:164-175,2557-2563,2821-2849
// and drivers/common/platform/tests/keystore.cpp:292-295. See LICENSE.OnePlusKeyStore.
// As on OnePlus, macOS platform code is trusted to request this preference
// through MKBDeviceSetGracePeriodWithACM. The kernel cannot validate an ACM
// context or independently query MDM. It relies on the OS to authorize the
// choice and enforce management policy before submission. A faulty platform
// caller could supply a stale context or the wrong setting. No ACM data is
// persisted, used to unlock, or accepted as proof of successful authentication.
// TB710FU additionally binds the actual calling task to the active audit
// session. Only a verified per-UID Data record restores the preference.
#pragma once
#include "Tb710fuAksGraceConfig.h"

#ifdef TB710FU_AKS_GRACE_HOST_TEST
#include "grace_identity_fixture.h"
#else
#ifndef KERNEL_PRIVATE
#error "AKS grace requires XNU private process and VFS audit APIs"
#endif
#include <IOKit/IOKitKeysPrivate.h>
#include <IOKit/IORegistryEntry.h>
#include <IOKit/IOUserClient.h>
#include <kern/locks.h>
#include <kern/task.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <sys/codesign.h>
#include <sys/proc.h>
#include <sys/proc_private.h>
#include <sys/vnode.h>
#endif

extern "C" int32_t tb710fu_aks_grace_read(uint32_t, uint32_t *);
extern "C" int32_t tb710fu_aks_grace_peek(uint32_t, uint32_t *);
extern "C" int32_t tb710fu_aks_grace_write(uint32_t, uint32_t, bool (*)(void *), void *);

namespace tb710fu_aks_grace {

constexpr int32_t kDenied = static_cast<int32_t>(0xe00002e2u);
struct Session { uint32_t uid = 0, asid = 0; };
inline void policyChanged(Session session, uint32_t seconds);
inline bool eligibleDeviceBag();

inline bool sameSession(const Session &a, const Session &b) {
    return a.uid && a.uid != UINT32_MAX && a.asid && a.asid != UINT32_MAX &&
           a.uid == b.uid && a.asid == b.asid;
}

// Match the active record used by XNU IOUserClient::clientHasPrivilege,
// including both the UID and audit session. Do not select a background user.
inline bool consoleSession(Session &out) {
    out = {};
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    out = {fixture::graceIdentity.uid, fixture::graceIdentity.asid};
#else
    IORegistryEntry *root = IORegistryEntry::getRegistryRoot();
    OSObject *object = root ? root->copyProperty(kIOConsoleUsersKey) : nullptr;
    OSArray *users = OSDynamicCast(OSArray, object);
    for (unsigned i = 0; users && i < users->getCount(); ++i) {
        OSDictionary *row = OSDynamicCast(OSDictionary, users->getObject(i));
        if (!row || row->getObject(kIOConsoleSessionOnConsoleKey) != kOSBooleanTrue) continue;
        OSNumber *uid = OSDynamicCast(OSNumber, row->getObject(kIOConsoleSessionUIDKey));
        OSNumber *asid = OSDynamicCast(OSNumber, row->getObject(kIOConsoleSessionAuditIDKey));
        if (out.uid || row->getObject(kIOConsoleSessionLoginDoneKey) != kOSBooleanTrue ||
            !uid || !asid || !uid->unsigned64BitValue() || uid->unsigned64BitValue() >= UINT32_MAX ||
            !asid->unsigned64BitValue() || asid->unsigned64BitValue() >= UINT32_MAX) {
            out = {};
            break;
        }
        out = {uid->unsigned32BitValue(), asid->unsigned32BitValue()};
    }
    if (object) object->release();
#endif
    return sameSession(out, out);
}

namespace authority {
enum class Role { DirectConfig, AcmConfig, Device, UserConfigRead };
struct Caller {
    Session session;
    uint32_t pid = 0, version = 0;
    Role role = Role::Device;
};

#ifndef TB710FU_AKS_GRACE_HOST_TEST
inline bool signedCaller(proc_t process, Role role) {
    if (!process || !cs_valid(process) || !csproc_get_platform_binary(process)) return false;
    task_t task = proc_task(process);
    if (!task || task != current_task() ||
        IOUserClient::clientHasPrivilege(task, kIOClientPrivilegeConsoleSession) != kIOReturnSuccess)
        return false;
    const char *identity = csproc_get_identity(process);
    if (!identity || !*identity) return false;
    // Selector 30 checks its ACM request separately. Selector 31 additionally
    // requires the user-bag lookup rights before and after reading Data.
    if (role == Role::AcmConfig || role == Role::UserConfigRead) return true;
    // As in the reference capability table, the dedicated entitlement
    // identifies the system role independently of the executable name.
    const char *right = role == Role::Device ? "com.apple.keystore.device" :
                                               "com.apple.keystore.config.set";
    OSObject *value = IOUserClient::copyClientEntitlement(task, right);
    const bool granted = value == kOSBooleanTrue;
    if (value) value->release();
    return granted;
}
#endif

// Recheck the actual caller even for a transferred IOKit connection.
// loginwindow's effective UID can be root. Use the audit UID and ASID.
inline bool caller(Role role, Caller &out) {
    Session audit;
    out.role = role;
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    const auto &id = fixture::graceIdentity;
    if (!id.validSignature || !id.platform) return false;
    if (role != Role::AcmConfig && role != Role::UserConfigRead &&
        !(role == Role::Device ? id.device : id.config))
        return false;
    audit = {id.auditUid, id.auditAsid};
    out.pid = id.pid;
    out.version = id.version;
#else
    proc_t process = current_proc();
    if (!signedCaller(process, role)) return false;
    audit_token_t token{};
    vfs_context_t ctx = vfs_context_create(nullptr);
    if (!ctx) return false;
    const int err = vfs_context_copy_audit_token(ctx, &token);
    vfs_context_rele(ctx);
    if (err || token.val[5] != static_cast<uint32_t>(proc_pid(process)) ||
        token.val[7] != static_cast<uint32_t>(proc_pidversion(process))) return false;
    audit = {token.val[0], token.val[6]};
    out.pid = token.val[5];
    out.version = token.val[7];
#endif
    return out.pid && out.version && consoleSession(out.session) && sameSession(audit, out.session);
}

// Serialize Data reads and writes through publication. The timer and keybag
// guard only consult the atomic snapshot. They never acquire this mutex or
// perform file I/O. The snapshot carries no permission to wake or unlock.
static LCK_GRP_DECLARE(configGroup, "tb710fu.aks.config");
static LCK_MTX_DECLARE(configMutex, &configGroup);
struct ConfigGuard {
    ConfigGuard() { lck_mtx_lock(&configMutex); }
    ~ConfigGuard() { lck_mtx_unlock(&configMutex); }
    ConfigGuard(const ConfigGuard &) = delete;
    ConfigGuard &operator=(const ConfigGuard &) = delete;
};

static uint64_t serial;
static Session cached;
static uint32_t period;

inline void publish(Session session, uint32_t seconds) {
    if (__atomic_load_n(&cached.uid, __ATOMIC_SEQ_CST) == session.uid &&
        __atomic_load_n(&cached.asid, __ATOMIC_SEQ_CST) == session.asid &&
        __atomic_load_n(&period, __ATOMIC_SEQ_CST) == seconds) return;
    __atomic_add_fetch(&serial, 1ULL, __ATOMIC_SEQ_CST);
    __atomic_store_n(&cached.uid, session.uid, __ATOMIC_SEQ_CST);
    __atomic_store_n(&cached.asid, session.asid, __ATOMIC_SEQ_CST);
    __atomic_store_n(&period, seconds, __ATOMIC_SEQ_CST);
    __atomic_add_fetch(&serial, 1ULL, __ATOMIC_SEQ_CST);
}
} // namespace authority

inline uint32_t activeLimit(const Session &session) {
    using namespace authority;
    const uint64_t stamp = __atomic_load_n(&serial, __ATOMIC_SEQ_CST);
    if (stamp & 1) return 0;
    const Session bound{__atomic_load_n(&cached.uid, __ATOMIC_SEQ_CST),
                        __atomic_load_n(&cached.asid, __ATOMIC_SEQ_CST)};
    const uint32_t seconds = __atomic_load_n(&period, __ATOMIC_SEQ_CST);
    return sameSession(bound, session) && stamp == __atomic_load_n(&serial, __ATOMIC_SEQ_CST)
               ? seconds : 0;
}

inline bool authorizedDeviceCaller(Session &out) {
    authority::Caller device;
    if (!authority::caller(authority::Role::Device, device)) return false;
    out = device.session;
    return true;
}

class Backend {
public:
    int32_t copyIn(uint64_t address, uint8_t *dst, size_t n) const {
        return native_aks_keybag_copyin(address, dst, n) ? unixnu::aks_refkey::kReturnBadArgument : 0;
    }

    // A user view must match the requesting console session. It observes
    // the policy without publishing, clearing or extending a device limit.
    int32_t readCurrent(uint32_t &seconds, const Session *user = nullptr) const {
        seconds = 0;
        authority::ConfigGuard guard;
        Session before, after;
        if (native_aks_keybag_enabled() <= 0 || !consoleSession(before) || !eligibleDeviceBag()) {
            if (user) return kDenied;
            authority::publish({}, 0);
            return 0;
        }
        if (user && !sameSession(*user, before)) return kDenied;
        // The protected record is a preference, not a reusable session grant.
        // A new login must be independently active and own the same UID.
        uint32_t saved = 0;
        const int32_t rc = user ? tb710fu_aks_grace_peek(before.uid, &saved)
                                : tb710fu_aks_grace_read(before.uid, &saved);
        if (rc || saved > kNever || !consoleSession(after) || !sameSession(before, after)) {
            if (!user) authority::publish({}, 0);
            return rc ? rc : kDenied;
        }
        if (!eligibleDeviceBag()) {
            if (user) return kDenied;
            authority::publish({}, 0);
            return 0;
        }
        seconds = saved;
        if (!user) authority::publish(after, seconds);
        return 0;
    }

    static bool stillCurrent(void *context) {
        const auto &expected = *static_cast<const authority::Caller *>(context);
        authority::Caller now;
        return native_aks_keybag_enabled() > 0 && authority::caller(expected.role, now) &&
               sameSession(now.session, expected.session) && now.pid == expected.pid &&
               now.version == expected.version;
    }

    int32_t commitCommand(uint64_t, const ConfigRequest &request) const {
        authority::Role role;
        if (request.kind == CredentialKind::AcmContext && request.credential.data && request.credential.len)
            role = authority::Role::AcmConfig;
        else if (request.kind == CredentialKind::None && !request.credential.len && !request.credential.data)
            role = authority::Role::DirectConfig;
        else return kDenied;

        authority::Caller issued;
        if (native_aks_keybag_enabled() <= 0 || !authority::caller(role, issued)) return kDenied;
        int32_t rc;
        {
            authority::ConfigGuard guard;
            if (!stillCurrent(&issued) || (request.seconds && !eligibleDeviceBag())) return kDenied;
            // The store rechecks this task and session before commit and after
            // durable readback. Never take a keybag lock in its callback.
            rc = tb710fu_aks_grace_write(issued.session.uid, request.seconds, stillCurrent, &issued);
            authority::publish(issued.session, rc ? 0 : request.seconds);
        }
        policyChanged(issued.session, rc ? 0 : request.seconds);
        return rc;
    }
};

} // namespace tb710fu_aks_grace
