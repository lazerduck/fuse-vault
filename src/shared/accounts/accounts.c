#include "fuse_vault/accounts.h"
#include "backup_internal.h"
#include <mbedtls/chachapoly.h>
#include <mbedtls/md.h>
#include <mbedtls/platform_util.h>
#include <string.h>

_Static_assert(sizeof(fv_account_record) == 160, "account record encoding");
_Static_assert(sizeof(fv_account_catalog) + 80 == 512 * FV_ACCOUNTS_BANK_SECTORS, "catalog size");

static bool zero(const void *data, size_t n) {
    const uint8_t *p = data;
    for (size_t i = 0; i < n; ++i) if (p[i]) return false;
    return true;
}

static bool text(const char *s, size_t capacity, bool optional) {
    for (size_t i = 0; i < capacity; ++i) {
        if (!s[i]) return (i || optional) && zero(s + i, capacity - i);
        if (s[i] < 32 || s[i] > 126) return false;
    }
    return false;
}

static bool valid_record(const fv_account_record *r) {
    if (!text(r->label, sizeof(r->label), false) || r->label[0] == ' ' ||
        !text(r->login, sizeof(r->login), true) || !zero(r->reserved, sizeof(r->reserved)) ||
        !r->length || r->length > sizeof(r->secret) ||
        !zero(r->secret + r->length, sizeof(r->secret) - r->length)) return false;
    if (r->digits) return (r->digits == 6 || r->digits == 8) && r->length >= 16 && r->length <= 40;
    for (unsigned i = 0; i < r->length; ++i)
        if (r->secret[i] < 32 || r->secret[i] > 126) return false;
    return zero(r->counter, sizeof(r->counter));
}

static bool duplicate(const fv_account_catalog *c, const fv_account_record *r, unsigned before) {
    for (unsigned i = 0; i < before; ++i) {
        const fv_account_record *other = &c->records[i];
        if (((r->digits == 0) == (other->digits == 0) && !strcmp(r->label, other->label) &&
             !strcmp(r->login, other->login)) ||
            (r->digits && other->digits && r->length == other->length &&
             !memcmp(r->secret, other->secret, r->length))) return true;
    }
    return false;
}

static bool valid_catalog(const fv_account_catalog *c) {
    if (c->count > FV_ACCOUNT_COUNT || !zero(c->reserved, sizeof(c->reserved))) return false;
    for (unsigned i = 0; i < c->count; ++i) {
        if (!valid_record(&c->records[i]) || duplicate(c, &c->records[i], i)) return false;
    }
    return zero(c->records + c->count, (FV_ACCOUNT_COUNT - c->count) * sizeof(fv_account_record));
}

/* Merge into scratch only. The caller drops the whole result on any error.
 * Import never replaces a password or creates a second HOTP counter. */
fv_account_status fv_accounts_merge(fv_account_catalog *c, const fv_passwords *p) {
    if (!p->count || p->count > FV_ACCOUNT_COUNT ||
        !zero(p->records + p->count, (FV_ACCOUNT_COUNT - p->count) * sizeof(fv_account_record)))
        return FV_ACCOUNT_BAD_BACKUP;
    for (unsigned i = 0; i < p->count; ++i) {
        const fv_account_record *r = &p->records[i];
        if (r->digits || !valid_record(r)) return FV_ACCOUNT_BAD_BACKUP;
        if (duplicate(c, r, c->count)) {
            unsigned j = 0;
            while (j < c->count && memcmp(&c->records[j], r, sizeof(*r))) ++j;
            if (j == c->count) return FV_ACCOUNT_CONFLICT;
            continue;
        }
        if (c->count == FV_ACCOUNT_COUNT) return FV_ACCOUNT_FULL;
        c->records[c->count++] = *r;
    }
    return FV_ACCOUNT_OK;
}

