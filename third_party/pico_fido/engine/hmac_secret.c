/* Adapted from Pico FIDO cbor_get_assertion.c and cbor_make_credential.c.
 * Copyright (c) 2022 Pol Henarejos. SPDX-License-Identifier: AGPL-3.0-only */
#include "picokeys.h"
#include "ctap.h"
#include "credential.h"
#include "hmac_secret.h"
#include "mbedtls/platform_util.h"

static bool bytes(CborValue *it, uint8_t *out, size_t capacity, size_t *size) {
    *size = capacity;
    return cbor_value_is_byte_string(it) && cbor_value_is_length_known(it) &&
           !cbor_value_copy_byte_string(it, out, size, it);
}

static bool agreement(CborValue *value, fv_ctap_prf *r) {
    CborValue it;
    unsigned seen = 0;
    if (!cbor_value_is_map(value) || cbor_value_enter_container(value, &it)) return false;
    while (!cbor_value_at_end(&it)) {
        int k, v;
        size_t n;
        if (!cbor_value_is_integer(&it) || cbor_value_get_int_checked(&it, &k) ||
            cbor_value_advance_fixed(&it)) return false;
        unsigned bit;
        switch (k) {
        case 1: case 3: case -1:
            bit = k == 1 ? 1 : k == 3 ? 2 : 4;
            if (!cbor_value_is_integer(&it) || cbor_value_get_int_checked(&it, &v) ||
                v != (k == 1 ? 2 : k == 3 ? -25 : 1) || cbor_value_advance_fixed(&it)) return false;
            break;
        case -2: case -3:
            bit = k == -2 ? 8 : 16;
            if (!bytes(&it, k == -2 ? r->x : r->y, 32, &n) || n != 32) return false;
            break;
        default:
            if (cbor_value_advance(&it)) return false;
            continue;
        }
        if (seen & bit) return false;
        seen |= bit;
    }
    return seen == 31 && !cbor_value_leave_container(value, &it);
}

/* Bound the lengths before allocation or crypto. The protocol is independent
 * of the one used for the request's pinUvAuthParam. */
int fv_ctap_prf_parse(CborValue *value, fv_ctap_prf *r) {
    CborValue it;
    unsigned seen = 0;
    if (r->protocol || !cbor_value_is_map(value) || cbor_value_enter_container(value, &it))
        return CTAP2_ERR_INVALID_CBOR;
    r->protocol = 1;
    while (!cbor_value_at_end(&it)) {
        uint64_t id, version;
        if (!cbor_value_is_unsigned_integer(&it) || cbor_value_get_uint64(&it, &id) ||
            cbor_value_advance_fixed(&it)) return CTAP2_ERR_INVALID_CBOR;
        if (id >= 1 && id <= 4) {
            unsigned bit = 1u << (id - 1);
            if (seen & bit) return CTAP2_ERR_INVALID_CBOR;
            seen |= bit;
        }
        switch (id) {
        case 1:
            if (!agreement(&it, r)) return CTAP1_ERR_INVALID_PARAMETER;
            break;
        case 2:
            if (!bytes(&it, r->salts, sizeof(r->salts), &r->salts_len)) return CTAP1_ERR_INVALID_LEN;
            break;
        case 3:
            if (!bytes(&it, r->tag, sizeof(r->tag), &r->tag_len)) return CTAP1_ERR_INVALID_LEN;
            break;
        case 4:
            if (!cbor_value_is_unsigned_integer(&it) || cbor_value_get_uint64(&it, &version) ||
                (version != 1 && version != 2) || cbor_value_advance_fixed(&it))
                return CTAP1_ERR_INVALID_PARAMETER;
            r->protocol = (uint8_t)version;
            break;
        default:
            if (cbor_value_advance(&it)) return CTAP2_ERR_INVALID_CBOR;
        }
    }
    if (cbor_value_leave_container(value, &it)) return CTAP2_ERR_INVALID_CBOR;
    if ((seen & 7) != 7) return CTAP2_ERR_MISSING_PARAMETER;
    size_t iv = r->protocol == 2 ? 16 : 0;
    if (r->salts_len != 32 + iv && r->salts_len != 64 + iv) return CTAP1_ERR_INVALID_PARAMETER;
    if (r->tag_len != 16 + iv) return CTAP2_ERR_PIN_AUTH_INVALID;
    fv_pico_mark_prf();
    return 0;
}

int fv_ctap_prf_encode(CborEncoder *map, const fv_ctap_prf *r,
                       const uint8_t *seed, size_t seed_len, uint8_t flags) {
    if (!(flags & FIDO2_AUT_FLAG_UV) || !(flags & FIDO2_AUT_FLAG_UP))
        return CTAP2_ERR_OPERATION_DENIED;
    uint8_t shared[64] = {0}, salts[64] = {0}, random[64] = {0}, out[64] = {0}, enc[80] = {0};
    const size_t n = r->salts_len - (r->protocol == 2 ? 16 : 0);
    int error = CTAP1_ERR_INVALID_PARAMETER;
    mbedtls_ecp_point peer;
    mbedtls_ecp_point_init(&peer);
    if (mbedtls_mpi_lset(&peer.Z, 1) || mbedtls_mpi_read_binary(&peer.X, r->x, 32) ||
        mbedtls_mpi_read_binary(&peer.Y, r->y, 32) || ecdh(r->protocol, &peer, shared)) goto done;
    error = CTAP2_ERR_PIN_AUTH_INVALID;
    if (verify_hmac_secret(r->protocol, shared, r->salts, r->salts_len, r->tag, r->tag_len)) goto done;
    error = CTAP2_ERR_PROCESSING;
    if (decrypt(r->protocol, shared, r->salts, r->salts_len, salts) ||
        credential_derive_hmac_key(seed, seed_len, random)) goto done;
    /* The second half is CredRandomWithUV in the pinned implementation. */
    for (size_t i = 0; i < n; i += 32) {
        if (mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256),
                            random + 32, 32, salts + i, 32, out + i)) goto done;
    }
    if (encrypt(r->protocol, shared, out, n, enc) || cbor_encode_byte_string(map, enc, r->salts_len))
        goto done;
    error = 0;
done:
    mbedtls_ecp_point_free(&peer);
    mbedtls_platform_zeroize(shared, sizeof(shared));
    mbedtls_platform_zeroize(salts, sizeof(salts));
    mbedtls_platform_zeroize(random, sizeof(random));
    mbedtls_platform_zeroize(out, sizeof(out));
    mbedtls_platform_zeroize(enc, sizeof(enc));
    return error;
}
