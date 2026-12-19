/* This target has no hardware SD, flash journal or OTP programming adapter.
 * Two separate RAM-backed enrollments share one board, visited one at a time. */
#include "account_bench.h"
#include "bringup.h"
#include "boot_policy.h"
#include "fido_adapter.h"
#include "fuse_vault/development_policy.h"
#include "fuse_vault/entropy_check.h"
#include "fuse_vault/fido_journal.h"
#include "hardware/structs/otp.h"
#include "pico/bootrom.h"
#include "boot/picoboot_constants.h"
#include <stdio.h>
#include <string.h>

enum { MASK = FV_OTP_MASK_PAGE*64, TOKEN = FV_OTP_TOKEN_PAGE*64,
       DATA_BLOCKS = 4, FILE_SECTORS = DATA_BLOCKS+2, FIDO_SECTORS = 69+2*16 };
typedef struct {
    uint32_t rows[64+FV_OTP_SECRET_ROWS];
    uint8_t flash[FV_JOURNAL_BYTES];
    uint8_t header[2][512];
    uint8_t accounts[2*FV_ACCOUNTS_BANK_SECTORS][512];
    uint8_t files[FILE_SECTORS][512];
    unsigned writes;
    bool fail_sync, fail_entropy;
} ram_vault;
static ram_vault fixtures[2];
/* A is the FIDO test vault. B is a separate password transfer peer. */
static uint8_t fido[FIDO_SECTORS][512], control[2][512];
_Static_assert(FV_FIDO_DISK_BYTES == 32768, "RAM FIDO fixture");
static int raw_read(void *ctx, uint32_t row, uint32_t *v) {
    ram_vault *m = ctx;
    if (row < MASK || row >= 61*64) return -1;
    *v = row < TOKEN+FV_OTP_SECRET_ROWS ? m->rows[row-MASK] : 0;
    return 0;
}
static int raw_write(void *ctx, uint32_t row, uint32_t v) {
    ram_vault *m = ctx;
    if (row < MASK || row >= TOKEN+FV_OTP_SECRET_ROWS || v > 0xffffff ||
        (m->rows[row-MASK] & ~v)) return -1;
    m->rows[row-MASK] = v;
    return 0;
}
static int read_token(void *ctx, unsigned row, uint8_t out[32]) {
    ram_vault *m = ctx;
    if (row != TOKEN) return -1;
    for (unsigned i=0; i<16; ++i) {
        uint32_t v = m->rows[row-MASK+i];
        out[i*2] = v;
        out[i*2+1] = v>>8;
    }
    return 0;
}
static int write_token(void *ctx, unsigned row, const uint8_t in[32]) {
    if (row != TOKEN) return -1;
    for (unsigned i=0; i<16; ++i)
        if (raw_write(ctx,row+i,0x10000u | in[i*2] | ((uint32_t)in[i*2+1]<<8))) return -1;
    return 0;
}
static int can_write(void *ctx, unsigned page) {
    (void)ctx;
    return page == FV_OTP_MASK_PAGE || page == FV_OTP_TOKEN_PAGE ? 0 : -1;
}
static int flash_read(void *ctx, uint32_t off, uint8_t *out, size_t n) {
    ram_vault *m = ctx;
    if (off > sizeof(m->flash) || n > sizeof(m->flash)-off) return -1;
    memcpy(out,m->flash+off,n);
    return 0;
}
static int flash_program(void *ctx, uint32_t off, const uint8_t data[256]) {
    ram_vault *m = ctx;
    if (off%256 || off > sizeof(m->flash)-256) return -1;
    for (unsigned i=0; i<256; ++i) m->flash[off+i] &= data[i];
    return 0;
}
static int flash_erase(void *ctx, unsigned bank) {
    ram_vault *m = ctx;
    if (bank > 1) return -1;
    memset(m->flash+bank*FV_JOURNAL_BANK_BYTES,255,FV_JOURNAL_BANK_BYTES);
    return 0;
}
static uint8_t *sector(ram_vault *m, uint64_t lba) {
    if (!lba || lba==8) return m->header[lba/8];
    if (lba >= FV_ACCOUNTS_BASE && lba-FV_ACCOUNTS_BASE < 2*FV_ACCOUNTS_BANK_SECTORS)
        return m->accounts[lba-FV_ACCOUNTS_BASE];
    if (lba >= FV_VOLUME_METADATA_BASE && lba-FV_VOLUME_METADATA_BASE < FILE_SECTORS)
        return m->files[lba-FV_VOLUME_METADATA_BASE];
    if (m == fixtures && lba >= FV_FIDO_REGION_BASE && lba-FV_FIDO_REGION_BASE < FIDO_SECTORS)
        return fido[lba-FV_FIDO_REGION_BASE];
    if (m == fixtures && lba >= FV_VOLUME_METADATA_BASE-2 && lba < FV_VOLUME_METADATA_BASE)
        return control[lba-(FV_VOLUME_METADATA_BASE-2)];
    return NULL;
}
static fv_block_result_t read_blocks(fv_block_device_t *d, uint64_t lba, uint32_t n, uint8_t *p) {
    for (uint32_t i=0; i<n; ++i) {
        uint8_t *s = sector(d->context,lba+i);
        if (!s) return FV_BLOCK_ERROR_OUT_OF_RANGE;
        memcpy(p+i*512,s,512);
    }
    return FV_BLOCK_OK;
}
static fv_block_result_t write_blocks(fv_block_device_t *d, uint64_t lba, uint32_t n, const uint8_t *p) {
    ram_vault *m = d->context;
    for (uint32_t i=0; i<n; ++i) {
        uint8_t *s = sector(m,lba+i);
        if (!s) return FV_BLOCK_ERROR_OUT_OF_RANGE;
        memcpy(s,p+i*512,512);
        ++m->writes;
    }
    return FV_BLOCK_OK;
}
static fv_block_result_t sync_blocks(fv_block_device_t *d) {
    ram_vault *m = d->context;
    if (!m->fail_sync) return FV_BLOCK_OK;
    m->fail_sync = false;
    return FV_BLOCK_ERROR_IO;
}
static uint64_t capacity(const fv_block_device_t *d) { (void)d; return FV_VOLUME_METADATA_BASE+FILE_SECTORS; }
static bool present(const fv_block_device_t *d) { return d->context != NULL; }
static const fv_block_device_ops_t ops = {read_blocks,write_blocks,sync_blocks,capacity,present};

