#include "fido_test_platform.h"
#include <assert.h>
#include <string.h>

static void lifecycle(const uint16_t algorithms[4],unsigned layers){
    fv_fido_fixture f;
    fv_fido_fixture_init(&f,algorithms,layers);
    fv_fido_journal s={0};
    alignas(4) uint8_t data[512],expected[512];
    memset(expected,0x91,sizeof(expected));
    memcpy(data,expected,sizeof(data));
    assert(fv_vault_write(&f.vault,7,1,data)==FV_BLOCK_OK);
    unsigned writes=f.writes;
    uint64_t sequence=f.authority.sequence;
    assert(fv_fido_journal_initialize(&s,&f.vault,false)!=0 && f.writes==writes);
    assert(!fv_fido_journal_initialize(&s,&f.vault,true));
    assert(fv_fido_journal_read(&s,0,data,sizeof(data)) && data[0]==255);
    memset(data,0x39,sizeof(data));
    assert(fv_fido_journal_write(&s,0,data,sizeof(data)));
    assert(fv_fido_journal_commit(&s) && f.authority.sequence==sequence);
    uint8_t key[32],same[32];
    assert(!fv_fido_journal_key(&s,key) && memcmp(key,f.vault.vmk,32));
    fv_working_keys usb;
    assert(!fv_derive_working_keys(f.vault.vmk,&f.vault.config.volume,&usb));
    assert(memcmp(key,usb.integrity,32) && memcmp(key,usb.layers[0],32));
    fv_working_keys_clear(&usb);

    fv_fido_journal_close(&s);
    fv_vault_lock(&f.vault);
    assert(fv_fido_journal_open(&s,&f.vault)!=0);
    fv_fido_fixture_unlock(&f);
    assert(!fv_fido_journal_open(&s,&f.vault));
    uint8_t recovered[512];
    assert(fv_fido_journal_read(&s,0,recovered,sizeof(recovered)) && !memcmp(data,recovered,512));
    fv_fido_journal_close(&s);
    fv_fido_fixture_change(&f);
    assert(!fv_fido_journal_open(&s,&f.vault));
    assert(!fv_fido_journal_key(&s,same) && !memcmp(key,same,32));
    assert(fv_fido_journal_read(&s,0,recovered,sizeof(recovered)) && !memcmp(data,recovered,512));
    assert(fv_vault_read(&f.vault,7,1,data)==FV_BLOCK_OK && !memcmp(data,expected,512));
    f.authority.status=FV_ENROLLMENT_DESTROY_PENDING;
    assert(fv_fido_journal_key(&s,same)!=0 && !memcmp(same,(uint8_t[32]){0},32));
    f.authority.status=FV_ENROLLMENT_ACTIVE;
    f.present=false;
    assert(!fv_fido_journal_commit(&s) && !s.ready);
    f.present=true;
    fv_fido_journal_close(&s);
    fv_fido_fixture_close(&f);
}

static void reverify(void){
    fv_fido_fixture f;const uint16_t alg[4]={1};fv_fido_fixture_init(&f,alg,1);
    uint8_t vmk[32];memcpy(vmk,f.vault.vmk,32);uint64_t generation=f.vault.config.credential_generation;
    const uint8_t secret[]="fixture secret",wrong[]="wrong";
    assert(fv_vault_reverify(&f.vault,secret,sizeof(secret)-1)==FV_VAULT_OK);
    assert(f.vault.unlocked && !memcmp(vmk,f.vault.vmk,32) && f.vault.config.credential_generation==generation);
    assert(fv_vault_reverify(&f.vault,wrong,sizeof(wrong)-1)!=FV_VAULT_OK);
    assert(!f.vault.unlocked && f.authority.attempts==1);
    assert(fv_vault_reverify(&f.vault,secret,sizeof(secret)-1)==FV_VAULT_DENIED);
    assert(f.authority.attempts==1);
    for(unsigned i=1;i<10;i++)assert(fv_vault_unlock(&f.vault,&f.platform,wrong,sizeof(wrong)-1)!=FV_VAULT_OK);
    assert(f.destroyed && f.authority.status==FV_ENROLLMENT_DESTROYED);
    assert(fv_vault_unlock(&f.vault,&f.platform,secret,sizeof(secret)-1)==FV_VAULT_DENIED);
    fv_fido_journal s={0};
    assert(fv_fido_journal_open(&s,&f.vault)!=0);
    fv_fido_fixture_close(&f);
}

int main(void){
    reverify();
    const uint16_t algs[][4]={{1},{2},{1,2,1,2},{3},{1,3,2,3},{4},{5}};
    for(unsigned i=0;i<sizeof(algs)/sizeof(algs[0]);i++)lifecycle(algs[i],algs[i][1]?4:1);
    puts("FIDO journal lifecycle and key separation passed");
}
