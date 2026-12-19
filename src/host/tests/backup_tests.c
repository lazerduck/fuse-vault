#include "backup_internal.h"
#include "fido_test_platform.h"
#include "ff.h"
#include "diskio.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    fv_fido_fixture fixture;
    fv_session_access access;
    fv_account_reply reply;
    fv_backup backup;
} device;

static device source, target, other;
static fv_account_workspace work;
static uint8_t pair[40], file[sizeof(fv_backup_file)], pair_digest[32], file_digest[32];
static const char *images;
static void dump_image(const device *d, const char *name) {
    if (!images) return;
    char path[1024];
    int n = snprintf(path,sizeof(path),"%s/%s.img",images,name);
    assert(n > 0 && (size_t)n < sizeof(path));
    FILE *fp = fopen(path,"wbx");
    assert(fp && fwrite(d->backup.disk,sizeof(d->backup.disk),1,fp)==1 && !fclose(fp));
}
static const char password[] = "only@the$display!";
static const fv_account_request saved = {
    .action = FV_ACCOUNT_ADD_PASSWORD, .label = "First site", .login = "alice@example.org",
    .value = "only@the$display!"
};
static const fv_account_request seed = {
    .action = FV_ACCOUNT_ADD_HOTP, .label = "Never mirrored", .digits = 6,
    .value = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
};
static void init(device *d, unsigned n) {
    memset(d, 0, sizeof(*d));
    d->access = (fv_session_access){FV_ACCESS_ACCOUNTS, n};
    fv_fido_fixture_init_seed(&d->fixture, (uint16_t[4]){1}, 1, n);
}

static bool empty(const void *p, size_t n) {
    const uint8_t *a = p;
    while (n--) if (*a++) return false;
    return true;
}
static void run(device *d, fv_account_request q, fv_account_status expected) {
    fv_accounts_execute(&d->fixture.vault, &d->access, d->access.generation, &q, &d->reply, &work, &d->backup);
    if (d->reply.status != expected)
        fprintf(stderr, "action %u: expected status %u got %u\n", q.action, expected, d->reply.status);
    assert(d->reply.status == expected);
    assert(empty(&work, sizeof(work)));
    if (q.action >= FV_BACKUP_SEND) {
        assert(!d->reply.value[0] && !d->reply.label[0] && !d->reply.login[0]);
        if (expected != FV_ACCOUNT_OK && expected != FV_ACCOUNT_WAITING)
            assert(empty(&d->backup, sizeof(d->backup)));
    }
}
static void step(device *d, fv_account_action action, fv_backup_phase phase) {
    fv_account_request q = {.action = action};
    memcpy(q.revision, d->reply.revision, 32);
    run(d, q, FV_ACCOUNT_OK);
    assert(d->reply.phase == phase);
}

/* The firmware's own FatFs build acts as an ordinary USB host. */
static device *mounted;
static uint32_t medium;
static bool writable;
DSTATUS disk_initialize(BYTE drive) {
    assert(!drive && mounted);
    return writable ? 0 : STA_PROTECT;
}
DSTATUS disk_status(BYTE drive) { return disk_initialize(drive); }
static fv_block_result_t io(device *d, bool write, uint32_t lba, unsigned count, uint8_t *data) {
    return fv_backup_io(&d->backup, &d->access, d->access.generation, medium, write, lba, count, data);
}
DRESULT disk_read(BYTE drive, BYTE *data, LBA_t sector, UINT count) {
    assert(!drive && mounted);
    return io(mounted, false, sector, count, data) ? RES_ERROR : RES_OK;
}
DRESULT disk_write(BYTE drive, const BYTE *data, LBA_t sector, UINT count) {
    assert(!drive && mounted);
    return io(mounted, true, sector, count, (BYTE *)data) ? RES_ERROR : RES_OK;
}
DRESULT disk_ioctl(BYTE drive, BYTE cmd, void *data) {
    assert(!drive && mounted);
    if (cmd == CTRL_SYNC) return RES_OK;
    if (cmd == GET_SECTOR_COUNT) { *(LBA_t *)data = FV_BACKUP_SECTORS; return RES_OK; }
    return RES_PARERR;
}
DWORD get_fattime(void) { return 0x00210000; }
static void copy(device *d, bool write, bool pairing) {
    FATFS fs;
    FIL f;
    UINT n = 0;
    mounted = d;
    medium = fv_backup_medium(&d->backup, &d->access, &writable);
    assert(medium && (!write || writable));
    assert(f_mount(&fs, "0:", 1) == FR_OK && fs.fs_type == FS_FAT12 && fs.n_fats == 2);
    const char *path = pairing ? "0:/PAIR.FV" : "0:/BACKUP.FV";
    uint8_t *data = pairing ? pair : file;
    unsigned size = pairing ? sizeof(pair) : sizeof(file);
    assert(f_open(&f, path, write ? FA_CREATE_ALWAYS | FA_WRITE : FA_READ) == FR_OK);
    if (write) assert(f_write(&f, data, size, &n) == FR_OK);
    else {
        assert(f_size(&f) == size);
        assert(f_read(&f, data, size, &n) == FR_OK);
    }
    assert(n == size && f_close(&f) == FR_OK && f_mount(NULL, "0:", 0) == FR_OK);
    mounted = NULL;
}