static void select_fixture(fv_enrollment_device *e, fv_rp2354_sd_t *sd, unsigned index) {
    ram_vault *m = &fixtures[index];
    const uint8_t id[16] = {'R','A','M',' ', 'T','E','S','T', (uint8_t)('A'+index)};
    fv_enrollment_init(e,(fv_otp_io){m,raw_read,raw_write,read_token,write_token,can_write},
                       (fv_journal_io){m,flash_read,flash_program,flash_erase},id);
    sd->interface = (fv_block_device_t){&ops,m};
}
void fv_bench_attach(fv_enrollment_device *e, fv_rp2354_sd_t *sd) {
    memset(fixtures,0,sizeof(fixtures));
    memset(fido,0,sizeof(fido));
    memset(control,0,sizeof(control));
    for (unsigned i=0; i<2; ++i) memset(fixtures[i].flash,255,FV_JOURNAL_BYTES);
    select_fixture(e,sd,0);
}

/* Link-time substitutes. Linking the physical SD adapter as well is an error. */
bool fv_rp2354_sd_init(fv_rp2354_sd_t *sd) { return sd->interface.ops == &ops; }
bool fv_rp2354_sd_reinitialize(fv_rp2354_sd_t *sd) { return fv_rp2354_sd_init(sd); }
static int init_fido(fv_vault *v, void *ctx) { (void)ctx; return fv_fido_prepare_new(v); }
bool fv_bench_take_entropy_fault(fv_rp2354_sd_t *sd) {
    ram_vault *m = sd->interface.context;
    bool fail = m->fail_entropy;
    m->fail_entropy = false;
    return fail;
}

