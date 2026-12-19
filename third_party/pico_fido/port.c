/* Fuse Vault platform adapter for the pinned Pico FIDO engine.
 * SPDX-License-Identifier: AGPL-3.0-only
 * No upstream hardware, boot, OTP or USB implementation is linked here. */
#include "fuse_vault/fido_engine.h"
#include "picokeys.h"
#include "fido.h"
#include "ctap.h"
#include "ctap2_cbor.h"
extern uint8_t keydev_dec[32];
extern bool has_keydev_dec;
#include "files.h"
#include "credential.h"
#include "resident_container.h"
#include "object_authorization.h"
#include "apdu.h"
#include "hid/ctap_hid.h"
#include "random.h"
#include "serial.h"
#include "otp.h"
#include "management.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/sha256.h"
#include <stdarg.h>
#include <time.h>
bool is_nk=false;
bool has_set_rtc(void) { return false; }
time_t get_rtc_time(void) { return 0; }
const known_app_t *find_app_by_rp_id_hash(const uint8_t *hash) { (void)hash; return NULL; }

static fv_fido_engine_ops_t platform;
static uint8_t *image;
static uint8_t uv_tokens[2][32];
static size_t storage_bytes;
static bool failed, dirty, opened, staging, local_management;
static uint32_t session_started;
void fv_pico_engine_fail(void) { failed = true; }
static uint8_t root_key[32], random_buffer[1024];
static uint8_t response_buffer[USB_BUFFER_SIZE];
static CTAPHID_FRAME request_frame;
CTAPHID_FRAME *ctap_req = &request_frame, *ctap_resp = (CTAPHID_FRAME *)response_buffer;
struct apdu apdu;
const bool _btrue = true, _bfalse = false;
/* Development identity; no upstream certificate/identity reuse. */
const uint8_t aaguid[16] = {'F','u','s','e','V','a','u','l','t',0,0,0,0,0,0,1};
const uint8_t *otp_key_1, *otp_key_2;
picokey_serial_t pico_serial;
char pico_serial_str[2 * PICO_UNIQUE_BOARD_ID_SIZE_BYTES + 1];
uint8_t pico_serial_hash[32];
phy_data_t phy_data = {.up_btn = 1, .enabled_curves = PHY_CURVE_SECP256R1};
bool force_button_wait = true;
uint8_t ITF_HID, ITF_HID_CTAP;
uint32_t board_millis(void) { return platform.millis ? platform.millis(platform.context) : 0; }
int fv_pico_log(const char *fmt, ...) { (void)fmt; return 0; }
bool cap_supported(uint16_t cap) { return cap == CAP_FIDO2; }
void led_blink_n_times(uint8_t n, uint8_t c, uint32_t a, uint32_t b) {
    (void)n; (void)c; (void)a; (void)b;
}
void led_set_mode(uint32_t mode) { (void)mode; }
bool fv_pico_reset_allowed(void) {
    return platform.reset_allowed?platform.reset_allowed(platform.context):
        (uint32_t)(board_millis()-session_started)<10000u;
}
static bool prf_requested;
void fv_pico_mark_prf(void) { prf_requested = true; }
bool fv_fido_engine_prf_requested(void) { return prf_requested; }
bool fv_pico_has_uv(void) { return platform.verify_user != NULL; }
uint8_t fv_pico_uv_retries(void) { return platform.uv_retries ? platform.uv_retries(platform.context) : 0; }
bool fv_pico_verify_user(const uint8_t *rp_hash) {
    return !failed && platform.verify_user && platform.verify_user(platform.context, rp_hash);
}
int fv_pico_wait_presence(void) {
    return !failed && platform.presence ? platform.presence(platform.context) : 2;
}
int random_fill_buffer(byte_array_t b) {
    if (!platform.random || !platform.random(platform.context,b.data,b.len)) {
        failed = true; if (b.data) memset(b.data,0,b.len); return PICOKEYS_EXEC_ERROR;
    }
    return 0;
}
int random_fill_iterator(void *ctx, unsigned char *out, size_t n) {
    (void)ctx; return random_fill_buffer(BYTE_ARRAY(out,n));
}
const uint8_t *random_bytes_get(size_t n) {
    if (n > sizeof(random_buffer)) { failed = true; return NULL; }
    if (random_fill_buffer(BYTE_ARRAY(random_buffer,n))) return NULL;
    return random_buffer;
}
/* Stable integer file offsets, never memory-mapped device flash addresses. */
#define STORE_BASE 4096u
static bool valid_address(uintptr_t a,size_t n) {
    if(a<STORE_BASE || n>storage_bytes || a-STORE_BASE>storage_bytes-n){failed=true;return false;}return true;
}
static uint8_t *address(uintptr_t a, size_t n) {
    if (!image || a < STORE_BASE || n > FV_FIDO_STORE_BYTES ||
        a - STORE_BASE > FV_FIDO_STORE_BYTES - n) { failed = true; return NULL; }
    return image + a - STORE_BASE;
}
int flash_program_block(uintptr_t a, const_byte_array_t b) {
    if(platform.storage_write){
        if(!valid_address(a,b.len) || !platform.storage_write(platform.storage_context,a-STORE_BASE,b.data,b.len)){failed=true;return PICOKEYS_EXEC_ERROR;}
        dirty=true;return 0;
    }
    uint8_t *p = address(a,b.len);
    if (!p || (!b.data && b.len)) return PICOKEYS_EXEC_ERROR;
    if (b.len) memmove(p,b.data,b.len); dirty = true; return 0;
}
int flash_program_halfword(uintptr_t a,uint16_t v) { return flash_program_block(a,CONST_BYTE_ARRAY((uint8_t*)&v,2)); }
int flash_program_word(uintptr_t a,uint32_t v) { return flash_program_block(a,CONST_BYTE_ARRAY((uint8_t*)&v,4)); }
int flash_program_uintptr(uintptr_t a,uintptr_t v) {
    if (v > UINT32_MAX) { failed=true; return PICOKEYS_EXEC_ERROR; }
    return flash_program_word(a,(uint32_t)v);
}
int flash_read_block(uintptr_t a,byte_array_t b) {
    if(platform.storage_read){
        if(!valid_address(a,b.len) || !platform.storage_read(platform.storage_context,a-STORE_BASE,b.data,b.len)){failed=true;if(b.data)memset(b.data,0,b.len);return PICOKEYS_EXEC_ERROR;}return 0;
    }
    uint8_t *p=address(a,b.len); if (!p) return PICOKEYS_EXEC_ERROR;
    memcpy(b.data,p,b.len); return 0;
}
uint8_t flash_read_uint8(uintptr_t a) { uint8_t v=0; (void)flash_read_block(a,BYTE_ARRAY(&v,1)); return v; }
uint16_t flash_read_uint16(uintptr_t a) { uint16_t v=0; (void)flash_read_block(a,BYTE_ARRAY((uint8_t*)&v,2)); return v; }
uint32_t flash_read_uint32(uintptr_t a) { uint32_t v=0; (void)flash_read_block(a,BYTE_ARRAY((uint8_t*)&v,4)); return v; }
uintptr_t flash_read_uintptr(uintptr_t a) { return flash_read_uint32(a); }
int flash_erase_page(uintptr_t a,size_t n) {
    if(platform.storage_write){uint8_t p[512];memset(p,255,sizeof(p));while(n){size_t k=n<512?n:512;if(flash_program_block(a,CONST_BYTE_ARRAY(p,k)))return PICOKEYS_EXEC_ERROR;a+=k;n-=k;}return 0;}
    uint8_t *p=address(a,n); if (!p) return PICOKEYS_EXEC_ERROR;
    memset(p,0xff,n); dirty=true; return 0;
}
bool flash_check_blank(const_byte_array_t b) {
    for (size_t i=0;i<b.len;i++) if (b.data[i]!=0xff) return false; return true;
}
void low_flash_task(void) {}
bool low_flash_commit_sync(uint32_t timeout) {
    (void)timeout;
    if (failed) return false;
    if (staging) return true;
    if (dirty) {
        if (platform.storage_commit ? !platform.storage_commit(platform.storage_context) : (!platform.commit || !platform.commit(platform.context,image,FV_FIDO_STORE_BYTES))) { failed=true; return false; }
        dirty=false;
    }
    return true;
}
void low_flash_commit(void) { (void)low_flash_commit_sync(0); }
void fv_pico_pin_session_clear(void);
void fv_pico_cred_session_clear(void);
void fv_pico_object_session_clear(void);
void fv_pico_credential_index_clear(void);
extern char *rp_id, *user_name, *display_name;
void fv_fido_engine_close(void) {
    fv_pico_pin_session_clear();
    fv_pico_cred_session_clear();
    fv_pico_object_session_clear();
    fv_pico_credential_index_clear();
    rp_id = user_name = display_name = NULL;
    fido_object_authorization_session_invalidate();
    reset_gna_state();
    memset(&paut,0,sizeof(paut)); memset(&ppaut,0,sizeof(ppaut));
    mbedtls_platform_zeroize(keydev_dec,sizeof(keydev_dec));
    mbedtls_platform_zeroize(session_pin,sizeof(session_pin));
    has_keydev_dec=false; keydev_unlocked=false;
    mbedtls_platform_zeroize(root_key,sizeof(root_key));
    mbedtls_platform_zeroize(random_buffer,sizeof(random_buffer));
    mbedtls_platform_zeroize(response_buffer,sizeof(response_buffer));
    if (image) mbedtls_platform_zeroize(image,FV_FIDO_STORE_BYTES);
    mbedtls_platform_zeroize(uv_tokens,sizeof(uv_tokens));
    image=NULL; otp_key_1=otp_key_2=NULL; opened=false; local_management=false;
    memset(&platform,0,sizeof(platform));
}
bool fv_fido_engine_open(uint8_t store[FV_FIDO_STORE_BYTES], const uint8_t root[32],
                        const uint8_t device_id[16], const fv_fido_engine_ops_t *ops) {
    if (opened || !root || !device_id || !ops || (!store && !ops->storage_read) || !ops->random ||
        (!ops->commit && !ops->storage_commit) || !ops->presence || !ops->millis ||
        !ops->verify_user || !ops->uv_retries) return false;
    if(ops->storage_read && (!ops->storage_write || !ops->storage_commit || !ops->storage_reset ||
       ops->storage_bytes<32768 || ops->storage_bytes>UINT32_MAX-STORE_BASE))return false;
    platform=*ops; image=store; failed=false; dirty=false;
    storage_bytes=ops->storage_read?ops->storage_bytes:FV_FIDO_STORE_BYTES;
    session_started = board_millis();
    memcpy(root_key,root,32); otp_key_1=root_key; otp_key_2=NULL;
    memcpy(pico_serial.id,device_id,sizeof(pico_serial.id));
    mbedtls_sha256(device_id,16,pico_serial_hash,0);
    flash_set_bounds(STORE_BASE,STORE_BASE+storage_bytes);
    staging=true; init_fido(); staging=false;
    if (!low_flash_commit_sync(0)) failed=true;
    if (failed) { fv_fido_engine_close(); return false; }
    opened=true; return true;
}
static int engine_get_info(bool configured) {
    CborEncoder e,m,a,o,k;
    CborError error=CborNoError;
    cbor_encoder_init(&e,apdu.rdata,USB_BUFFER_SIZE-8,0);
    CBOR_CHECK(cbor_encoder_create_map(&e,&m,8));
    CBOR_CHECK(cbor_encode_uint(&m,1)); CBOR_CHECK(cbor_encoder_create_array(&m,&a,2));
    CBOR_CHECK(cbor_encode_text_stringz(&a,"FIDO_2_0"));
    CBOR_CHECK(cbor_encode_text_stringz(&a,"FIDO_2_1")); CBOR_CHECK(cbor_encoder_close_container(&m,&a));
    CBOR_CHECK(cbor_encode_uint(&m,2)); CBOR_CHECK(cbor_encoder_create_array(&m,&a,2));
    CBOR_CHECK(cbor_encode_text_stringz(&a,"hmac-secret"));
    CBOR_CHECK(cbor_encode_text_stringz(&a,"hmac-secret-mc"));
    CBOR_CHECK(cbor_encoder_close_container(&m,&a));
    CBOR_CHECK(cbor_encode_uint(&m,3)); CBOR_CHECK(cbor_encode_byte_string(&m,aaguid,16));
    CBOR_CHECK(cbor_encode_uint(&m,4)); CBOR_CHECK(cbor_encoder_create_map(&m,&o,6));
    CBOR_CHECK(cbor_encode_text_stringz(&o,"rk")); CBOR_CHECK(cbor_encode_boolean(&o,true));
    CBOR_CHECK(cbor_encode_text_stringz(&o,"up")); CBOR_CHECK(cbor_encode_boolean(&o,true));
    {
        CBOR_CHECK(cbor_encode_text_stringz(&o,"uv")); CBOR_CHECK(cbor_encode_boolean(&o,configured));
        CBOR_CHECK(cbor_encode_text_stringz(&o,"alwaysUv")); CBOR_CHECK(cbor_encode_boolean(&o,true));
    }
    CBOR_CHECK(cbor_encode_text_stringz(&o,"credMgmt")); CBOR_CHECK(cbor_encode_boolean(&o,true));
    CBOR_CHECK(cbor_encode_text_stringz(&o,"pinUvAuthToken")); CBOR_CHECK(cbor_encode_boolean(&o,true));
    CBOR_CHECK(cbor_encoder_close_container(&m,&o));
    CBOR_CHECK(cbor_encode_uint(&m,5)); CBOR_CHECK(cbor_encode_uint(&m,FV_FIDO_ENGINE_MESSAGE_SIZE));
    CBOR_CHECK(cbor_encode_uint(&m,6)); CBOR_CHECK(cbor_encoder_create_array(&m,&a,2));
    CBOR_CHECK(cbor_encode_uint(&a,1)); CBOR_CHECK(cbor_encode_uint(&a,2)); CBOR_CHECK(cbor_encoder_close_container(&m,&a));
    CBOR_CHECK(cbor_encode_uint(&m,9)); CBOR_CHECK(cbor_encoder_create_array(&m,&a,1));
    CBOR_CHECK(cbor_encode_text_stringz(&a,"usb")); CBOR_CHECK(cbor_encoder_close_container(&m,&a));
    CBOR_CHECK(cbor_encode_uint(&m,10)); CBOR_CHECK(cbor_encoder_create_array(&m,&a,1));
    CBOR_CHECK(cbor_encoder_create_map(&a,&k,2));
    CBOR_CHECK(cbor_encode_text_stringz(&k,"alg")); CBOR_CHECK(cbor_encode_int(&k,-7));
    CBOR_CHECK(cbor_encode_text_stringz(&k,"type")); CBOR_CHECK(cbor_encode_text_stringz(&k,"public-key"));
    CBOR_CHECK(cbor_encoder_close_container(&a,&k)); CBOR_CHECK(cbor_encoder_close_container(&m,&a));
    CBOR_CHECK(cbor_encoder_close_container(&e,&m));
    apdu.rlen=(uint16_t)cbor_encoder_get_buffer_size(&e,apdu.rdata);
err:
    return error==CborNoError ? 0 : CTAP2_ERR_PROCESSING;
}
int cbor_get_assertion(const uint8_t *,size_t,bool);
size_t fv_fido_engine_info(bool configured,uint8_t *out,size_t capacity){
    if(!out || capacity<FV_FIDO_ENGINE_RESPONSE_SIZE)return 0;
    memset(response_buffer,0,sizeof(response_buffer));apdu.rdata=response_buffer+8;apdu.rlen=0;
    int r=engine_get_info(configured);out[0]=r?CTAP2_ERR_PROCESSING:0;
    if(r)return 1;
    memcpy(out+1,apdu.rdata,apdu.rlen);return (size_t)apdu.rlen+1;
}
size_t fv_fido_engine_command_channel(uint32_t channel, const uint8_t *req,size_t n,uint8_t *out,size_t cap) {
    request_frame.cid = channel;
    prf_requested = false;
    if (!out || cap < 1) return 0;
    out[0]=CTAP2_ERR_PROCESSING;
    /* Reject unusable response buffers before any persistent side effect. */
    if (cap < FV_FIDO_ENGINE_RESPONSE_SIZE) return 1;
    if (n>FV_FIDO_ENGINE_MESSAGE_SIZE) { out[0]=CTAP1_ERR_INVALID_LEN; return 1; }
    if (!opened || failed || !req || !n) return 1;
    if (platform.cancelled && platform.cancelled(platform.context)) {
        reset_gna_state(); fv_pico_cred_session_clear();
        out[0]=CTAP2_ERR_KEEPALIVE_CANCEL; return 1;
    }
    if (local_management) { out[0]=CTAP2_ERR_NOT_ALLOWED; return 1; }
    memset(response_buffer,0,sizeof(response_buffer));
    apdu.rdata=response_buffer+8; apdu.rlen=0;
    pin_uv_auth_token_tick();
    if (req[0]!=CTAP_GET_NEXT_ASSERTION) reset_gna_state();
    staging=true;
    int ret=CTAP1_ERR_INVALID_CMD;
    switch(req[0]) {
    case CTAP_GET_INFO: ret=n==1?engine_get_info(true):CTAP1_ERR_INVALID_LEN; break;
    case CTAP_MAKE_CREDENTIAL: ret=cbor_make_credential(req+1,n-1); break;
    case CTAP_GET_ASSERTION: ret=cbor_get_assertion(req+1,n-1,false); break;
    case CTAP_GET_NEXT_ASSERTION: ret=cbor_get_next_assertion(req+1,n-1); break;
    case CTAP_CLIENT_PIN: ret=cbor_client_pin(req+1,n-1); break;
    case CTAP_RESET:
        ret=n==1?cbor_reset():CTAP1_ERR_INVALID_LEN;
        if (!ret) { fv_pico_pin_session_clear(); fv_pico_cred_session_clear(); reset_gna_state(); }
        break;
    case CTAP_CREDENTIAL_MGMT: case 0x41: ret=cbor_cred_mgmt(req+1,n-1); break;
    }
    if (platform.cancelled && platform.cancelled(platform.context)) {
        reset_gna_state(); fv_pico_cred_session_clear(); ret=CTAP2_ERR_KEEPALIVE_CANCEL;
    }
    staging=false;
    if (!low_flash_commit_sync(0)) ret=CTAP2_ERR_PROCESSING;
    if (platform.cancelled && platform.cancelled(platform.context)) {
        reset_gna_state(); fv_pico_cred_session_clear(); ret=CTAP2_ERR_KEEPALIVE_CANCEL;
    }
    if (ret) { out[0]=(uint8_t)(ret<0 ? -ret : ret); return 1; }
    if ((size_t)apdu.rlen+1>cap) { out[0]=CTAP2_ERR_PROCESSING; return 1; }
    out[0]=0; memcpy(out+1,apdu.rdata,apdu.rlen); return (size_t)apdu.rlen+1;
}

