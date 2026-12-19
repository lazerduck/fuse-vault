#include "backup_internal.h"
#include "hpke.h"
#include <mbedtls/platform_util.h>
#include <string.h>

static const char info[] = "Fuse Vault/password backup/v1";
_Static_assert(sizeof(fv_passwords) == 5121 && sizeof(fv_backup_file) == 5209, "v1 wire sizes");

/* Independent of the unlock credential but bound to this enrollment. Neither
 * the volume key nor the derived private key is part of the pairing file. */
static bool recipient(const fv_vault *v, uint8_t sk[32], uint8_t pair[40]) {
    static const uint8_t purpose[] = "Fuse Vault/backup recipient/v1";
    const fv_vault_platform *p = v->platform;
    uint8_t prk[32];
    memcpy(pair, "FVPAIR01", 8);
    bool ok = !fv_hkdf_extract(v->config.volume.volume_id, 16, v->vmk, 32, prk) &&
              !fv_hkdf_expand(prk, purpose, sizeof(purpose)-1, sk, 32) &&
              fv_hpke_public(sk, pair+8, p->random, p->random_context);
    mbedtls_platform_zeroize(prk, sizeof(prk));
    return ok;
}

static bool publish(fv_backup *b, const fv_vault_platform *p, fv_backup_phase phase) {
    uint32_t serial;
    if (p->random(p->random_context, (uint8_t *)&serial, sizeof(serial)) || !serial ||
        serial == b->serial) return false;
    b->serial = serial;
    b->phase = phase;
    fv_backup_format(b);
    return true;
}

static bool hash(const fv_backup *b, bool pair, uint8_t digest[32]) {
    return !mbedtls_sha256((const uint8_t *)&b->frozen,
                           pair ? sizeof(b->frozen.header) : sizeof(b->frozen), digest, 0);
}

static bool approved(const fv_backup *b, const fv_account_request *q, bool pair) {
    uint8_t digest[32];
    return hash(b, pair, digest) && fv_tag_equal(digest, q->revision);
}

static fv_account_status seal(fv_backup *b, const fv_vault_platform *p,
                              const fv_account_catalog *catalog, fv_account_reply *out) {
    fv_passwords plain = {0};
    for (unsigned i = 0; i < catalog->count; ++i)
        if (!catalog->records[i].digits) plain.records[plain.count++] = catalog->records[i];
    fv_backup_file *f = &b->frozen;
    memcpy(f->header, "FVBACK01", 8);
    bool ok = plain.count && fv_hpke_seal(f->header+8, f->encapsulation, p->random, p->random_context,
                        info, f->header, sizeof(f->header), (const uint8_t *)&plain, sizeof(plain),
                        f->ciphertext, f->tag);
    mbedtls_platform_zeroize(&plain, sizeof(plain));
    if (!ok || !hash(b, false, out->revision) || !publish(b, p, FV_BACKUP_READY))
        return FV_ACCOUNT_FAILED;
    out->phase = b->phase;
    return FV_ACCOUNT_OK;
}

static fv_account_status restore(fv_backup *b, const fv_vault_platform *p, const uint8_t sk[32],
                                 fv_account_catalog *catalog, fv_account_reply *out) {
    fv_passwords plain;
    fv_backup_file *f = &b->frozen;
    uint8_t before = catalog->count;
    fv_account_status result = FV_ACCOUNT_BAD_BACKUP;
    if (fv_hpke_open(sk, f->encapsulation, p->random, p->random_context, info,
                     f->header, sizeof(f->header), f->ciphertext, sizeof(f->ciphertext),
                     f->tag, (uint8_t *)&plain))
        result = fv_accounts_merge(catalog, &plain);
    mbedtls_platform_zeroize(&plain, sizeof(plain));
    fv_backup_close(b);
    out->phase = FV_BACKUP_IMPORTED;
    out->count = catalog->count - before;
    return result;
}