static int create_fixtures(fv_enrollment_device *e, fv_rp2354_sd_t *sd, fv_vault_platform *p) {
    const uint8_t public_input[] = {1,2,3,4,1,2,3,4};
    const uint16_t layers[] = {1,0,0,0};
    fv_bench_attach(e,sd);
    for (unsigned i=0; i<2; ++i) {
        select_fixture(e,sd,i);
        if (fv_enrollment_provision(e,p->random,p->random_context)) return -10;
        p->initialize_contents = i ? NULL : init_fido;
        int r = fv_vault_create(p,DATA_BLOCKS,layers,1,2,FV_ENROLLMENT_ITERATIONS,
                                (fv_auth_policy){10,FV_LIMIT_LOCKOUT,300,UINT16_MAX},
                                public_input,sizeof(public_input));
        p->initialize_contents = NULL;
        if (r) return r;
    }
    select_fixture(e,sd,0);
    return fv_enrollment_open(e);
}

void fv_bench_command(const char *cmd, fv_enrollment_device *e, fv_rp2354_sd_t *sd,
                      fv_vault_platform *p, bool locked, const fv_rp2354_entropy *entropy) {
    int result = -1;
    if (locked && !strcmp(cmd,"FIXTURE HEALTH")) {
        fv_entropy_check s = fv_check_entropy_source();
        snprintf(reply,FV_REPLY_BYTES,"{\"command\":\"health\",\"ok\":true,\"rng_groups\":%u,"
                 "\"rng_blocks\":%u,\"rng_failures\":%u,\"rng_status_or\":%u,\"timeouts\":%u,"
                 "\"autocorrelation\":%u,\"continuous\":%u,\"von_neumann\":%u}\n",
                 s.groups,s.blocks,s.failures,s.status,s.timeouts,
                 s.autocorrelation,s.continuous,s.von_neumann);
        return;
    }
    if (!strcmp(cmd,"BENCH")) result = 0;
    else if (locked && !strcmp(cmd,"FIXTURE NEW")) result = create_fixtures(e,sd,p);
    else if (locked && (!strcmp(cmd,"FIXTURE A") || !strcmp(cmd,"FIXTURE B"))) {
        select_fixture(e,sd,cmd[8]=='B');
        result = fv_enrollment_open(e);
    } else if (!locked && !strcmp(cmd,"FAIL NEXT SYNC")) {
        ((ram_vault *)sd->interface.context)->fail_sync = true;
        result = 0;
    } else if (!locked && !strcmp(cmd,"FAIL NEXT ENTROPY")) {
        ((ram_vault *)sd->interface.context)->fail_entropy = true;
        result = 0;
    } else if (locked && !strcmp(cmd,"BENCH BOOTSEL")) {
        result = rom_reboot(REBOOT2_FLAG_REBOOT_TYPE_BOOTSEL,500,0,0);
    }
    ram_vault *m = sd->interface.context;
    snprintf(reply,FV_REPLY_BYTES,"{\"command\":\"ram_test\",\"ok\":%s,\"result\":%d,"
             "\"fixture\":\"%c\",\"locked\":%s,\"writes\":%u,\"boot_policy_met\":%s,"
             "\"rng_blocks\":%u,\"rng_failures\":%u,\"rng_status\":%u}\n",
             result ? "false" : "true",result,m == fixtures ? 'A':'B',locked?"true":"false",m->writes,
             fv_boot_policy_ok(otp_hw->critical,otp_hw->debugen)?"true":"false",
             (unsigned)entropy->blocks,(unsigned)entropy->failures,(unsigned)entropy->last_status);
}
