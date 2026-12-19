#ifndef FV_ENTROPY_CHECK_H
#define FV_ENTROPY_CHECK_H

/* Board diagnostics only. Identical workload before USB starts and in the
 * active two-core RAM image. A failed trial is never resumed. */
#include "fuse_vault/rp2354_entropy.h"
#include "hardware/structs/trng.h"

typedef struct {
    unsigned groups, blocks, failures, status, timeouts;
    unsigned autocorrelation, continuous, von_neumann;
} fv_entropy_check;

static inline fv_entropy_check fv_check_entropy_source(void) {
    fv_entropy_check stats = {0};
    uint8_t sample[24];
    for (unsigned i=0; i<256; ++i) {
        fv_rp2354_entropy source;
        fv_rp2354_entropy_init(&source);
        ++stats.groups;
        for (unsigned j=0; j<16; ++j) {
            if (fv_rp2354_entropy_block(&source,sample)) {
                ++stats.failures;
                stats.status |= source.last_status;
                stats.timeouts += source.timeouts;
                if (source.last_status & TRNG_RNG_ISR_AUTOCORR_ERR_BITS) ++stats.autocorrelation;
                if (source.last_status & TRNG_RNG_ISR_CRNGT_ERR_BITS) ++stats.continuous;
                if (source.last_status & TRNG_RNG_ISR_VN_ERR_BITS) ++stats.von_neumann;
                break;
            }
            ++stats.blocks;
        }
        if (stats.timeouts) break;
    }
    volatile uint8_t *p = sample;
    for (unsigned i=0; i<sizeof(sample); ++i) p[i]=0;
    return stats;
}
#endif