size_t fv_fido_engine_command(const uint8_t *req,size_t n,uint8_t *out,size_t cap) {
    return fv_fido_engine_command_channel(1u, req, n, out, cap);
}

/* Local management does not mint host UV tokens or alter RP verification.
 * The caller serializes all engine access; the host is blocked for this view. */
static void local_text(char output[256], const uint8_t *data, size_t size) {
    memset(output, 0, 256);
    if (!data) return;
    if (size > 255) size = 255;
    for (size_t i = 0; i < size; ++i)
        output[i] = data[i] >= 32 && data[i] <= 126 ? (char)data[i] : '?';
}
static bool local_read(uint16_t *index, uint16_t *count, fv_passkey_t *entry) {
    memset(entry, 0, sizeof(*entry));
    *count = 0;
    for (unsigned i = 0; i < MAX_RESIDENT_CREDENTIALS; ++i)
        if (file_has_data(file_search(fido_credential_fid(i)))) ++*count;
    if (!*count) { *index = 0; return !failed; }
    if (*index >= *count) *index = (uint16_t)(*count - 1u);
    unsigned position = 0;
    for (unsigned i = 0; i < MAX_RESIDENT_CREDENTIALS; ++i) {
        file_t *ef = file_search(fido_credential_fid(i));
        if (!file_has_data(ef) || position++ != *index) continue;
        uint8_t hash[32];
        Credential cred = {0};
        bool ok = credential_resident_rp_id_hash(ef, hash) == PICOKEYS_OK &&
            credential_load_resident(ef, hash, &cred) == 0;
        if (ok) {
            local_text(entry->site, (const uint8_t *)cred.rpId.data, cred.rpId.len);
            if (cred.userName.len) local_text(entry->account, (const uint8_t *)cred.userName.data, cred.userName.len);
            else if (cred.userDisplayName.len) local_text(entry->account, (const uint8_t *)cred.userDisplayName.data, cred.userDisplayName.len);
            else {
                /* User handles are binary; show hex rather than interpreting them. */
                const char hex[] = "0123456789abcdef";
                memcpy(entry->account, "User ", 5);
                size_t n = cred.userId.len < 64 ? cred.userId.len : 64;
                for (size_t j=0; j<n; ++j) {
                    entry->account[5+2*j] = hex[cred.userId.data[j] >> 4];
                    entry->account[6+2*j] = hex[cred.userId.data[j] & 15];
                }
            }
            if (cred.residentId.present && cred.residentId.len == sizeof(entry->id))
                memcpy(entry->id, cred.residentId.data, sizeof(entry->id));
            else ok = credential_derive_resident(cred.id.data, cred.id.len, entry->id) == 0;
        }
        credential_free(&cred);
        return ok && !failed;
    }
    return false;
}
bool fv_fido_engine_manage(fv_passkey_action_t action, uint16_t *index,
    uint16_t *count, fv_passkey_t *entry) {
    if (!opened || failed || !index || !count || !entry ||
        !platform.local_authorized || !platform.local_authorized(platform.context)) return false;
    if (action == FV_PASSKEY_BEGIN) {
        local_management = true;
        reset_gna_state(); fv_pico_cred_session_clear();
        return local_read(index, count, entry);
    }
    if (!local_management) return false;
    if (action == FV_PASSKEY_END) {
        local_management = false;
        memset(entry, 0, sizeof(*entry)); *index = *count = 0;
        return true;
    }
    if (action == FV_PASSKEY_READ) return local_read(index, count, entry);
    if (action != FV_PASSKEY_DELETE) return false;
    for (unsigned i = 0; i < MAX_RESIDENT_CREDENTIALS; ++i) {
        file_t *ef = file_search(fido_credential_fid(i));
        if (!file_has_data(ef) || !credential_resident_matches_id(ef, entry->id, sizeof(entry->id))) continue;
        uint8_t hash[32];
        if (credential_resident_rp_id_hash(ef, hash) != PICOKEYS_OK) return false;
        bool legacy = !resident_container_is_marker(ef);
        staging = true;
        bool ok = credential_resident_delete(ef) == PICOKEYS_OK;
        if (ok && legacy) {
            int result = credential_rp_legacy_decrement(hash);
            ok = result == PICOKEYS_OK || result == PICOKEYS_ERR_FILE_NOT_FOUND;
        }
        if (ok) dev_state_update(DEV_STATE_CRED_STATE);
        staging = false;
        if (!ok) { failed = true; return false; }
        if (!low_flash_commit_sync(0)) return false;
        return local_read(index, count, entry);
    }
    return false;
}

