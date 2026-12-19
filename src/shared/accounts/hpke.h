#ifndef FV_HPKE_H
#define FV_HPKE_H
#include "fuse_vault/vault.h"

/* One-shot RFC 9180 base mode, suite 0x0020 / 0x0001 / 0x0003. A public
 * recipient key does not authenticate a sender. Verify the file fingerprint
 * on both trusted displays BEFORE committing any imported record. */
bool fv_hpke_public(const uint8_t sk[32], uint8_t pk[32], fv_random_bytes, void *);
bool fv_hpke_seal(const uint8_t pk[32], uint8_t enc[32], fv_random_bytes, void *,
                  const char *info, const uint8_t *aad, size_t aad_len,
                  const uint8_t *plain, size_t n, uint8_t *cipher, uint8_t tag[16]);
bool fv_hpke_open(const uint8_t sk[32], const uint8_t enc[32], fv_random_bytes, void *,
                  const char *info, const uint8_t *aad, size_t aad_len,
                  const uint8_t *cipher, size_t n, const uint8_t tag[16], uint8_t *plain);
#endif
