/* Shared Fuse Vault adaptation of Pico FIDO's hmac-secret handlers.
 * SPDX-License-Identifier: AGPL-3.0-only */
#ifndef FV_CTAP_HMAC_SECRET_H
#define FV_CTAP_HMAC_SECRET_H
#include "ctap2_cbor.h"

typedef struct {
    uint8_t x[32], y[32], salts[80], tag[32];
    size_t salts_len, tag_len;
    uint8_t protocol;
} fv_ctap_prf;

int fv_ctap_prf_parse(CborValue *value, fv_ctap_prf *request);
int fv_ctap_prf_encode(CborEncoder *map, const fv_ctap_prf *request,
                       const uint8_t *seed, size_t seed_len, uint8_t flags);
void fv_pico_mark_prf(void);
#endif
