#ifndef FV_BACKUP_INTERNAL_H
#define FV_BACKUP_INTERNAL_H

#include "fuse_vault/accounts.h"

typedef struct {
    uint8_t count;
    fv_account_record records[FV_ACCOUNT_COUNT];
} fv_passwords;

/* Internal helpers. Only fv_accounts_execute authenticates the session, loads
 * the current catalog and commits a successful merge. */
fv_account_status fv_backup_step(const fv_vault *, uint32_t generation, const uint8_t revision[32],
                                 const fv_account_request *, fv_account_reply *, fv_account_catalog *, fv_backup *);
fv_account_status fv_accounts_merge(fv_account_catalog *, const fv_passwords *);
void fv_backup_format(fv_backup *);
bool fv_backup_read(fv_backup *, bool pair);

#endif