bool fv_fido_engine_uv_policy(bool write,uint8_t *mode){
    file_view_t fv_view __attribute__((cleanup(file_view_clear))) = {0};
    if(!opened || failed || !mode || !platform.local_authorized || !platform.local_authorized(platform.context))return false;
    file_t *f=file_search(EF_FV_UV_POLICY);if(!f)return false;
    if(!write){
        if(!file_has_data(f)){*mode=0;return true;}
        if(file_get_size(f)!=2)return false;
        const uint8_t *p=file_view_data(&fv_view, f);if(!p || p[0]!=1 || p[1]>1)return false;
        *mode=p[1];return true;
    }
    if(*mode>1)return false;
    uint8_t record[2]={1,*mode};staging=true;
    bool ok=file_put_data(f,CONST_BYTE_ARRAY(record,sizeof(record)))==PICOKEYS_OK;
    staging=false;
    if(!ok || !low_flash_commit_sync(0)){failed=true;return false;}
    fv_pico_pin_session_clear();fv_pico_cred_session_clear();reset_gna_state();
    return !failed;
}

uint8_t *fv_pico_token_data(const file_t *file,bool persistent){
    uint8_t *p=uv_tokens[persistent?1:0];
    if(file_get_size(file)!=32 || file_read_at(file,0,BYTE_ARRAY(p,32))!=PICOKEYS_OK){failed=true;memset(p,0,32);}return p;
}
bool fv_pico_storage_reset(void){
    if(!platform.storage_reset)return false;
    uint8_t policy=0;
    file_t *f=file_search(EF_FV_UV_POLICY);
    if(file_has_data(f)){uint8_t p[2];if(file_get_size(f)!=2 || file_read_at(f,0,BYTE_ARRAY(p,2)) || p[0]!=1 || p[1]>1){failed=true;return false;}policy=p[1];}
    if(!platform.storage_reset(platform.storage_context,policy)){failed=true;return false;}
    fv_pico_pin_session_clear();fv_pico_cred_session_clear();reset_gna_state();fv_pico_credential_index_clear();
    memset(&paut,0,sizeof(paut));memset(&ppaut,0,sizeof(ppaut));
    mbedtls_platform_zeroize(uv_tokens,sizeof(uv_tokens));mbedtls_platform_zeroize(keydev_dec,sizeof(keydev_dec));
    has_keydev_dec=false;keydev_unlocked=false;dirty=false;return true;
}
bool fv_pico_has_storage(void){return platform.storage_reset!=NULL;}
