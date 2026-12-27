// Host-only EC provider for the board selector and envelope integration test.
// Uses fresh OpenSSL keys. The native build links only Tb710fuAksEC.c.
#if !defined(TB710FU_AKS_GRACE_HOST_TEST) || !defined(TB710FU_AKS_EC)
#error "Only the offline board dispatcher can use the host EC provider"
#endif
#include <openssl/ec.h>
#include <openssl/obj_mac.h>
#include <openssl/bn.h>

static EC_KEY *new_key(size_t width) {
    return EC_KEY_new_by_curve_name(width == 32 ? NID_X9_62_prime256v1 : NID_secp384r1);
}

extern "C" int tb710fu_aks_ec(unsigned op, size_t width, uint8_t *full,
                              const uint8_t *input, size_t len, uint8_t *result, size_t *n) {
    assert(width == 32 || width == 48);
    auto *key = new_key(width);
    assert(key);
    const size_t plen = 1 + 2 * width;
    int rc = -1;
    if (op == 0) {
        unsigned char *p = full;
        assert(EC_KEY_generate_key(key) == 1);
        assert(i2o_ECPublicKey(key, &p) == int(plen));
        assert(BN_bn2binpad(EC_KEY_get0_private_key(key), full + plen, int(width)) == int(width));
        rc = 0;
    } else {
        const unsigned char *p = full;
        auto *scalar = BN_bin2bn(full + plen, int(width), nullptr);
        assert(scalar && o2i_ECPublicKey(&key, &p, long(plen)));
        assert(EC_KEY_set_private_key(key, scalar) && EC_KEY_check_key(key));
        BN_clear_free(scalar);
        if (op == 1) {
            unsigned int size = 0;
            assert(*n >= size_t(ECDSA_size(key)));
            if (ECDSA_sign(0, input, int(len), result, &size, key)) {
                *n = size;
                rc = 0;
            }
        } else if (op == 2 && len == plen && input[0] == 4) {
            auto *peer = new_key(width);
            if (o2i_ECPublicKey(&peer, &input, long(len)) && EC_KEY_check_key(peer) &&
                ECDH_compute_key(result, *n, EC_KEY_get0_public_key(peer), key, nullptr) == int(width)) {
                *n = width;
                rc = 0;
            }
            EC_KEY_free(peer);
        }
    }
    EC_KEY_free(key);
    return rc;
}

extern "C" void verify_ec_result(size_t width, const uint8_t *pub, const uint8_t *data,
                                  const uint8_t *signature, size_t length) {
    auto *key = new_key(width);
    assert(key && o2i_ECPublicKey(&key, &pub, long(1 + 2 * width)));
    assert(ECDSA_verify(0, data, int(width), signature, int(length), key) == 1);
    EC_KEY_free(key);
}
