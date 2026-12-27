// SPDX-License-Identifier: BSD-2-Clause-Patent
// TB710FU board hooks for UniXNU/AppleKeyStoreState (NativeKeyStoreEvents.cpp).
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IORegistryEntry.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include <string.h>

#if defined(KERNEL) && TB710FU_AKS_KEYBAG && !defined(TB710FU_AKS_GRACE_HOST_TEST) && !defined(NATIVE_AKS_HOST_TEST)
#include "Tb710fuAksCapture.h"
#endif

extern "C" {
volatile uint32_t tb710fu_aks_opens = 0;
volatile uint32_t tb710fu_aks_refused = 0;
volatile uint32_t tb710fu_aks_calls = 0;
volatile uint32_t tb710fu_aks_last_sel = 0;
volatile int32_t tb710fu_aks_last_rc = 0;

void native_keyevents_open_refused(void)
{
    __atomic_fetch_add(&tb710fu_aks_refused, 1u, __ATOMIC_RELAXED);
}

static bool aksRequested(const char *name)
{
    unsigned v = 0;
    return PE_parse_boot_argn(name, &v, sizeof(v)) && v == 1;
}

#if TB710FU_AKS_KEYBAG
int native_aks_keybag_enabled(void);

bool tb710fu_aks_keybag_requested(void)
{
    return aksRequested("aks") && aksRequested("aks-keybag");
}
#endif

bool native_aks_state_enabled(void)
{
#if TB710FU_AKS_KEYBAG
    // No passwordless client while a requested keybag is loading or failed.
    if (tb710fu_aks_keybag_requested()) {
        return native_aks_keybag_enabled() == 1;
    }
#endif
    return aksRequested("aks");
}

uint32_t native_aks_lock_state(void)
{
    uint32_t v = 3; /* 3 = no passcode (default for macOS bring-up) */
    (void)PE_parse_boot_argn("aks-sls", &v, sizeof(v));
    return v;
}

#if TB710FU_AKS_KEYBAG
// Per-boot selector diagnostics. Each calls word is a coherent (call count,
// last IOReturn) snapshot. Never retain arguments, identities or key material.
static uint64_t lockCalls[4];

static uint64_t *lockCallSlot(uint32_t selector)
{
    switch (selector) {
    case 30: return &lockCalls[0];
    case 31: return &lockCalls[1];
    case 8:  return &lockCalls[2];
    case 32: return &lockCalls[3];
    default: return nullptr;
    }
}

struct AuthCounters {
    uint64_t calls;
    uint32_t failures;
};
static AuthCounters authCounters[3];

static AuthCounters *authSlot(uint32_t operation)
{
    switch (operation) {
    case 9:  return &authCounters[0];
    case 42: return &authCounters[1];
    case 15: return &authCounters[2];
    default: return nullptr;
    }
}

static uint64_t loadCalls(const uint64_t *slot)
{
    return slot ? __atomic_load_n(slot, __ATOMIC_RELAXED) : 0;
}

uint64_t tb710fu_aks_lock_calls(uint32_t selector)
{
    return loadCalls(lockCallSlot(selector));
}

uint64_t tb710fu_aks_auth_calls(uint32_t selector)
{
    const AuthCounters *auth = authSlot(selector);
    return loadCalls(auth ? &auth->calls : nullptr);
}

// These count actual keybag failure increments, including kernel operations.
// A selector can return an error during backoff without adding a failure.
void tb710fu_aks_record_failure(uint32_t operation)
{
    if (AuthCounters *auth = authSlot(operation))
        __atomic_fetch_add(&auth->failures, 1u, __ATOMIC_RELAXED);
}

uint32_t tb710fu_aks_failures(uint32_t operation)
{
    const AuthCounters *auth = authSlot(operation);
    return auth ? __atomic_load_n(&auth->failures, __ATOMIC_RELAXED) : 0;
}
#endif

void native_aks_call(uint32_t selector, int32_t result)
{
    __atomic_fetch_add(&tb710fu_aks_calls, 1u, __ATOMIC_RELAXED);
    tb710fu_aks_last_sel = selector;
    tb710fu_aks_last_rc = result;
#if TB710FU_AKS_KEYBAG
    uint64_t *slot = lockCallSlot(selector);
    if (!slot) {
        AuthCounters *auth = authSlot(selector);
        if (auth) slot = &auth->calls;
    }
    if (slot) {
        uint64_t before = __atomic_load_n(slot, __ATOMIC_RELAXED);
        uint64_t after;
        do {
            after = (((before >> 32) + 1u) << 32) | (uint32_t)result;
        } while (!__atomic_compare_exchange_n(slot, &before, after, true,
                                              __ATOMIC_RELAXED, __ATOMIC_RELAXED));
    }
#endif
}

void native_aks_opened(void)
{
    __atomic_fetch_add(&tb710fu_aks_opens, 1u, __ATOMIC_RELAXED);
}

size_t native_aks_device_id(uint8_t *out, size_t capacity)
{
    if (!out || !capacity) {
        return 0;
    }
    uint64_t chip = 0;
    if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {
        OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));
        if (id && id->getLength() >= sizeof(chip)) {
            memcpy(&chip, id->getBytesNoCopy(), sizeof(chip));
        }
        chosen->release();
    }
    if (!chip) {
        return 0;
    }
    size_t n = capacity < sizeof(chip) ? capacity : sizeof(chip);
    memcpy(out, &chip, n);
    return n;
}
}
