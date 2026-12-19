#ifndef FV_ACCOUNT_H
#define FV_ACCOUNT_H
#include <stdint.h>
#include <stdbool.h>

/* Local UI/worker messages only. No command of this shape exists over USB. */
#define FV_ACCOUNT_COUNT 32u
#define FV_LABEL_MAX 24u
#define FV_LOGIN_MAX 48u
#define FV_VALUE_MAX 64u
#define FV_BASE32 "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

typedef enum {
    FV_ACCOUNT_BROWSE, FV_ACCOUNT_ADD_PASSWORD, FV_ACCOUNT_GENERATE,
    FV_ACCOUNT_ADD_HOTP, FV_ACCOUNT_REVEAL, FV_ACCOUNT_DELETE
} fv_account_action;

typedef struct {
    fv_account_action action;
    uint8_t index, revision[32], digits;
    char label[FV_LABEL_MAX+1], login[FV_LOGIN_MAX+1], value[FV_VALUE_MAX+1];
} fv_account_request;

typedef enum {
    FV_ACCOUNT_OK, FV_ACCOUNT_INVALID, FV_ACCOUNT_DUPLICATE, FV_ACCOUNT_FULL,
    FV_ACCOUNT_DENIED, FV_ACCOUNT_FAILED
} fv_account_status;

typedef struct {
    fv_account_status status;
    uint8_t index, count, revision[32], digits;
    char label[FV_LABEL_MAX+1], login[FV_LOGIN_MAX+1];
    /* Populated only on explicit reveal. HOTP seeds never enter replies. */
    char value[FV_VALUE_MAX+1];
} fv_account_reply;
#endif