static bool authorized(const fv_vault *v, const fv_session_access *access, uint32_t generation,
                       fv_device_state *s) {
    if (!v || !access || access->generation != generation ||
        fv_session_mode(access, v) != FV_ACCESS_ACCOUNTS || !v->platform) return false;
    const fv_vault_platform *p = v->platform;
    const fv_block_device_t *sd = p->sd;
    if (!sd || !sd->ops || !sd->ops->read || !sd->ops->write || !sd->ops->sync ||
        !sd->ops->is_present || !sd->ops->is_present(sd) || !sd->ops->block_count ||
        sd->ops->block_count(sd) < FV_VOLUME_METADATA_BASE ||
        !p->authority.load || !p->authority.commit || !p->random) return false;
    return !p->authority.load(p->authority.context, s) && s->status == FV_ENROLLMENT_ACTIVE &&
           !s->attempt_pending && s->accounts_bank <= 2 &&
           ((s->accounts_bank == 0) == zero(s->accounts_hash, 32)) &&
           s->credential_generation == v->config.credential_generation && s->token_slot == v->config.token_slot &&
           !memcmp(s->volume_id, v->config.volume.volume_id, 16) && !memcmp(s->device_id, v->config.device_id, 16);
}

/* Header (authenticated) = version, volume ID, random 32-byte salt and
 * big-endian journal sequence. Each revision uses its own HKDF key. */
static bool crypt_catalog(const fv_vault *v, fv_account_workspace *w, bool write) {
    static const uint8_t purpose[] = "Fuse Vault/local accounts/v1";
    uint8_t prk[32], key[32], info[sizeof(purpose) + 24], nonce[12] = {0};
    uint8_t *header = w->image, *tag = header + 64, *cipher = tag + 16;
    uint8_t *plain = (uint8_t *)&w->catalog;
    mbedtls_chachapoly_context ctx;
    mbedtls_chachapoly_init(&ctx);
    bool ok = false;
    memcpy(info, purpose, sizeof(purpose));
    memcpy(info + sizeof(purpose), v->config.volume.volume_id, 16);
    memcpy(info + sizeof(purpose) + 16, header + 56, 8);
    if (fv_hkdf_extract(header + 24, 32, v->vmk, 32, prk) ||
        fv_hkdf_expand(prk, info, sizeof(info), key, sizeof(key)) ||
        mbedtls_chachapoly_setkey(&ctx, key)) goto done;
    if (write)
        ok = !mbedtls_chachapoly_encrypt_and_tag(&ctx, sizeof(w->catalog), nonce,
                                                header, 64, plain, cipher, tag);
    else
        ok = !mbedtls_chachapoly_auth_decrypt(&ctx, sizeof(w->catalog), nonce,
                                              header, 64, tag, cipher, plain);
done:
    mbedtls_chachapoly_free(&ctx);
    mbedtls_platform_zeroize(prk, sizeof(prk));
    mbedtls_platform_zeroize(key, sizeof(key));
    return ok;
}

static unsigned bank_lba(unsigned bank) {
    return FV_ACCOUNTS_BASE + (bank - 1) * FV_ACCOUNTS_BANK_SECTORS;
}

static bool load(const fv_vault *v, const fv_device_state *s, fv_account_workspace *w) {
    if (!s->accounts_bank) return true; /* Original journals use zero reserved bytes. */
    fv_block_device_t *sd = v->platform->sd;
    uint8_t digest[32];
    return sd->ops->read(sd, bank_lba(s->accounts_bank), FV_ACCOUNTS_BANK_SECTORS, w->image) == FV_BLOCK_OK &&
           !mbedtls_sha256(w->image, sizeof(w->image), digest, 0) && fv_tag_equal(digest, s->accounts_hash) &&
           !memcmp(w->image, "FVACCT01", 8) && !memcmp(w->image + 8, s->volume_id, 16) &&
           crypt_catalog(v, w, false) && valid_catalog(&w->catalog);
}