static fv_account_status step(const fv_vault *v, const fv_account_request *q, fv_account_reply *out,
                              fv_account_catalog *catalog, fv_backup *b, const uint8_t sk[32],
                              const uint8_t pair[40]) {
    const fv_vault_platform *p = v->platform;
    fv_backup_file *f = &b->frozen;
    switch (b->phase) {
    case FV_BACKUP_CLOSED:
        if (q->action == FV_BACKUP_SEND) {
            bool any = false;
            for (unsigned i = 0; i < catalog->count; ++i) any |= !catalog->records[i].digits;
            if (!any) return FV_ACCOUNT_NO_PASSWORDS;
            if (!publish(b, p, FV_BACKUP_WAIT_PAIR)) return FV_ACCOUNT_FAILED;
        } else if (q->action == FV_BACKUP_RECEIVE) {
            memcpy(f->header, pair, 40);
            if (!hash(b, true, out->revision) || !publish(b, p, FV_BACKUP_WAIT_FILE))
                return FV_ACCOUNT_FAILED;
        } else return FV_ACCOUNT_DENIED;
        break;
    case FV_BACKUP_WAIT_PAIR:
    case FV_BACKUP_WAIT_FILE: {
        if (q->action != FV_BACKUP_CHECK) return FV_ACCOUNT_DENIED;
        bool sender = b->phase == FV_BACKUP_WAIT_PAIR;
        if (!fv_backup_read(b, sender)) {
            /* A host may still be flushing the directory or either FAT.
             * Never display a pairing code computed from host-written data
             * as the receiving device's own fingerprint. */
            mbedtls_platform_zeroize(f, sizeof(*f));
            if (!sender && mbedtls_sha256(pair, 40, out->revision, 0)) return FV_ACCOUNT_FAILED;
            out->phase = b->phase;
            return FV_ACCOUNT_WAITING;
        }
        bool addressed_to_self = fv_tag_equal(f->header+8, pair+8);
        if (memcmp(f->header, sender ? "FVPAIR01" : "FVBACK01", 8) ||
            (sender ? addressed_to_self : !addressed_to_self)) return FV_ACCOUNT_BAD_BACKUP;
        /* Withdraw all media before showing the immutable file's digest.
         * No subsequent host write can change what an approval authorizes. */
        b->phase = sender ? FV_BACKUP_VERIFY_PAIR : FV_BACKUP_VERIFY_FILE;
        mbedtls_platform_zeroize(b->disk, sizeof(b->disk));
        if (!hash(b, sender, out->revision)) return FV_ACCOUNT_FAILED;
        break;
    }
    case FV_BACKUP_VERIFY_PAIR:
        if (q->action != FV_BACKUP_SEAL || !approved(b, q, true)) return FV_ACCOUNT_DENIED;
        return seal(b, p, catalog, out);
    case FV_BACKUP_VERIFY_FILE:
        if (q->action != FV_BACKUP_IMPORT || !approved(b, q, false) ||
            !fv_tag_equal(f->header+8, pair+8)) return FV_ACCOUNT_DENIED;
        return restore(b, p, sk, catalog, out);
    default:
        return FV_ACCOUNT_DENIED;
    }
    out->phase = b->phase;
    return FV_ACCOUNT_OK;
}

fv_account_status fv_backup_step(const fv_vault *v, uint32_t generation, const uint8_t revision[32],
                                 const fv_account_request *q, fv_account_reply *out,
                                 fv_account_catalog *catalog, fv_backup *b) {
    if (b->phase == FV_BACKUP_CLOSED) {
        fv_backup_close(b);
        b->generation = generation;
        memcpy(b->catalog_revision, revision, 32);
    } else if (b->generation != generation || !fv_tag_equal(revision, b->catalog_revision))
        return FV_ACCOUNT_DENIED;
    if (q->action == FV_BACKUP_CANCEL) {
        fv_backup_close(b);
        out->phase = FV_BACKUP_CANCELLED;
        return FV_ACCOUNT_OK;
    }
    uint8_t sk[32], pair[40];
    fv_account_status status = FV_ACCOUNT_FAILED;
    if (recipient(v, sk, pair))
        status = step(v, q, out, catalog, b, sk, pair);
    mbedtls_platform_zeroize(sk, sizeof(sk));
    return status;
}
