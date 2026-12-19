/* Exercise the real RP2354 source driver against synthetic register values. */
#include "fuse_vault/entropy_check.h"
#include "pico/time.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

trng_hw_t fake_trng;
static uint64_t now;
uint64_t time_us_64(void) { return now; }
void tight_loop_contents(void) { now+=250000; }

static void expect_rejection(fv_rp2354_entropy *source) {
    uint8_t out[24], empty[24]={0};
    memset(out,0x55,sizeof(out));
    assert(fv_rp2354_entropy_block(source,out)!=0);
    assert(!memcmp(out,empty,sizeof(out)) && source->failed && source->failures==1);
    assert(!fake_trng.rnd_source_enable && !source->blocks);
    /* Even if the next status says valid, an explicit reinit is required. */
    fake_trng.rng_isr=1;
    memset(out,0x55,sizeof(out));
    assert(fv_rp2354_entropy_block(source,out)!=0);
    assert(!memcmp(out,empty,sizeof(out)) && source->failures==1 && !source->blocks);
}

int main(void) {
    fv_rp2354_entropy source;
    uint8_t out[24];
    for(unsigned i=0;i<6;++i)fake_trng.ehr_data[i]=0x04030201u;
    fv_rp2354_entropy_init(&source);
    assert(!fake_trng.trng_config && fake_trng.sample_cnt1==400);
    assert(!fake_trng.trng_debug_control && !fake_trng.rng_debug_en_input);
    fake_trng.rng_isr=1;
    assert(!fv_rp2354_entropy_block(&source,out));
    assert(source.blocks==1 && !source.failed && !fake_trng.rnd_source_enable);
    for(unsigned i=0;i<24;++i)assert(out[i]==1+i%4);
    for(unsigned status=2;status<=15;++status) {
        fv_rp2354_entropy_init(&source);
        fake_trng.rng_isr=status;
        expect_rejection(&source);
        assert(source.last_status==status && !source.timeouts);
    }
    uint32_t *settings[]={&fake_trng.sample_cnt1,&fake_trng.trng_config,
                          &fake_trng.trng_debug_control,&fake_trng.rng_debug_en_input};
    for(unsigned i=0;i<4;++i) {
        fv_rp2354_entropy_init(&source);
        *settings[i]^=1u;
        expect_rejection(&source);
    }
    fv_rp2354_entropy_init(&source);
    fake_trng.rng_isr=0;
    expect_rejection(&source);
    assert(source.timeouts==1 && source.elapsed_us==1000000);
    fake_trng.rng_isr=0;
    fv_entropy_check trial=fv_check_entropy_source();
    assert(trial.groups==1 && trial.timeouts==1 && trial.failures==1 && !trial.blocks);
    fake_trng.rng_isr=4;
    trial=fv_check_entropy_source();
    assert(trial.groups==256 && trial.continuous==256 && trial.failures==256 && !trial.blocks);
    assert(!trial.von_neumann && !trial.autocorrelation && !trial.timeouts);
    fake_trng.rng_isr=1;
    trial=fv_check_entropy_source();
    assert(trial.groups==256 && trial.blocks==4096 && !trial.failures && !trial.status);
    puts("Hardware source status, configuration, timeout, output clearing and failure latch passed");
    return 0;
}
