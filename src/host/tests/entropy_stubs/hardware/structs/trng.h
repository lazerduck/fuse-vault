#ifndef FV_FAKE_TRNG_H
#define FV_FAKE_TRNG_H
#include <stdint.h>
#define TRNG_RNG_ISR_AUTOCORR_ERR_BITS 2u
#define TRNG_RNG_ISR_CRNGT_ERR_BITS 4u
#define TRNG_RNG_ISR_VN_ERR_BITS 8u
typedef struct {
    uint32_t rnd_source_enable, trng_sw_reset, rng_imr, trng_config, sample_cnt1;
    uint32_t trng_debug_control, rng_debug_en_input, rng_icr, rng_isr;
    uint32_t ehr_data[6], autocorr_statistic;
} trng_hw_t;
extern trng_hw_t fake_trng;
#define trng_hw (&fake_trng)
#endif
