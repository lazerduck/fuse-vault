#ifndef FV_DEVICE_UI_ADAPTER_H
#define FV_DEVICE_UI_ADAPTER_H
#include "device_ui.h"
#include <stdatomic.h>
extern atomic_bool fv_ui_maintenance;
void fv_device_ui_init(void);
void fv_device_ui_boot_refused(void);
void fv_device_ui_wake(void);
void fv_device_ui_format_progress(void *,uint64_t,uint64_t);
void fv_device_ui_poll(void);
void fv_device_ui_refresh(void);
void fv_device_ui_media_changed(bool unlocked);
void fv_device_ui_disconnect(void);
/* Core 0 only: host requests cannot replace a local credential/settings flow. */
bool fv_device_ui_fido_available(void);
#if FV_USB_DEBUG_CDC
bool fv_device_ui_command(const char *,char *,size_t);
#endif
void fv_device_ui_execute(const fv_ui_job *,fv_ui_result *);
#endif
