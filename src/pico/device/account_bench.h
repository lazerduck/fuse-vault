#ifndef FV_ACCOUNT_BENCH_H
#define FV_ACCOUNT_BENCH_H
#if !FV_ACCOUNT_BENCH || !FV_LOCAL_ACCOUNTS || !FV_USB_DEBUG_CDC || !FV_DEBUG_SCREEN
#error "RAM-only test build required"
#endif
#include "fuse_vault/enrollment.h"
#include "fuse_vault/rp2354_sd.h"
#include "fuse_vault/rp2354_entropy.h"

void fv_bench_attach(fv_enrollment_device *, fv_rp2354_sd_t *);
bool fv_bench_take_entropy_fault(fv_rp2354_sd_t *);
void fv_bench_command(const char *, fv_enrollment_device *, fv_rp2354_sd_t *,
                      fv_vault_platform *, bool locked, const fv_rp2354_entropy *);
#endif
