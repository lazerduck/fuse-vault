#include "bringup.h"
#include "tusb.h"
#if FV_USB_FIDO
#include "fido_adapter.h"
#include "fuse_vault/fido_hid_descriptor.h"
#endif
#include "pico/unique_id.h"
#include "pico/stdlib.h"
#if FV_DEBUG_BOOT_TRACE
#include "pico/bootrom.h"
#include "boot/picoboot_constants.h"
#endif
#if FV_DEVICE_UI
#include "device_ui_adapter.h"
#endif
#include <stdio.h>
#include <string.h>
#include <inttypes.h>
static const tusb_desc_device_t device={
    .bLength=sizeof(tusb_desc_device_t),.bDescriptorType=TUSB_DESC_DEVICE,.bcdUSB=0x0200,
#if FV_USB_DEBUG_CDC
    .bDeviceClass=TUSB_CLASS_MISC,.bDeviceSubClass=MISC_SUBCLASS_COMMON,.bDeviceProtocol=MISC_PROTOCOL_IAD,
#if FV_ACCOUNT_BENCH
    .idProduct=0x4026,
#else
    .idProduct=0x4022,
#endif
#else
    /* Each product interface identifies its own class. */
    .idProduct=FV_LOCAL_ACCOUNTS?0x4025:FV_USB_FIDO?0x4023:0x4024,
#endif
    .bMaxPacketSize0=64,.idVendor=0xcafe,.bcdDevice=FV_USB_FIDO?0x0300:FV_USB_MSC?0x0200:0x0100,
    .iManufacturer=1,.iProduct=2,.iSerialNumber=3,.bNumConfigurations=1};
enum {
#if FV_USB_DEBUG_CDC
    ITF_CDC_CONTROL, ITF_CDC_DATA,
#endif
#if FV_USB_MSC
    ITF_MSC,
#endif
#if FV_USB_FIDO
    ITF_FIDO,
#endif
#if FV_LOCAL_ACCOUNTS
    ITF_KEYBOARD,
#endif
    ITF_COUNT
};
enum { CONFIG_BYTES = TUD_CONFIG_DESC_LEN + FV_USB_DEBUG_CDC * TUD_CDC_DESC_LEN +
                      FV_USB_MSC * TUD_MSC_DESC_LEN + FV_USB_FIDO * TUD_HID_INOUT_DESC_LEN +
                      FV_LOCAL_ACCOUNTS * TUD_HID_DESC_LEN };
#if FV_LOCAL_ACCOUNTS
#if FV_ACCOUNT_BENCH
/* Capture the same eight-byte IN reports on hidraw without creating an
 * input keyboard. Never allow a CDC-controlled image to type on a host. */
static const uint8_t keyboard_report[] = {
    0x06,0x31,0xff, 0x09,0x01, 0xa1,0x01, 0x09,0x02, 0x15,0x00,
    0x26,0xff,0x00, 0x75,0x08, 0x95,0x08, 0x81,0x02, 0xc0
};
#else
static const uint8_t keyboard_report[] = {TUD_HID_REPORT_DESC_KEYBOARD()};
#endif
const uint8_t *fv_keyboard_descriptor(void) { return keyboard_report; }
#endif
static const uint8_t configuration[]={
    TUD_CONFIG_DESCRIPTOR(1,ITF_COUNT,0,CONFIG_BYTES,0,100),
#if FV_USB_DEBUG_CDC
    TUD_CDC_DESCRIPTOR(ITF_CDC_CONTROL,0,0x81,8,0x02,0x82,64),
#endif
#if FV_USB_MSC
    TUD_MSC_DESCRIPTOR(ITF_MSC,0,0x03,0x83,64),
#endif
#if FV_USB_FIDO
    TUD_HID_INOUT_DESCRIPTOR(ITF_FIDO,0,HID_ITF_PROTOCOL_NONE,sizeof(fv_fido_hid_report_descriptor),0x04,0x84,64,5),
#endif
#if FV_LOCAL_ACCOUNTS
    TUD_HID_DESCRIPTOR(ITF_KEYBOARD,0,HID_ITF_PROTOCOL_NONE,sizeof(keyboard_report),0x85,8,5),
#endif
};
_Static_assert(sizeof(configuration)==CONFIG_BYTES,"USB configuration descriptor length mismatch");
const uint8_t *tud_descriptor_device_cb(void){return (const uint8_t *)&device;}
const uint8_t *tud_descriptor_configuration_cb(uint8_t i){(void)i;return configuration;}
const uint16_t *tud_descriptor_string_cb(uint8_t index,uint16_t language) {
    (void)language; static uint16_t result[33]; char serial[2*PICO_UNIQUE_BOARD_ID_SIZE_BYTES+1];
    const char *text;
    if(!index){result[0]=0x0304;result[1]=0x0409;return result;}
    if(index==1)text="Fuse Vault";
#if FV_ACCOUNT_BENCH
    else if(index==2)text="Fuse Vault RAM TEST";
#else
    else if(index==2)text=FV_USB_DEBUG_CDC?"Fuse Vault SECURITY DEBUG":"Fuse Vault";
#endif
    else if(index==3){pico_get_unique_board_id_string(serial,sizeof(serial));text=serial;}
    else return NULL;
    size_t n=strlen(text);if(n>32)n=32;
    for(size_t i=0;i<n;i++)result[i+1]=(uint8_t)text[i];
    result[0]=(uint16_t)(0x0300|((n+1)*2));return result;
}
#if FV_USB_DEBUG_CDC
/* One bounded ASCII request / JSON line response at a time. Core0 owns USB;
 * core1 owns all crypto, TRNG, SD and OTP work. No logs interleave replies. */
