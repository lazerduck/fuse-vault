#include "boot_policy.h"
#include "hardware/structs/otp.h"
#include "hardware/regs/otp.h"
#include "device_ui_adapter.h"
#include "pico/stdlib.h"

_Static_assert(FV_REQUIRED_BOOT_FLAGS ==
    (OTP_CRITICAL_SECURE_BOOT_ENABLE_BITS | OTP_CRITICAL_DEBUG_DISABLE_BITS), "RP2350 boot flags");

/* Called before USB, worker startup, enrollment handling or SD access. This
 * build does not provision the boot key or program any boot/debug flags. */
void fv_require_secure_boot(void) {
    if (!fv_boot_policy_ok(otp_hw->critical, otp_hw->debugen)) {
        fv_device_ui_boot_refused();
        for (;;) tight_loop_contents();
    }
}
