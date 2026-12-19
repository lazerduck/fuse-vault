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

/* Only this temporary RAM disk can be exposed in a local account session.
 * The frozen copy is independent of the disk while the user checks a hash. */
#define FV_BACKUP_SECTORS 128u
typedef struct {
    uint8_t header[40], encapsulation[32];
    uint8_t ciphertext[1 + FV_ACCOUNT_COUNT * sizeof(fv_account_record)], tag[16];
} fv_backup_file;
typedef struct {
    fv_backup_phase phase;
    uint32_t generation, serial;
    uint8_t catalog_revision[32];
    fv_backup_file frozen;
    alignas(4) uint8_t disk[FV_BACKUP_SECTORS * FV_BLOCK_SIZE];
} fv_backup;

void fv_backup_close(fv_backup *);
uint32_t fv_backup_medium(const fv_backup *, const fv_session_access *, bool *writable);
fv_block_result_t fv_backup_io(fv_backup *, const fv_session_access *, uint32_t generation,
                               uint32_t serial, bool write, uint32_t lba, uint32_t count, uint8_t *data);

/* Worker-only. Every operation checks the current local session and reloads
 * the authenticated snapshot. Callers must wipe their request and reply.
 * A FAILED result (I/O, RNG, integrity or uncertain commit) requires locking. */
void fv_accounts_execute(const fv_vault *, const fv_session_access *, uint32_t generation,
                         const fv_account_request *, fv_account_reply *, fv_account_workspace *, fv_backup *);
#endif
