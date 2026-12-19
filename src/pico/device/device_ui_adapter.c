#include "bringup.h"
#if FV_USB_FIDO
#include "fido_adapter.h"
#endif
#include "device_ui_adapter.h"
#if FV_LOCAL_ACCOUNTS
#include "account_keyboard.h"
#endif
#include "session_timeout.h"
#include "fuse_vault/pico_buttons.h"
#if FV_TFT_DISPLAY
#include "fuse_vault/tft_display.h"
#endif
#if FV_DEBUG_SCREEN
#include "ram_debug.h"
#include "startup.h"
#endif
#if FV_ACCOUNT_BENCH
#include "drawing.h"
#endif
#include "pico/stdlib.h"
#include <stdio.h>
#include <string.h>
static fv_ui ui;
#if FV_REQUIRE_SECURE_BOOT
#include "drawing.h"
void fv_device_ui_boot_refused(void) {
    fv_tft_init();
    fv_tft_set_sleep(UINT16_MAX, false);
    ui_draw_header(&ui, "STARTUP REFUSED", NULL);
    ui_draw_text_at(&ui, 4, 21, "BOOT POLICY NOT MET", 1, UI_COLOUR_WARNING);
    ui_draw_text_at(&ui, 4, 35, "VAULT REMAINS LOCKED", 1, UI_COLOUR_TEXT);
    ui_draw_footer(&ui, "DISCONNECT DEVICE", NULL);
    for (;;) fv_tft_poll(ui.framebuffer);
}
#endif
static fv_ui_job mailbox;
atomic_bool fv_ui_maintenance;
static atomic_bool disconnected;
static bool refresh;
static uint64_t startup_until;
static atomic_uint format_done, format_total;
static atomic_uint format_started_ms;
static uint64_t format_redraw;
void fv_device_ui_wake(void) {
#if FV_TFT_DISPLAY
    (void)fv_tft_activity();
#endif
}
void fv_device_ui_format_progress(void *context, uint64_t done, uint64_t total) {
    (void)context;
    if (!done)
        atomic_store(&format_started_ms, (unsigned)(time_us_64() / 1000));
    atomic_store(&format_done, (unsigned)done);
    atomic_store(&format_total, (unsigned)total);
}
void fv_device_ui_disconnect(void) {
    atomic_store(&disconnected, true);
}
void fv_device_ui_refresh(void) {
    refresh = true;
}
void fv_device_ui_media_changed(bool unlocked) {
    if (ui.device.unlocked != unlocked)
        refresh = true;
}
bool fv_device_ui_fido_available(void) {
    return !atomic_load(&disconnected) && !ui.pending && !ui.fido_modal &&
           !atomic_load(&fv_ui_maintenance) &&
           (ui.screen == UI_HOME || ui.screen == UI_DASHBOARD);
}
void fv_device_ui_init(void) {
    fv_ui_init(&ui);
    ui.fido_enabled = FV_USB_FIDO;
#if FV_LOCAL_ACCOUNTS
    ui.accounts_enabled = true;
#endif
#if FV_TFT_DISPLAY
    fv_tft_init();
    fv_tft_show_startup();
    startup_until = time_us_64() + 500000;
#endif
    fv_pico_buttons_init();
}
void fv_device_ui_poll(void) {
    if (atomic_exchange(&disconnected, false)) {
        if (!ui.fido_modal)
            fv_ui_cancel(&ui);
        refresh = true;
    }
#if FV_USB_FIDO
    fv_fido_ui_poll(&ui);
#endif
    fv_ui_result r;
    if (queue_try_remove(&ui_responses, &r)) {
        if (r.account && (r.generation != fv_usb_session_generation() || fv_usb_session_invalidated() ||
                          atomic_load(&disconnected) || refresh)) {
            fv_ui_wipe(r.account, sizeof(*r.account));
            r.account = NULL;
            r.result = -5;
        }
        if (!r.unlocked)
            fv_usb_storage_clear_transport();
        fv_ui_complete(&ui, r);
        atomic_store(&fv_ui_maintenance, false);
    }
    if (refresh && !ui.fido_modal
#if FV_USB_FIDO
        && !fv_fido_busy()
#endif
        && ui.screen != UI_WAIT) {
        fv_ui_cancel(&ui);
        refresh = false;
    }
    bool repeat_wheels = (ui.screen == UI_SECRET || ui.screen == UI_CONFIRM) &&
                         ui.job.profile == 3 && !ui.fido_done;
    fv_ui_key key = fv_pico_buttons_poll(ui.fido_generation, repeat_wheels);
#if FV_DEBUG_BUTTONS || FV_ACCOUNT_BENCH
    key = 0; /* No local credentials on remotely controlled RAM fixtures. */
#endif
    /* Only physical button events renew idle time; host discovery does not. */
    if (key) {
        fv_session_timeout_local_activity(fv_usb_session_generation());
        bool deliver = time_us_64() >= startup_until;
#if FV_TFT_DISPLAY
        if (fv_tft_activity())
            deliver = false; /* A dark-screen press only wakes the display. */
#endif
        if (deliver)
            fv_ui_keypress(&ui, key);
        else
            fv_pico_buttons_stop_repeat();
    }
    if (ui.screen == UI_WAIT && ui.job.op == UI_CREATE) {
        unsigned total = atomic_load(&format_total);
        uint64_t now = time_us_64();
        if (total && (!format_redraw || now - format_redraw >= 250000)) {
            ui.format_total = total;
            ui.format_done = atomic_load(&format_done);
            ui.format_milliseconds = (uint32_t)(now / 1000) - atomic_load(&format_started_ms);
            fv_ui_render(&ui);
            format_redraw = now;
        }
    }
    fv_ui_animate(&ui, (uint32_t)(time_us_64() / 1000));
    fv_ui_countdown(&ui, fv_session_timeout_remaining());
#if FV_LOCAL_ACCOUNTS
    fv_account_keyboard_poll(&ui, (uint32_t)(time_us_64()/1000));
#endif
    /* USB callbacks and UI polling run on core 0; no cross-core counters. */
    static uint64_t activity_sample;
    uint64_t activity_now = time_us_64();
    if (activity_now - activity_sample >= 500000) {
        uint32_t reads, writes;
        fv_usb_storage_take_activity(&reads, &writes);
        uint64_t elapsed = activity_now - activity_sample;
        activity_sample = activity_now;
        fv_ui_activity(&ui, reads, writes, elapsed);
    }
    if (ui.pending
#if FV_USB_FIDO
        && !fv_fido_busy()
#endif
    ) {
        atomic_store(&format_done, 0);
        atomic_store(&format_total, 0);
        format_redraw = 0;
        fv_command c = {0};
        mailbox = ui.job;
        c.ui = &mailbox;
        if (ui.job.op != UI_STATUS || ui.device.mode == FV_ACCESS_ACCOUNTS)
            fv_usb_storage_clear_transport();
        atomic_store(&fv_ui_maintenance, true);
        if (queue_try_add(&commands, &c)) {
            ui.pending = false;
            fv_ui_wipe(&ui.job.account, sizeof(ui.job.account));
            fv_ui_wipe(ui.job.secret, sizeof(ui.job.secret));
            ui.job.length = 0;
            fv_ui_wipe(ui.job.current, 64);
            ui.job.current_length = 0;
            fv_ui_wipe(&ui.entry, sizeof(ui.entry));
        } else
            fv_ui_wipe(&mailbox, sizeof(mailbox));
        fv_ui_wipe(&c, sizeof(c));
    }
#if FV_TFT_DISPLAY
    /* Apply display policy after consuming any dark-screen key. Keeping the
     * screen lit cannot renew or authorize the worker-owned vault session. */
    fv_tft_set_sleep(ui.device.screen_sleep_seconds,
                     ui.device.unlocked && !fv_usb_session_invalidated());
#if FV_ACCOUNT_BENCH
    if (ui.screen == UI_HOME && !ui.flipped) {
        for (unsigned y=0; y<11; ++y) memset(ui.framebuffer+y*160,0,100);
        ui_draw_text_at(&ui,4,2,"RAM TEST ONLY",1,UI_COLOUR_WARNING);
    }
#endif
    fv_tft_poll(ui.framebuffer);
#endif
}
#if FV_USB_DEBUG_CDC
bool fv_device_ui_command(const char *command, char *out, size_t size) {
#if FV_ACCOUNT_BENCH
    if (!strcmp(command,"RAMUI")) {
        const fv_account_reply *c = &ui.accounts.card;
        snprintf(out,size,"{\"ok\":true,\"command\":\"ram_ui\",\"page\":%u,\"phase\":%u,\"status\":%u,"
                 "\"count\":%u,\"index\":%u,\"digits\":%u,\"uk\":%u,\"value_length\":%u,"
                 "\"initialized\":%u,\"error\":%d}\n",
                 (unsigned)ui.accounts.page,(unsigned)c->phase,(unsigned)c->status,
                 c->count,c->index,c->digits,ui.keyboard_uk,(unsigned)strlen(c->value),
                 ui.device.accounts_initialized,ui.error);
        return true;
    }
#endif
#if FV_DEBUG_BUTTONS
    if (!strcmp(command, "BUTTONS")) {
        fv_button_diagnostics d = fv_pico_buttons_diagnostics();
        snprintf(out, size,
                 "{\"command\":\"buttons\",\"ok\":true,\"schema\":1,"
                 "\"diagnostic_only\":true,\"raw_pressed\":%u,\"stable_pressed\":%u,"
                 "\"presses\":[%lu,%lu,%lu,%lu,%lu,%lu]}\n",
                 d.raw_pressed, d.stable_pressed,
                 (unsigned long)d.presses[0], (unsigned long)d.presses[1],
                 (unsigned long)d.presses[2], (unsigned long)d.presses[3],
                 (unsigned long)d.presses[4], (unsigned long)d.presses[5]);
        return true;
    }
#endif
#if FV_DEBUG_SCREEN
    if (!strcmp(command, "UISTATE")) {
        /* Lightweight bench polling, including while the worker owns a FIDO
         * request. Never serialize the credential, key history or framebuffer. */
        const char *label = ui.fido_modal ? ui.fido_label : "";
        if (label[strspn(label, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.- ")])
            label = ""; /* Other printable RP names may include JSON metacharacters. */
        bool worker_busy = ui.pending || atomic_load(&fv_ui_maintenance);
        bool registration_saving = false;
#if FV_USB_FIDO
        worker_busy |= fv_fido_busy();
        registration_saving = fv_fido_registration_saving();
#endif
        /* The worker publishes these counts only from the SD formatter.
         * Finished bitmap writes are followed by separate creation steps. */
        bool formatting = ui.screen == UI_WAIT && ui.job.op == UI_CREATE && !ui.pending &&
                          atomic_load(&format_done) < atomic_load(&format_total);
        char setup[192] = "null";
        if (ui.flow == UI_FLOW_SETUP && !ui.fido_modal && (ui.device.status == 0 || ui.device.status == 1) &&
            (ui.screen == UI_METHOD || ui.screen == UI_SECRET || ui.screen == UI_CONFIRM ||
             ui.screen == UI_STACK || ui.screen == UI_OPTIONS || ui.screen == UI_REVIEW)) {
            snprintf(setup, sizeof(setup),
                "{\"profile\":%u,\"layers\":%u,\"algorithms\":[%u,%u,%u,%u],\"attempts\":%u,"
                "\"action\":%u,\"auto_lock_seconds\":%u,\"screen_sleep_seconds\":%u}",
                (unsigned)ui.job.profile, (unsigned)ui.job.count, (unsigned)ui.job.algorithms[0],
                (unsigned)ui.job.algorithms[1], (unsigned)ui.job.algorithms[2], (unsigned)ui.job.algorithms[3],
                (unsigned)ui.job.attempts, (unsigned)ui.job.action, (unsigned)ui.job.auto_lock_seconds,
                (unsigned)ui.job.screen_sleep_seconds);
        }
        int written = snprintf(out, size,
            "{\"command\":\"ui_state\",\"ok\":true,\"schema\":1,\"screen\":%u,"
            "\"input_id\":%u,\"busy\":%u,\"worker_busy\":%u,\"fido_modal\":%u,\"prompt\":\"%s\","
            "\"unlocked\":%u,\"access\":%u,\"status\":%u,\"profile\":%u,"
            "\"requested\":%u,\"unlock_flow\":%u,\"flipped\":%u,\"entered\":%u,"
            "\"max_attempts\":%u,\"limit_action\":%u,\"auto_lock_seconds\":%u,\"formatting\":%u,"
            "\"registration_saving\":%u,\"cursor\":%u,\"setup\":%s}\n",
            (unsigned)ui.screen, (unsigned)ui.fido_generation,
            (unsigned)(ui.screen == UI_WAIT || ui.fido_done || time_us_64() < startup_until),
            (unsigned)worker_busy, (unsigned)ui.fido_modal, label, (unsigned)ui.device.unlocked, (unsigned)ui.device.mode,
            (unsigned)ui.device.status, (unsigned)(ui.screen == UI_SECRET || ui.screen == UI_CONFIRM ?
                                                       ui.job.profile : ui.device.profile),
            (unsigned)ui.job.mode, (unsigned)(ui.flow == UI_FLOW_UNLOCK), (unsigned)ui.flipped,
            (unsigned)(ui.screen == UI_CONFIRM ? ui.confirmation_length : ui.screen == UI_SECRET ? ui.job.length : 0),
            (unsigned)ui.device.attempts, (unsigned)ui.device.action, (unsigned)ui.device.auto_lock_seconds,
            (unsigned)formatting, (unsigned)registration_saving, (unsigned)ui.cursor, setup);
        return written >= 0 && (size_t)written < size;
    }
    bool startup = !strncmp(command, "STARTUP ", 8);
    unsigned startup_frame = 0;
    if (startup) {
        /* Exact single-digit frame index; this command never changes UI state. */
        if (strlen(command) != 9 || command[8] < '0' || command[8] > '9') {
            snprintf(out, size, "{\"command\":\"screen\",\"ok\":false,\"error\":\"invalid startup frame\"}\n");
            return true;
        }
        startup_frame = (unsigned)(command[8] - '0');
    }
    if (!strcmp(command, "SCREEN") || startup) {
        fv_ram_debug ram = fv_ram_debug_read();
        int n = snprintf(
            out, size,
            "{\"command\":\"screen\",\"ok\":true,\"width\":160,\"height\":80,\"format\":\"rgb332\",\"screen\":%u,\"busy\":%s,\"allow_mounted\":%s,\"input_id\":%u,"
            "\"ram\":{\"total_bytes\":%u,\"fixed_bytes\":%u,\"heap_reserved_bytes\":%u,\"heap_peak_"
            "reserved_bytes\":%u,\"uncommitted_bytes\":%u},\"pixels\":\"",
            (unsigned)ui.screen, (ui.screen == UI_WAIT || ui.fido_done) ? "true" : "false",
            ui.fido_modal ? "true" : "false", (unsigned)ui.fido_generation,
            (unsigned)ram.total_bytes, (unsigned)ram.fixed_bytes, (unsigned)ram.heap_reserved_bytes,
            (unsigned)ram.heap_peak_reserved_bytes, (unsigned)ram.uncommitted_bytes);
        if (n < 0 || (size_t)n + 2 * FV_SCREEN_BYTES + 4 >= size)
            return false;
        const char hex[] = "0123456789abcdef";
        for (unsigned i = 0; i < FV_SCREEN_BYTES; i++) {
            uint8_t pixel = startup ? fv_startup_pixel(startup_frame, i) : ui.framebuffer[i];
            out[n++] = hex[pixel >> 4];
            out[n++] = hex[pixel & 15];
        }
        memcpy(out + n, "\"}\n", 4);
        return true;
    }
    if (!strncmp(command, "KEY ", 4)) {
        unsigned generation = 0;
        int offset = 0;
        const char *key = command + 4;
        if (sscanf(key, "%u %n", &generation, &offset) == 1 && offset)
            key += offset;
        const char *keys[] = {"UP", "DOWN", "LEFT", "RIGHT", "SELECT", "BACK"};
        unsigned i;
        for (i = 0; i < 6; i++)
            if (!strcmp(key, keys[i]))
                break;
        bool accepted = time_us_64() >= startup_until && i < 6 && ui.screen != UI_WAIT && !ui.fido_done &&
                        (!offset || generation == ui.fido_generation) && (!ui.fido_modal || offset);
#if FV_DEBUG_BUTTONS
        accepted = false;
#endif
        if (accepted) {
            fv_device_ui_wake();
            fv_session_timeout_local_activity(fv_usb_session_generation());
            fv_ui_keypress(&ui, (fv_ui_key)(i + 1));
        }
        snprintf(out, size, "{\"command\":\"key\",\"ok\":true,\"accepted\":%s}\n",
                 accepted ? "true" : "false");
        return true;
    }
#endif
    (void)command;
    (void)out;
    (void)size;
    return false;
}
#endif
