#include "hpke.h"
#include <assert.h>
#include <string.h>
#include <stdio.h>

/* RFC 9180 Appendix A.2.1, sequence 0. Test-only key material. */
static void decode(const char *hex, uint8_t *out) {
    while (*hex) {
        unsigned value;
        assert(sscanf(hex,"%2x",&value) == 1);
        *out++ = (uint8_t)value;
        hex += 2;
    }
}
static int random_bytes(void *ctx, uint8_t *out, size_t n) {
    bool *first = ctx;
    if (*first) {
        assert(n == 32);
        decode("f4ec9b33b792c372c1d2c2063507b684ef925b8c75a42dbcbf57d63ccd381600",out);
        *first = false;
    } else memset(out, 0x4e, n);
    return 0;
}
int main(void) {
    uint8_t sk[32], pk[32], expected[32], enc[32], cipher[45], reference[45], recovered[29];
    uint8_t msg[29], aad[7];
    const char *info = "Ode on a Grecian Urn";
    decode("4265617574792069732074727574682c20747275746820626561757479",msg);
    decode("436f756e742d30",aad);
    decode("8057991eef8f1f1af18f4a9491d16a1ce333f695d4db8e38da75975c4478e0fb",sk);
    decode("4310ee97d88cc1f088a5576c77ab0cf5c3ac797f3d95139c6c84b5429c59662a",expected);
    decode("1c5250d8034ec2b784ba2cfd69dbdb8af406cfe3ff938e131f0def8c8b60b4db21993c62ce81883d2dd1b51a28",reference);
    bool first = false;
    assert(fv_hpke_public(sk, pk, random_bytes, &first));
    assert(!memcmp(pk,expected,32));
    first = true;
    assert(fv_hpke_seal(pk,enc,random_bytes,&first,info,aad,7,msg,29,cipher,cipher+29));
    decode("1afa08d3dec047a643885163f1180476fa7ddb54c6a8029ea33f95796bf2ac4a",expected);
    assert(!memcmp(enc,expected,32) && !memcmp(cipher,reference,45));
    assert(fv_hpke_open(sk,enc,random_bytes,&first,info,aad,7,cipher,29,cipher+29,recovered));
    assert(!memcmp(msg,recovered,29));
    cipher[44] ^= 1;
    assert(!fv_hpke_open(sk,enc,random_bytes,&first,info,aad,7,cipher,29,cipher+29,recovered));
    assert(!memcmp(recovered,(uint8_t[29]){0},29));
    assert(!fv_hpke_seal((uint8_t[32]){0},enc,random_bytes,&first,info,aad,7,msg,29,cipher,cipher+29));
    puts("RFC 9180 A.2.1: encapsulation, ciphertext, authentication and rejection passed");
}