static void receive(device *d) {
    step(d, FV_BACKUP_RECEIVE, FV_BACKUP_WAIT_FILE);
    copy(d, false, true);
    memcpy(pair_digest, d->reply.revision, 32);
}
static void check_sender(void) {
    step(&source, FV_BACKUP_SEND, FV_BACKUP_WAIT_PAIR);
    dump_image(&source, "send");
    run(&source, (fv_account_request){.action=FV_BACKUP_CHECK}, FV_ACCOUNT_WAITING);
    copy(&source, true, true);
    step(&source, FV_BACKUP_CHECK, FV_BACKUP_VERIFY_PAIR);
    assert(!memcmp(pair_digest, source.reply.revision, 32));
    assert(!fv_backup_medium(&source.backup, &source.access, &writable));
    assert(io(&source, true, 0, 1, file) == FV_BLOCK_ERROR_NOT_READY);
}
static void export_file(void) {
    check_sender();
    uint32_t old = medium;
    step(&source, FV_BACKUP_SEAL, FV_BACKUP_READY);
    dump_image(&source, "backup");
    copy(&source, false, false);
    assert(old != medium && !writable);
    assert(io(&source, true, 0, 1, file) == FV_BLOCK_ERROR_READ_ONLY);
    assert(!memcmp(file, "FVBACK01", 8));
    memcpy(file_digest, source.reply.revision, 32);
    for (unsigned i = 0; i < sizeof(source.backup.disk)-64; ++i) {
        const uint8_t *p = source.backup.disk+i;
        assert(memcmp(p,password,strlen(password)) && memcmp(p,saved.login,strlen(saved.login)) &&
               memcmp(p,seed.label,strlen(seed.label)) && memcmp(p,"12345678901234567890",20));
    }
    step(&source, FV_BACKUP_CANCEL, FV_BACKUP_CANCELLED);
    assert(empty(&source.backup,sizeof(source.backup)));
}
static void check_receiver(device *d) {
    copy(d, true, false);
    step(d, FV_BACKUP_CHECK, FV_BACKUP_VERIFY_FILE);
    assert(!memcmp(file_digest, d->reply.revision, 32));
    assert(io(d, true, 0, 1, file) == FV_BLOCK_ERROR_NOT_READY);
    assert(empty(d->backup.disk, sizeof(d->backup.disk)));
}
static void import_error(device *d, fv_account_status status) {
    fv_account_request q = {.action = FV_BACKUP_IMPORT};
    memcpy(q.revision, d->reply.revision, 32);
    uint64_t before = d->fixture.authority.sequence;
    run(d, q, status);
    assert(d->fixture.authority.sequence == before);
}
static void roundtrip(void) {
    init(&source, 9); init(&target, 71); init(&other, 161);
    run(&source, seed, FV_ACCOUNT_OK);
    run(&source, (fv_account_request){.action=FV_BACKUP_SEND}, FV_ACCOUNT_NO_PASSWORDS);
    run(&source, saved, FV_ACCOUNT_OK);
    run(&target, seed, FV_ACCOUNT_OK);
    receive(&target);
    dump_image(&target, "receive");
    run(&target, (fv_account_request){.action=FV_BACKUP_CHECK}, FV_ACCOUNT_WAITING);
    assert(!memcmp(pair_digest, target.reply.revision, 32));
    export_file();
    images = NULL;
    check_receiver(&target);
    step(&target, FV_BACKUP_IMPORT, FV_BACKUP_IMPORTED);
    assert(target.reply.count == 1 && empty(&target.backup, sizeof(target.backup)));
    fv_fido_fixture_change(&target.fixture);
    run(&target, (fv_account_request){.index=1}, FV_ACCOUNT_OK);
    assert(target.reply.count == 2 && !strcmp(target.reply.login,saved.login));
    fv_account_request reveal = {.action=FV_ACCOUNT_REVEAL, .index=1};
    memcpy(reveal.revision,target.reply.revision,32);
    run(&target,reveal,FV_ACCOUNT_OK);
    assert(!strcmp(target.reply.value,password));
    /* Exact repeats are a no-op, including after a credential change. */
    uint64_t seq = target.fixture.authority.sequence;
    receive(&target);
    check_receiver(&target);
    step(&target, FV_BACKUP_IMPORT, FV_BACKUP_IMPORTED);
    assert(!target.reply.count && seq == target.fixture.authority.sequence);
}