static bool save(const fv_vault *v, fv_device_state *s, fv_account_workspace *w) {
    const fv_vault_platform *p = v->platform;
    fv_block_device_t *sd = p->sd;
    uint64_t previous = s->sequence;
    if (previous == UINT64_MAX || !valid_catalog(&w->catalog)) return false;
    s->sequence++;
    s->accounts_bank = s->accounts_bank == 1 ? 2 : 1;
    unsigned lba = bank_lba(s->accounts_bank);
    memcpy(w->image, "FVACCT01", 8);
    memcpy(w->image + 8, s->volume_id, 16);
    for (unsigned i = 0; i < 8; ++i) w->image[63-i] = (uint8_t)(s->sequence >> (8*i));
    uint8_t check[32];
    /* Publish only after the alternate SD bank is durable and read back.
     * On uncertain flash commit, deny output. Never guess the latest bank. */
    return !p->random(p->random_context, w->image + 24, 32) &&
           crypt_catalog(v, w, true) &&
           !mbedtls_sha256(w->image, sizeof(w->image), s->accounts_hash, 0) &&
           sd->ops->write(sd, lba, FV_ACCOUNTS_BANK_SECTORS, w->image) == FV_BLOCK_OK &&
           sd->ops->sync(sd) == FV_BLOCK_OK &&
           sd->ops->read(sd, lba, FV_ACCOUNTS_BANK_SECTORS, w->image) == FV_BLOCK_OK &&
           !mbedtls_sha256(w->image, sizeof(w->image), check, 0) && fv_tag_equal(s->accounts_hash, check) &&
           !p->authority.commit(p->authority.context, previous, s);
}

/* RFC 4648 uppercase, unpadded. Reject incomplete bytes and nonzero pad bits. */
static bool decode_seed(const char *in, fv_account_record *r) {
    unsigned bits = 0;
    uint16_t acc = 0;
    for (; *in; ++in) {
        const char *alphabet = FV_BASE32;
        const char *pos = strchr(alphabet, *in);
        if (!pos) { mbedtls_platform_zeroize(&acc, sizeof(acc)); return false; }
        acc = (uint16_t)((acc << 5) | (unsigned)(pos - alphabet));
        bits += 5;
        if (bits >= 8) {
            bits -= 8;
            r->secret[r->length++] = (uint8_t)(acc >> bits);
        }
    }
    bool valid = bits < 5 && r->length >= 16 && !(acc & ((1u << bits) - 1));
    mbedtls_platform_zeroize(&acc, sizeof(acc));
    return valid;
}

/* RFC 4226, SHA-1 only for interoperability with HOTP. */
static bool hotp(fv_account_record *r, char out[FV_VALUE_MAX+1]) {
    uint8_t digest[20];
    bool ok = false;
    if (mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA1), r->secret,
                        r->length, r->counter, sizeof(r->counter), digest)) goto done;
    for (unsigned i = 8; i; --i) {
        if (++r->counter[i-1]) break;
        if (i == 1) goto done;
    }
    unsigned offset = digest[19] & 15;
    uint32_t code = digest[offset] & 127;
    for (unsigned i = 1; i < 4; ++i) code = (code << 8) | digest[offset+i];
    for (unsigned i = r->digits; i; --i) {
        out[i-1] = (char)('0' + code % 10);
        code /= 10;
    }
    mbedtls_platform_zeroize(&code, sizeof(code));
    ok = true;
done:
    mbedtls_platform_zeroize(digest, sizeof(digest));
    return ok;
}

