#include "account_keyboard.h"
#include "usb_storage.h"
#include "tusb.h"
#include <string.h>

/* Keyboard is HID instance 1. No boot protocol, consumer controls, macros,
 * Enter or Tab. Only an approved, printable field can supply a key press. */
static bool keycode(char ch, bool uk, uint8_t *modifier, uint8_t *key) {
    static const char unshifted[] = "1234567890-=[]\\;'.,/\x60";
    static const char shifted[]   = "!@#$%^&*()_+{}|:\"<>?~";
    static const uint8_t codes[] = {30,31,32,33,34,35,36,37,38,39,45,46,47,48,49,51,52,54,55,56,53};
    _Static_assert(sizeof(unshifted) == sizeof(shifted) && sizeof(shifted) == sizeof(codes)+1,
                   "keyboard mapping");
    if (ch < 32 || ch > 126) return false;
    *modifier = 0;
    if (ch >= 'a' && ch <= 'z') *key = (uint8_t)(4 + ch - 'a');
    else if (ch >= 'A' && ch <= 'Z') {
        *modifier = 2;
        *key = (uint8_t)(4 + ch - 'A');
    } else if (ch == ' ') *key = 44;
    else if (uk && (ch == '\\' || ch == '|' || ch == '#' || ch == '~' || ch == '@' || ch == '"')) {
        *modifier = ch == '\\' || ch == '#' ? 0 : 2;
        *key = ch == '\\' || ch == '|' ? 100 : ch == '#' || ch == '~' ? 50 : ch == '@' ? 52 : 31;
    } else {
        const char *p = strchr(unshifted, ch);
        if (p) *key = codes[p-unshifted];
        else {
            p = strchr(shifted, ch);
            if (!p) return false;
            *modifier = 2;
            *key = codes[p-shifted];
        }
    }
    return true;
}

static bool authorized(const fv_ui *u) {
    return u->accounts_enabled && u->screen == UI_ACCOUNTS && u->accounts.page == UI_AC_TYPING &&
           u->device.unlocked && u->device.mode == FV_ACCESS_ACCOUNTS &&
           u->device.generation == fv_usb_session_generation() && !fv_usb_session_invalidated();
}

void fv_account_keyboard_poll(fv_ui *u, uint32_t now) {
    /* Never retain the field, a pointer to it, or a key code across polls.
     * Cancellation leaves at most an all-keys-up report to send. */
    static bool release, active;
    static unsigned position;
    static uint32_t started, generation;
    uint8_t keys[6] = {0}, modifier = 0;
    if (!authorized(u) || (active && (generation != u->device.generation || now - started >= 5000))) {
        active = false;
        fv_ui_typing_done(u, false);
    }
    if (release) {
        if (tud_hid_n_ready(1) && tud_hid_n_keyboard_report(1, 0, 0, keys)) release = false;
        return;
    }
    if (!authorized(u)) return;
    const char *field = u->accounts.login ? u->accounts.card.login : u->accounts.card.value;
    if (!active) {
        size_t max = u->accounts.login ? FV_LOGIN_MAX : FV_VALUE_MAX;
        const char *end = memchr(field, 0, max+1);
        if (!end || end == field) { fv_ui_typing_done(u, false); return; }
        for (const char *p = field; p < end; ++p) {
            if (*p < 32 || *p > 126) { fv_ui_typing_done(u, false); return; }
        }
        generation = u->device.generation;
        started = now;
        position = 0;
        active = true;
    }
    if (!tud_hid_n_ready(1)) return;
    if (!field[position]) {
        active = false;
        fv_ui_typing_done(u, true);
        return;
    }
    if (!keycode(field[position], u->accounts.uk, &modifier, &keys[0])) {
        active = false;
        fv_ui_typing_done(u, false);
        return;
    }
    if (authorized(u) && tud_hid_n_keyboard_report(1, 0, modifier, keys)) {
        release = true;
        ++position;
    }
    fv_ui_wipe(keys, sizeof(keys));
}
