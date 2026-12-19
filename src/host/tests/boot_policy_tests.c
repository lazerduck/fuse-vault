#include "boot_policy.h"
#include <assert.h>
int main(void) {
    for (unsigned flags = 0; flags < 256; ++flags) {
        assert(fv_boot_policy_ok(flags, 0) == ((flags & 1) && (flags & 4)));
        for (unsigned i = 0; i < 32; ++i)
            assert(!fv_boot_policy_ok(flags, UINT32_C(1) << i));
    }
}
