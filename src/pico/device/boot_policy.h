#ifndef FV_BOOT_POLICY_H
#define FV_BOOT_POLICY_H
#include <stdbool.h>
#include <stdint.h>
/* RP2350 OTP_CRITICAL bits. The board build checks the constants against
 * the SDK. Only the ROM enforces signatures. This is an additional check
 * against accidentally enrolling a development board with a pilot build. */
void fv_require_secure_boot(void);
#define FV_REQUIRED_BOOT_FLAGS 0x05u
static inline bool fv_boot_policy_ok(uint32_t critical, uint32_t debugen) {
    return (critical & FV_REQUIRED_BOOT_FLAGS) == FV_REQUIRED_BOOT_FLAGS && !debugen;
}
#endif
