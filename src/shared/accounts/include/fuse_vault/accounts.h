#ifndef FV_ACCOUNTS_H
#define FV_ACCOUNTS_H
#include "fuse_vault/account.h"
#include "fuse_vault/session_access.h"
#include "fuse_vault/fido_journal.h"

/* Byte-only wire records. A zero digits field denotes a password. */
typedef struct {
    uint8_t digits, length, counter[8];
    char label[FV_LABEL_MAX+1], login[FV_LOGIN_MAX+1];
    uint8_t secret[FV_VALUE_MAX], reserved[12];
} fv_account_record;
typedef struct {
    uint8_t count;
    fv_account_record records[FV_ACCOUNT_COUNT];
    uint8_t reserved[512 * FV_ACCOUNTS_BANK_SECTORS - 80 - 1 - 160 * FV_ACCOUNT_COUNT];
} fv_account_catalog;

typedef struct {
    alignas(4) uint8_t image[512 * FV_ACCOUNTS_BANK_SECTORS];
    fv_account_catalog catalog;
} fv_account_workspace;

/* Worker-only. Every operation checks the current local session and reloads
 * the authenticated snapshot. Callers must wipe their request and reply.
 * A FAILED result (I/O, RNG, integrity or uncertain commit) requires locking. */
void fv_accounts_execute(const fv_vault *, const fv_session_access *, uint32_t generation,
                         const fv_account_request *, fv_account_reply *, fv_account_workspace *);
#endif