static void refusals(void) {
    receive(&other);
    copy(&other, true, false);
    run(&other, (fv_account_request){.action=FV_BACKUP_CHECK}, FV_ACCOUNT_BAD_BACKUP);
    receive(&source);
    step(&source,FV_BACKUP_CANCEL,FV_BACKUP_CANCELLED);
    step(&source,FV_BACKUP_SEND,FV_BACKUP_WAIT_PAIR);
    copy(&source,true,true);
    run(&source,(fv_account_request){.action=FV_BACKUP_CHECK},FV_ACCOUNT_BAD_BACKUP);
    receive(&target);
    check_sender();
    run(&source, (fv_account_request){.action=FV_BACKUP_SEAL}, FV_ACCOUNT_DENIED);
    check_sender();
    ++source.access.generation;
    run(&source, (fv_account_request){.action=FV_BACKUP_SEAL}, FV_ACCOUNT_DENIED);
    check_sender();
    run(&source,(fv_account_request){.action=FV_ACCOUNT_BROWSE},FV_ACCOUNT_DENIED);
    /* A modified payload first has a different displayed fingerprint. If
     * approved anyway it must still fail authenticated decryption. */
    file[109] ^= 1;
    copy(&target,true,false);
    step(&target,FV_BACKUP_CHECK,FV_BACKUP_VERIFY_FILE);
    assert(memcmp(target.reply.revision,file_digest,32));
    import_error(&target,FV_ACCOUNT_BAD_BACKUP);
    file[109] ^= 1;
    receive(&target);
    check_receiver(&target);
    target.reply.revision[31] ^= 1;
    import_error(&target,FV_ACCOUNT_DENIED);
    receive(&target);
    check_receiver(&target);
    step(&target,FV_BACKUP_CANCEL,FV_BACKUP_CANCELLED);
    run(&target,(fv_account_request){.action=FV_BACKUP_IMPORT},FV_ACCOUNT_DENIED);
}
static void bounds(void) {
    receive(&target);
    uint8_t block[512];
    assert(io(&target,false,UINT32_MAX,1,block)==FV_BLOCK_ERROR_OUT_OF_RANGE);
    assert(io(&target,false,1,UINT32_MAX,block)==FV_BLOCK_ERROR_OUT_OF_RANGE);
    assert(io(&target,false,0,0,block)==FV_BLOCK_ERROR_INVALID_ARGUMENT);
    assert(io(&target,true,0,1,NULL)==FV_BLOCK_ERROR_INVALID_ARGUMENT);
    assert(fv_backup_io(&target.backup,&target.access,target.access.generation,medium+1,
                        false,0,1,block)==FV_BLOCK_ERROR_NOT_READY);
    target.access.mode = FV_ACCESS_FULL;
    assert(io(&target,false,0,1,block)==FV_BLOCK_ERROR_NOT_READY);
    target.access.mode = FV_ACCESS_ACCOUNTS;
    copy(&target,true,false);
    fv_backup *b = &target.backup;
    uint8_t *entry = b->disk + 3*512 + 64;
    assert(!memcmp(entry,"BACKUP  FV ",11));
    uint8_t first = entry[26];
    entry[26] = 1; assert(!fv_backup_read(b,false));
    entry[26] = 250; assert(!fv_backup_read(b,false));
    entry[26] = first;
    entry[28] ^= 1; assert(!fv_backup_read(b,false)); entry[28] ^= 1;
    memcpy(entry+32,entry,32); assert(!fv_backup_read(b,false)); memset(entry+32,0,32);
    uint8_t *chain = b->disk + 512 + first + first/2;
    uint8_t value = *chain;
    *chain ^= 0x10; assert(!fv_backup_read(b,false)); *chain = value;
    assert(first == 3);
    chain[0] = chain[512] = (uint8_t)((value & 15) | (first<<4));
    assert(!fv_backup_read(b,false)); /* cycle */
    chain[0] = chain[512] = value;
    assert(fv_backup_read(b,false));
    step(&target,FV_BACKUP_CANCEL,FV_BACKUP_CANCELLED);
}
static void atomicity(void) {
    fv_account_request second=saved;
    strcpy(second.label,"Next password");
    run(&source,second,FV_ACCOUNT_OK);
    second.value[0]='D';
    run(&other,second,FV_ACCOUNT_OK);
    receive(&other); export_file(); check_receiver(&other);
    import_error(&other,FV_ACCOUNT_CONFLICT);
    run(&other,(fv_account_request){0},FV_ACCOUNT_OK);
    assert(other.reply.count == 1 && !strcmp(other.reply.label,second.label));
    receive(&target); export_file(); check_receiver(&target);
    target.fixture.fail_sync = target.fixture.syncs+1;
    import_error(&target,FV_ACCOUNT_FAILED);
    fv_fido_fixture_power_cut(&target.fixture, true);
    fv_fido_fixture_unlock(&target.fixture);
    run(&target,(fv_account_request){0},FV_ACCOUNT_OK);
    assert(target.reply.count == 2);
    fv_passwords invalid={.count=1};
    invalid.records[0].digits=6;
    assert(fv_accounts_merge(&work.catalog,&invalid)==FV_ACCOUNT_BAD_BACKUP);
}
int main(int argc, char **argv) {
    if (argc==2) images=argv[1];
    roundtrip(); refusals(); bounds(); atomicity();
    fv_fido_fixture_close(&source.fixture);
    fv_fido_fixture_close(&target.fixture);
    fv_fido_fixture_close(&other.fixture);
    puts("Password transfer: FatFs, device binding, two approvals, disk bounds, conflict and power cut passed");
}
