#ifndef FV_SECURITY_BRINGUP_H
#define FV_SECURITY_BRINGUP_H
#include "pico/util/queue.h"
#if FV_USB_DEBUG_CDC
#define FV_COMMAND_BYTES 96u
#if FV_DEBUG_SCREEN
#define FV_REPLY_BYTES 26624u /* RGB332 frame as hex plus JSON metadata. */
#else
#define FV_REPLY_BYTES 24576u
#endif
#endif
#if FV_USB_MSC
#include "usb_storage.h"
#endif
#if FV_DEVICE_UI
#include "device_ui.h"
extern queue_t ui_responses;
#endif
typedef struct {
#if FV_DEVICE_UI
    fv_ui_job *ui; /* Single in-flight mailbox; queue never retains credential bytes. */
#endif
#if FV_USB_FIDO
    bool fido;
#endif
#if FV_USB_DEBUG_CDC
    char text[FV_COMMAND_BYTES]; /* Development protocol only. */
#endif
#if FV_USB_MSC
    fv_usb_request storage;
#endif
} fv_command;
#if FV_USB_MSC
extern queue_t storage_responses;
#endif
extern queue_t commands;
#if FV_USB_DEBUG_CDC
extern queue_t responses;
extern char reply[FV_REPLY_BYTES];
void security_usb_poll(void);
#endif
#if FV_DEBUG_STARTUP
extern volatile uint32_t startup_stage;
extern volatile bool startup_requested;
#endif
void security_worker(void);
#if FV_DEBUG_BOOT_TRACE
void boot_trace_mark(uint32_t stage);
void boot_trace_poll(void);
#else
static inline void boot_trace_mark(uint32_t stage){(void)stage;}
static inline void boot_trace_poll(void){}
#endif
#endif