char reply[FV_REPLY_BYTES];
void security_usb_poll(void) {
    static fv_command command;
    static size_t used,sent,total;
    static bool busy,sending,discard,was_connected,poisoned;
    bool connected=tud_cdc_connected();
    if(!connected && was_connected) {
        used=0;sending=false;poisoned=false;discard=busy;
        tud_cdc_read_flush();tud_cdc_write_clear();
    }
    was_connected=connected;
    if(busy) {
        uint32_t n;
        if(!queue_try_remove(&responses,&n))return;
        busy=false;
#if FV_DEVICE_UI
        if(!strncmp(command.text,"UNLOCK ",7) || !strcmp(command.text,"LOCK"))fv_device_ui_refresh();
#if FV_ACCOUNT_BENCH
        if(!strncmp(command.text,"FIXTURE ",8)){
            atomic_store(&fv_ui_maintenance,false);
            fv_device_ui_refresh();
        }
#endif
#endif
#if FV_USB_MSC
        if(!strcmp(command.text,"LOCK"))fv_usb_storage_clear_transport();
#endif
        if(connected && !discard){total=n;sent=0;sending=true;}
        discard=false;
    }
    if(!connected || poisoned)return;
    if(sending) {
        sent+=tud_cdc_write(reply+sent,total-sent);tud_cdc_write_flush();
        if(sent==total)sending=false;
        return;
    }
    while(tud_cdc_available()) {
        char ch;
        if(tud_cdc_read(&ch,1)!=1)return;
        if(ch=='\n') {
            command.text[used]=0;
#if FV_DEVICE_UI
            if(fv_device_ui_command(command.text,reply,FV_REPLY_BYTES)){
                total=strlen(reply);sent=0;sending=true;used=0;return;
            }
            if(atomic_load(&fv_ui_maintenance)
#if FV_USB_FIDO
                || fv_fido_busy()
#endif
            ){
                total=(size_t)snprintf(reply,FV_REPLY_BYTES,"{\"command\":\"error\",\"ok\":false,\"error\":\"device UI busy\"}\n");
                sent=0;sending=true;used=0;return;
            }
#endif
#if FV_DEBUG_STARTUP
            /* Handled on core0 without touching authority or worker-owned state.
             * No worker request is outstanding here (busy was checked above). */
            bool boot=!strcmp(command.text,"BOOT"),start=!strcmp(command.text,"START");
#if FV_DEBUG_BOOT_TRACE
            /* No worker or authority operation may be in progress on this path. */
            if(!strcmp(command.text,"REBOOT") && !startup_stage && !startup_requested) {
                int r=rom_reboot(REBOOT2_FLAG_REBOOT_TYPE_NORMAL,100,(uint32_t)-2,0);
                total=(size_t)snprintf(reply,FV_REPLY_BYTES,"{\"command\":\"boot\",\"ok\":%s,\"reboot_result\":%d}\n",r?"false":"true",r);
                sent=0;sending=true;used=0;return;
            }
#endif
            if(boot || start || startup_stage!=14) {
                if(start)startup_requested=true;
                int n=snprintf(reply,FV_REPLY_BYTES,
                    "{\"command\":\"boot\",\"ok\":%s,\"stage\":%u,\"start_requested\":%s,"
                    "\"sense_a\":%u,\"sense_c\":%u,\"sense_a_duplicate\":%u,\"sense_c_duplicate\":%u}\n",
                    (boot||start)?"true":"false",(unsigned)startup_stage,startup_requested?"true":"false",
                    (unsigned)gpio_get(2),(unsigned)gpio_get(3),(unsigned)gpio_get(16),(unsigned)gpio_get(17));
#if FV_DEBUG_BOOT_TRACE
                extern uint32_t boot_trace_previous[4];
                n-=2; /* Replace closing brace/newline with trace fields. */
                n+=snprintf(reply+n,FV_REPLY_BYTES-(size_t)n,
                    ",\"previous_trace_valid\":%s,\"previous_trace_stage\":%u}\n",
                    boot_trace_previous[0]==0x46564254?"true":"false",(unsigned)boot_trace_previous[1]);
#endif
                total=(size_t)n;sent=0;sending=true;used=0;return;
            }
#endif
            if(queue_try_add(&commands,&command)){
#if FV_ACCOUNT_BENCH
                /* As with a normal vault create, keep MSC discovery responsive
                 * while the worker is busy creating the two temporary vaults. */
                if(!strncmp(command.text,"FIXTURE ",8))atomic_store(&fv_ui_maintenance,true);
#endif
                busy=true;used=0;
            }
            return;
        }
        if(ch<' ' || ch>'~' || used>=sizeof(command.text)-1){poisoned=true;return;}
        command.text[used++]=ch;
    }
}
#endif
