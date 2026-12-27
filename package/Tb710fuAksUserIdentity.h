// SPDX-License-Identifier: BSD-2-Clause-Patent
// Role reference: onepluspad-2pro-macos v0.8.0, KeyStoreStandIn.cpp:32-62.
// Resolve the invoking task on each user-bag request, including transferred
// connections. Neither role is evidence that a bag has been unlocked.
#pragma once
#include <stdint.h>
#ifdef TB710FU_AKS_GRACE_HOST_TEST
#include "grace_identity_fixture.h"
#else
#include <IOKit/IOUserClient.h>
#include <kern/task.h>
#include <libkern/c++/OSBoolean.h>
#include <sys/codesign.h>
#include <sys/kauth.h>
#include <sys/proc.h>
#include <sys/proc_private.h>
#include <sys/vnode.h>
#endif

namespace tb710fu_aks_user {
struct Caller {
    uint32_t uid;
    bool manage;
    bool keys;
    bool reference = false;
};

#ifndef TB710FU_AKS_GRACE_HOST_TEST
static bool entitled(task_t task, const char *name) {
    OSObject *value = IOUserClient::copyClientEntitlement(task, name);
    const bool granted = value == kOSBooleanTrue;
    if (value) value->release();
    return granted;
}
#endif

static Caller currentCaller(bool forReference = false) {
#ifdef TB710FU_AKS_GRACE_HOST_TEST
    const auto &id = fixture::graceIdentity;
    if (!id.validSignature || !id.platform || !id.pid || !id.version) return {};
    const uint32_t uid = id.effectiveUid;
    const bool manage = id.administrator && id.domainSelect && id.configSetUserUuid;
    const bool keys = id.accessKeychainKeys;
    const bool reference = forReference && (keys || id.sikAccess);
#else
    proc_t process = current_proc();
    if (!process || !cs_valid(process) || !csproc_get_platform_binary(process)) return {};
    task_t task = proc_task(process);
    if (!task || task != current_task()) return {};

    audit_token_t token{};
    vfs_context_t context = vfs_context_create(nullptr);
    if (!context) return {};
    const int error = vfs_context_copy_audit_token(context, &token);
    vfs_context_rele(context);
    if (error || !token.val[5] || !token.val[7] ||
        token.val[5] != static_cast<uint32_t>(proc_pid(process)) ||
        token.val[7] != static_cast<uint32_t>(proc_pidversion(process))) return {};

    // A service may run as root in another user's audit session.
    const uint32_t uid = static_cast<uint32_t>(kauth_getuid());
    const bool manage =
        IOUserClient::clientHasPrivilege(task, kIOClientPrivilegeAdministrator) == kIOReturnSuccess &&
        entitled(task, "com.apple.keystore.domain.select") &&
        entitled(task, "com.apple.keystore.config.set.user_uuid");
    const bool keys = entitled(task, "com.apple.keystore.access-keychain-keys");
    const bool reference = forReference && (keys || entitled(task, "com.apple.keystore.sik.access"));
#endif
    if (uid == UINT32_MAX || (!manage && !keys && !reference)) return {};
    return {uid, manage, keys, reference};
}
} // namespace tb710fu_aks_user
