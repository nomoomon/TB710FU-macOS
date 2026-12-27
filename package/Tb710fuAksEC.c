// SPDX-License-Identifier: BSD-2-Clause-Patent
// Software EC operations for selector 43. Use the same headers, namespace and
// calling convention as the board's source corecrypto archive, never a kext ABI.
#include <corecrypto/ccec.h>
#include <corecrypto/ccrng.h>

extern void read_random(void *buffer, unsigned int count);

static int
kernel_bytes(struct ccrng_state *state, size_t n, void *out)
{
    (void)state;
    if (n > UINT32_MAX) return -1;
    read_random(out, (unsigned int)n);
    return 0;
}

// The caller owns and clears the X9.63 full key. It never leaves the provider
// in plaintext. For a compact key type the published point is still X9.63.
int
tb710fu_aks_ec(unsigned op, size_t width, uint8_t *full,
    const uint8_t *input, size_t length, uint8_t *result, size_t *result_len)
{
    if (width != 32 && width != 48) return -1;
    ccec_const_cp_t cp = width == 32 ? ccec_cp_256() : ccec_cp_384();
    struct ccrng_state rng = { .generate = kernel_bytes };
    ccec_full_ctx_decl(48, key);
    int status = -1;
    if (op == 0) {
        if (!ccec_compact_generate_key(cp, &rng, key))
            status = ccec_x963_export(1, full, key);
    } else if (!ccec_x963_import_priv(cp, 1 + 3 * width, full, key)) {
        if (op == 1 && length && length <= 128) {
            status = ccec_sign(key, length, input, result_len, result, &rng);
        } else if (op == 2 && (length == width ||
            (length == 1 + 2 * width && input[0] == 4))) {
            ccec_pub_ctx_decl(48, peer);
            int imported = length == width ? ccec_compact_import_pub(cp, length, input, peer) :
                ccec_x963_import_pub(cp, length, input, peer);
            if (!imported)
                status = ccecdh_compute_shared_secret(key, peer, result_len, result, &rng);
            ccec_pub_ctx_clear(48, peer);
        }
    }
    ccec_full_ctx_clear(48, key);
    return status;
}
