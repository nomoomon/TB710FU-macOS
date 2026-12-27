// Synthetic caller metadata only. No host account, credentials or policy files.
#pragma once
#ifndef TB710FU_AKS_GRACE_HOST_TEST
#error "Only the offline grace dispatch tests may supply caller metadata"
#endif
#include <stdint.h>

namespace fixture {
struct GraceIdentity {
    uint32_t uid = 0, asid = 0, auditUid = 0, auditAsid = 0;
    bool validSignature = false, platform = false, loginwindow = false;
    bool config = false, device = false;
    uint32_t pid = 123, version = 1;
    // Independent of console and audit identity. No user-bag role by default.
    uint32_t effectiveUid = UINT32_MAX;
    bool administrator = false, domainSelect = false, configSetUserUuid = false;
    bool accessKeychainKeys = false;
    bool sikAccess = false;
};
inline GraceIdentity graceIdentity{};
} // namespace fixture