static fv_account_status add(const fv_vault_platform *p, const fv_account_request *q, fv_account_catalog *c) {
    if (c->count == FV_ACCOUNT_COUNT) return FV_ACCOUNT_FULL;
    fv_account_record *r = &c->records[c->count];
    memcpy(r->label, q->label, sizeof(r->label));
    memcpy(r->login, q->login, sizeof(r->login));
    if (!text(q->value, sizeof(q->value), q->action == FV_ACCOUNT_GENERATE)) return FV_ACCOUNT_INVALID;
    if (q->action == FV_ACCOUNT_ADD_HOTP) {
        r->digits = q->digits;
        if (!r->digits || !decode_seed(q->value, r)) return FV_ACCOUNT_INVALID;
    } else if (q->action == FV_ACCOUNT_GENERATE) {
        static const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        _Static_assert(sizeof(alphabet) == 65, "unbiased six-bit choices");
        r->length = 24;
        if (p->random(p->random_context, r->secret, r->length)) return FV_ACCOUNT_FAILED;
        for (unsigned i = 0; i < r->length; ++i) r->secret[i] = alphabet[r->secret[i] & 63];
    } else {
        r->length = (uint8_t)strlen(q->value);
        memcpy(r->secret, q->value, r->length);
    }
    if (!valid_record(r)) return FV_ACCOUNT_INVALID;
    if (duplicate(c, r, c->count)) return FV_ACCOUNT_DUPLICATE;
    c->count++;
    return FV_ACCOUNT_OK;
}

void fv_accounts_execute(const fv_vault *v, const fv_session_access *access, uint32_t generation,
                         const fv_account_request *q, fv_account_reply *out, fv_account_workspace *w,
                         fv_backup *backup) {
    fv_device_state state;
    fv_account_status status = FV_ACCOUNT_DENIED;
    if (!out || !w) return;
    memset(out, 0, sizeof(*out));
    memset(w, 0, sizeof(*w));
    fv_account_catalog *c = &w->catalog;
    if (!q || !authorized(v, access, generation, &state)) goto done;
    bool transfer = q->action >= FV_BACKUP_SEND;
    if ((transfer && !backup) || (!transfer && backup && backup->phase != FV_BACKUP_CLOSED))
        goto done;
    status = FV_ACCOUNT_FAILED;
    if (!load(v, &state, w)) goto done;
    if (transfer) {
        uint8_t before = c->count;
        status = fv_backup_step(v, generation, state.accounts_hash, q, out, c, backup);
        if (status == FV_ACCOUNT_OK && c->count != before && !save(v, &state, w))
            status = FV_ACCOUNT_FAILED;
        goto done;
    }
    unsigned index = q->index;
    bool change = false;
    if (q->action == FV_ACCOUNT_BROWSE) {
        if (index >= c->count) index = 0;
    } else if (q->action == FV_ACCOUNT_ADD_PASSWORD || q->action == FV_ACCOUNT_GENERATE ||
               q->action == FV_ACCOUNT_ADD_HOTP) {
        status = add(v->platform, q, c);
        if (status != FV_ACCOUNT_OK) goto done;
        index = c->count - 1;
        change = true;
    } else {
        status = FV_ACCOUNT_DENIED;
        if (index >= c->count || !fv_tag_equal(q->revision, state.accounts_hash)) goto done;
        fv_account_record *r = &c->records[index];
        if (q->action == FV_ACCOUNT_DELETE) {
            memmove(r, r + 1, (c->count - index - 1) * sizeof(*r));
            memset(&c->records[--c->count], 0, sizeof(*r));
            if (index && index == c->count) index--;
            change = true;
        } else if (q->action == FV_ACCOUNT_REVEAL) {
            if (r->digits) {
                status = FV_ACCOUNT_FAILED;
                if (!hotp(r, out->value)) goto done;
                change = true;
            } else memcpy(out->value, r->secret, r->length);
        } else goto done;
    }
    status = FV_ACCOUNT_FAILED;
    if (change && !save(v, &state, w)) goto done;
    status = FV_ACCOUNT_OK;
    out->index = (uint8_t)index;
    out->count = c->count;
    memcpy(out->revision, state.accounts_hash, 32);
    if (c->count) {
        const fv_account_record *r = &c->records[index];
        memcpy(out->label, r->label, sizeof(r->label));
        memcpy(out->login, r->login, sizeof(r->login));
        out->digits = r->digits;
    }
done:
    if (status != FV_ACCOUNT_OK && status != FV_ACCOUNT_WAITING) {
        if (backup) fv_backup_close(backup);
        mbedtls_platform_zeroize(out, sizeof(*out));
    }
    out->status = status;
    mbedtls_platform_zeroize(w, sizeof(*w));
}
