#ifndef FV_USB_STORAGE_H
#define FV_USB_STORAGE_H
#include <stdbool.h>
#include <stdint.h>
#include "fuse_vault/access_mode.h"
#ifndef FV_USB_IO_BYTES
#define FV_USB_IO_BYTES 32768u
#endif
/* Only the worker owns the vault. One worker batch overlaps the USB buffer. */
typedef enum {FV_USB_NONE, FV_USB_STATUS, FV_USB_READ, FV_USB_WRITE, FV_USB_LOCK, FV_USB_SYNC} fv_usb_op;
/* A nonzero medium selects only the temporary backup RAM disk. Authorization
 * to access the encrypted file vault is unchanged throughout a transfer. */
typedef struct {fv_usb_op op; uint32_t lba,count,generation; uint8_t *data; uint32_t medium;} fv_usb_request;
typedef struct {
    int result;
    uint32_t blocks,generation;
    bool unlocked;
    fv_access_mode mode;
    uint32_t medium;
    bool temporary_writable;
} fv_usb_response;
static inline bool fv_usb_readable(fv_usb_response r) {
    return r.medium ? r.mode==FV_ACCESS_ACCOUNTS : fv_access_files(r.mode);
}
static inline bool fv_usb_writable(fv_usb_response r) {
    return r.medium ? r.mode==FV_ACCESS_ACCOUNTS && r.temporary_writable : fv_access_writable(r.mode);
}
fv_usb_response fv_usb_rpc(fv_usb_request request);
bool fv_usb_async_submit(fv_usb_request request);
bool fv_usb_async_take(fv_usb_response *response);
void fv_usb_async_wait(void);
/* Called by the local TinyUSB command-boundary extension before READ/WRITE10. */
bool fv_usb_storage_begin(uint8_t lun,bool write,uint32_t lba,uint32_t bytes,uint16_t block_size);
/* Core 0 releases the payload before TinyUSB reuses the endpoint for BOT. */
void fv_usb_storage_release_payload(void);
void fv_usb_storage_execute(const fv_usb_request *,fv_usb_response *);
void fv_usb_storage_poll(void);
void fv_usb_storage_clear_transport(void);
/* Core 0 invalidates cached permission snapshots during session transitions. */
void fv_usb_forget_status(void);
/* ISR-safe pending bus invalidation, also checked after worker authentication. */
bool fv_usb_session_invalidated(void);
/* Worker publishes revocation before clearing keys; core 0 rejects snapshots
 * from an earlier authorization lifetime, including already completed reads. */
void fv_usb_publish_generation(uint32_t generation);
uint32_t fv_usb_session_generation(void);
/* Core 0 only: successful MSC payload bytes since the previous sample. */
void fv_usb_storage_take_activity(uint32_t *read_bytes,uint32_t *write_bytes);
#endif
