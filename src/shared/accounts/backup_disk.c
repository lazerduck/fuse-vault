#include "backup_internal.h"
#include <mbedtls/platform_util.h>
#include <string.h>

/* FAT12 superfloppy, one sector/cluster. Only the firmware writes a BPB.
 * Never follow geometry, filenames, subdirectories or lengths from the host
 * to decide what or how much memory can be read. */
enum { ROOT = 3, ROOT_ENTRIES = 32, DATA = ROOT + ROOT_ENTRIES / 16,
       END_CLUSTER = 2 + FV_BACKUP_SECTORS - DATA };
_Static_assert(END_CLUSTER <= 256 && FV_BACKUP_SECTORS >= 128, "one FAT sector, FatFs minimum");
static const char pair_name[] = "PAIR    FV ";
static const char backup_name[] = "BACKUP  FV ";

void fv_backup_close(fv_backup *b) {
    mbedtls_platform_zeroize(b, sizeof(*b));
}

uint32_t fv_backup_medium(const fv_backup *b, const fv_session_access *access, bool *writable) {
    *writable = false;
    if (!b || !access || access->mode != FV_ACCESS_ACCOUNTS || !b->serial ||
        access->generation != b->generation) return 0;
    if (b->phase == FV_BACKUP_READY) return b->serial;
    if (b->phase != FV_BACKUP_WAIT_PAIR && b->phase != FV_BACKUP_WAIT_FILE) return 0;
    *writable = true;
    return b->serial;
}

fv_block_result_t fv_backup_io(fv_backup *b, const fv_session_access *access, uint32_t generation,
                               uint32_t serial, bool write, uint32_t lba, uint32_t count, uint8_t *data) {
    bool writable;
    if (!serial || fv_backup_medium(b, access, &writable) != serial ||
        b->generation != generation) return FV_BLOCK_ERROR_NOT_READY;
    if (write && !writable) return FV_BLOCK_ERROR_READ_ONLY;
    if (!data || !count) return FV_BLOCK_ERROR_INVALID_ARGUMENT;
    if (lba >= FV_BACKUP_SECTORS || count > FV_BACKUP_SECTORS - lba)
        return FV_BLOCK_ERROR_OUT_OF_RANGE;
    uint8_t *ptr = b->disk + lba * FV_BLOCK_SIZE;
    if (write) memcpy(ptr, data, count * FV_BLOCK_SIZE);
    else memcpy(data, ptr, count * FV_BLOCK_SIZE);
    return FV_BLOCK_OK;
}

static void put(uint8_t *p, uint32_t value, unsigned n) {
    while (n--) { *p++ = (uint8_t)value; value >>= 8; }
}

static uint32_t get(const uint8_t *p, unsigned n) {
    uint32_t value = 0;
    while (n) value = (value << 8) | p[--n];
    return value;
}

static unsigned next(const uint8_t *fat, unsigned cluster) {
    unsigned pair = get(fat + cluster + cluster / 2, 2);
    return (cluster & 1) ? pair >> 4 : pair & 4095;
}

void fv_backup_format(fv_backup *b) {
    bool receive = b->phase == FV_BACKUP_WAIT_FILE;
    const char *label = receive ? "FV RECEIVE " : b->phase == FV_BACKUP_READY ? "FV BACKUP  " : "FV SEND    ";
    uint8_t *p = b->disk, *fat = p + 512, *entry = p + ROOT * 512;
    memset(p, 0, sizeof(b->disk));
    memcpy(p, "\xeb\x3c\x90" "MSDOS5.0", 11);
    put(p+11, 512, 2);
    p[13] = 1; p[14] = 1; p[16] = 2;
    put(p+17, ROOT_ENTRIES, 2);
    put(p+19, FV_BACKUP_SECTORS, 2);
    p[21] = 0xf8; p[22] = 1; p[24] = 32; p[26] = 4;
    p[36] = 0x80; p[38] = 0x29;
    put(p+39, b->serial, 4);
    memcpy(p+43, label, 11);
    memcpy(p+54, "FAT12   ", 8);
    p[510] = 0x55; p[511] = 0xaa;
    memcpy(entry, label, 11);
    entry[11] = 8;
    put(fat, 0xfffff8, 3);
    if (receive || b->phase == FV_BACKUP_READY) {
        unsigned n = receive ? sizeof(b->frozen.header) : sizeof(b->frozen);
        entry += 32;
        memcpy(entry, receive ? pair_name : backup_name, 11);
        entry[11] = 0x21; /* Read-only + archive */
        put(entry+16, 0x21, 2); put(entry+18, 0x21, 2); put(entry+24, 0x21, 2);
        put(entry+26, 2, 2); put(entry+28, n, 4);
        memcpy(p + DATA * 512, &b->frozen, n);
        for (unsigned i = 2; n; ++i) {
            unsigned successor = n <= 512 ? 0xfff : i + 1;
            uint8_t *f = fat + i + i / 2;
            if (i & 1) put(f, (successor << 4) | (f[0] & 15), 2);
            else put(f, successor, 2);
            n -= n < 512 ? n : 512;
        }
    }
    memcpy(fat + 512, fat, 512);
}

/* No general-purpose filesystem on untrusted input. Accept a single 8.3
 * root entry, two agreeing FAT chains, and exactly the expected byte count.
 * A repeated cluster can never reach end-of-chain at the required length. */
bool fv_backup_read(fv_backup *b, bool pair) {
    const uint8_t *root = b->disk + ROOT * 512, *fat = b->disk + 512;
    const uint8_t *found = NULL;
    const char *name = pair ? pair_name : backup_name;
    unsigned n = pair ? sizeof(b->frozen.header) : sizeof(b->frozen);
    for (unsigned i = 0; i < ROOT_ENTRIES; ++i) {
        const uint8_t *entry = root + i * 32;
        if (!entry[0]) break;
        if (memcmp(entry, name, 11)) continue;
        if (found || (entry[11] & 0xd8) || get(entry+28, 4) != n) return false;
        found = entry;
    }
    if (!found) return false;
    unsigned cluster = get(found+26, 2);
    uint8_t *dest = (uint8_t *)&b->frozen;
    while (n) {
        if (cluster < 2 || cluster >= END_CLUSTER) return false;
        unsigned count = n < 512 ? n : 512;
        memcpy(dest, b->disk + (DATA + cluster - 2) * 512, count);
        dest += count;
        n -= count;
        unsigned successor = next(fat, cluster);
        if (next(fat+512, cluster) != successor) return false;
        cluster = successor;
    }
    return cluster >= 0xff8;
}
