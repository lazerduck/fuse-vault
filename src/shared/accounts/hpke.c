#include "hpke.h"
#include <mbedtls/chachapoly.h>
#include <mbedtls/ecdh.h>
#include <mbedtls/platform_util.h>
#include <string.h>

/* This implementation supports exactly one message (sequence zero), one
 * suite and no optional PSK or auth mode. All primitives are library calls. */
static const uint8_t kem[] = "HPKE-v1KEM\x00\x20";
static const uint8_t suite[] = "HPKE-v1HPKE\x00\x20\x00\x01\x00\x03";

static bool labeled(bool use_kem, const char *label, const uint8_t *data, size_t n,
                    const uint8_t *salt, uint8_t *out, size_t expand) {
    uint8_t buf[128];
    size_t len = use_kem ? sizeof(kem)-1 : sizeof(suite)-1;
    size_t name = strlen(label), pos = expand ? 2 : 0;
    if (n > sizeof(buf) - pos - len - name) return false;
    if (expand) { buf[0] = 0; buf[1] = (uint8_t)expand; }
    memcpy(buf+pos, use_kem ? kem : suite, len);
    pos += len;
    memcpy(buf+pos, label, name);
    pos += name;
    if (n) memcpy(buf+pos, data, n);
    bool ok = expand ? !fv_hkdf_expand(salt, buf, pos+n, out, expand)
                     : !fv_hkdf_extract(salt, salt ? 32 : 0, buf, pos+n, out);
    mbedtls_platform_zeroize(buf, sizeof(buf));
    return ok;
}

static bool schedule(const uint8_t dh[32], const uint8_t enc[32], const uint8_t pk[32],
                     const char *info, uint8_t key[32], uint8_t nonce[12]) {
    uint8_t context[64], base[65] = {0}, eae[32], shared[32], secret[32];
    memcpy(context, enc, 32);
    memcpy(context+32, pk, 32);
    bool ok = labeled(true, "eae_prk", dh, 32, NULL, eae, 0) &&
              labeled(true, "shared_secret", context, sizeof(context), eae, shared, 32) &&
              labeled(false, "psk_id_hash", NULL, 0, NULL, base+1, 0) &&
              labeled(false, "info_hash", (const uint8_t *)info, strlen(info), NULL, base+33, 0) &&
              labeled(false, "secret", NULL, 0, shared, secret, 0) &&
              labeled(false, "key", base, sizeof(base), secret, key, 32) &&
              labeled(false, "base_nonce", base, sizeof(base), secret, nonce, 12);
    mbedtls_platform_zeroize(eae, sizeof(eae));
    mbedtls_platform_zeroize(shared, sizeof(shared));
    mbedtls_platform_zeroize(secret, sizeof(secret));
    return ok;
}

static bool exchange(const uint8_t sk[32], uint8_t pk[32], const uint8_t *peer,
                     uint8_t *dh, fv_random_bytes rng, void *ctx) {
    mbedtls_ecp_keypair local;
    mbedtls_ecp_group group;
    mbedtls_mpi scalar, z;
    mbedtls_ecp_point point;
    mbedtls_ecp_keypair_init(&local);
    mbedtls_ecp_group_init(&group);
    mbedtls_mpi_init(&scalar);
    mbedtls_mpi_init(&z);
    mbedtls_ecp_point_init(&point);
    size_t n = 0;
    bool ok = rng && !mbedtls_ecp_read_key(MBEDTLS_ECP_DP_CURVE25519, &local, sk, 32) &&
              !mbedtls_ecp_keypair_calc_public(&local, rng, ctx) &&
              !mbedtls_ecp_write_public_key(&local, MBEDTLS_ECP_PF_UNCOMPRESSED, &n, pk, 32) && n == 32;
    if (ok && peer) {
        ok = !mbedtls_ecp_export(&local, &group, &scalar, NULL) &&
             !mbedtls_ecp_point_read_binary(&group, &point, peer, 32) &&
             !mbedtls_ecp_check_pubkey(&group, &point) &&
             !mbedtls_ecdh_compute_shared(&group, &z, &point, &scalar, rng, ctx) &&
             mbedtls_mpi_cmp_int(&z, 0) != 0 && !mbedtls_mpi_write_binary_le(&z, dh, 32);
    }
    mbedtls_ecp_point_free(&point);
    mbedtls_mpi_free(&scalar);
    mbedtls_mpi_free(&z);
    mbedtls_ecp_group_free(&group);
    mbedtls_ecp_keypair_free(&local);
    return ok;
}

bool fv_hpke_public(const uint8_t sk[32], uint8_t pk[32], fv_random_bytes rng, void *ctx) {
    return exchange(sk, pk, NULL, NULL, rng, ctx);
}

bool fv_hpke_seal(const uint8_t pk[32], uint8_t enc[32], fv_random_bytes rng, void *ctx,
                  const char *info, const uint8_t *aad, size_t aad_len,
                  const uint8_t *plain, size_t n, uint8_t *cipher, uint8_t tag[16]) {
    uint8_t ephemeral[32], dh[32], key[32], nonce[12];
    mbedtls_chachapoly_context aead;
    mbedtls_chachapoly_init(&aead);
    bool ok = rng && !rng(ctx, ephemeral, 32) && exchange(ephemeral, enc, pk, dh, rng, ctx) &&
              schedule(dh, enc, pk, info, key, nonce) && !mbedtls_chachapoly_setkey(&aead, key) &&
              !mbedtls_chachapoly_encrypt_and_tag(&aead, n, nonce, aad, aad_len, plain, cipher, tag);
    mbedtls_chachapoly_free(&aead);
    mbedtls_platform_zeroize(ephemeral, sizeof(ephemeral));
    mbedtls_platform_zeroize(dh, sizeof(dh));
    mbedtls_platform_zeroize(key, sizeof(key));
    mbedtls_platform_zeroize(nonce, sizeof(nonce));
    if (!ok) {
        mbedtls_platform_zeroize(cipher, n);
        mbedtls_platform_zeroize(tag, 16);
    }
    return ok;
}

bool fv_hpke_open(const uint8_t sk[32], const uint8_t enc[32], fv_random_bytes rng, void *ctx,
                  const char *info, const uint8_t *aad, size_t aad_len,
                  const uint8_t *cipher, size_t n, const uint8_t tag[16], uint8_t *plain) {
    uint8_t pk[32], dh[32], key[32], nonce[12];
    mbedtls_chachapoly_context aead;
    mbedtls_chachapoly_init(&aead);
    bool ok = exchange(sk, pk, enc, dh, rng, ctx) && schedule(dh, enc, pk, info, key, nonce) &&
              !mbedtls_chachapoly_setkey(&aead, key) &&
              !mbedtls_chachapoly_auth_decrypt(&aead, n, nonce, aad, aad_len, tag, cipher, plain);
    mbedtls_chachapoly_free(&aead);
    mbedtls_platform_zeroize(dh, sizeof(dh));
    mbedtls_platform_zeroize(key, sizeof(key));
    mbedtls_platform_zeroize(nonce, sizeof(nonce));
    if (!ok) mbedtls_platform_zeroize(plain, n);
    return ok;
}
