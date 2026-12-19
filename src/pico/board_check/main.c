/* Standalone read-only diagnostic. No vault, enrollment, files or USB disk.
 * USB exposes only aggregate results once all test buffers have been erased. */
#include "boot/picoboot_constants.h"
#include "fuse_vault/entropy_check.h"
#include "fuse_vault/rp2354_sd.h"
#include "pico/bootrom.h"
#include "pico/stdlib.h"
#include <stdio.h>
#include <string.h>

enum { SECTORS = 8, WINDOWS = 64, PASSES = 4 };
static _Alignas(4) uint8_t first[SECTORS*512], second[SECTORS*512];
static unsigned initializations, comparisons;

static void clear_bytes(volatile uint8_t *p, size_t n) {
    while (n--) *p++ = 0;
}

static bool check_card(void) {
    static fv_rp2354_sd_t sd;
    if (!fv_rp2354_sd_init(&sd)) return false;
    fv_block_device_t *d = &sd.interface;
    uint64_t count = d->ops->block_count(d);
    if (count < SECTORS) return false;
    for (unsigned pass=0; pass<PASSES; ++pass) {
        if (pass && !fv_rp2354_sd_reinitialize(&sd)) return false;
        if (!d->ops->is_present(d) || d->ops->block_count(d) != count) return false;
        ++initializations;
        for (unsigned i=0; i<WINDOWS; ++i) {
            uint64_t lba = (count-SECTORS)*i/(WINDOWS-1);
            if (d->ops->read(d,lba,SECTORS,first) != FV_BLOCK_OK ||
                d->ops->read(d,lba,SECTORS,second) != FV_BLOCK_OK ||
                memcmp(first,second,sizeof(first))) return false;
            ++comparisons;
        }
    }
    return !fv_rp2354_sd_take_failure_event(&sd);
}

int main(void) {
    /* Same USB-C mux defaults as the ALIVE probe. Keep the display dark. */
    gpio_init(FUSE_VAULT_TFT_BACKLIGHT_PIN);
    gpio_put(FUSE_VAULT_TFT_BACKLIGHT_PIN,!FUSE_VAULT_TFT_BACKLIGHT_ENABLE_LEVEL);
    gpio_set_dir(FUSE_VAULT_TFT_BACKLIGHT_PIN,GPIO_OUT);
    bool card_ok = check_card();
    clear_bytes(first,sizeof(first));
    clear_bytes(second,sizeof(second));
    fv_entropy_check stats = fv_check_entropy_source();
    stdio_init_all();
    char command[16];
    unsigned used=0;
    for (;;) {
        int c = getchar_timeout_us(10000);
        if (c < 0 || c == '\r') continue;
        if (c != '\n') {
            if (used < sizeof(command)-1) command[used++] = (char)c;
            continue;
        }
        command[used]=0;
        used=0;
        if (!strcmp(command,"CHECK"))
            printf("{\"command\":\"io_check\",\"ok\":true,\"sd_ok\":%s,\"initializations\":%u,"
                   "\"matched_pairs\":%u,\"sectors_per_read\":%u,\"rng_groups\":%u,"
                   "\"rng_blocks\":%u,\"rng_failures\":%u,\"rng_status_or\":%u,\"timeouts\":%u,"
                   "\"autocorrelation\":%u,\"continuous\":%u,\"von_neumann\":%u}\n",
                   card_ok?"true":"false",initializations,comparisons,SECTORS,
                   stats.groups,stats.blocks,stats.failures,stats.status,stats.timeouts,
                   stats.autocorrelation,stats.continuous,stats.von_neumann);
        else if (!strcmp(command,"BOOTSEL")) {
            int result = rom_reboot(REBOOT2_FLAG_REBOOT_TYPE_BOOTSEL,500,0,0);
            printf("{\"command\":\"bootsel\",\"ok\":%s,\"result\":%d}\n",result?"false":"true",result);
        }
    }
}
