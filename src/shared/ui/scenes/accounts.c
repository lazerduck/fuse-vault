#include "scene.h"
#include "drawing.h"
#include "widgets/menu.h"
#include <stdio.h>
#include <string.h>

static void page(fv_ui *u, fv_account_page next) {
    ++u->fido_generation; /* Fresh release before each decision. */
    u->accounts.page = next;
    u->cursor = 0;
    if (next != UI_AC_REVEAL && next != UI_AC_TYPE && next != UI_AC_TYPING) {
        fv_ui_wipe(u->accounts.card.value, sizeof(u->accounts.card.value));
        u->accounts.timed = false;
    }
}

static void menu(fv_ui *u) {
    ui_clear_input(u);
    page(u, UI_AC_MENU);
}
static void submit(fv_ui *u);
static void browse(fv_ui *u) { submit(u); }
static void add(fv_ui *u, fv_account_action action, uint8_t digits) {
    ui_clear_input(u);
    u->job.account.action = action;
    u->job.account.digits = digits;
    page(u, UI_AC_LABEL);
}
static void generate(fv_ui *u) { add(u, FV_ACCOUNT_GENERATE, 0); }
static void manual(fv_ui *u) { add(u, FV_ACCOUNT_ADD_PASSWORD, 0); }
static void six(fv_ui *u) { add(u, FV_ACCOUNT_ADD_HOTP, 6); }
static void eight(fv_ui *u) { add(u, FV_ACCOUNT_ADD_HOTP, 8); }
static void transfer(fv_ui *u, fv_account_action action) {
    u->job.account.action = action;
    memcpy(u->job.account.revision, u->accounts.card.revision, 32);
    submit(u);
}
static void send_passwords(fv_ui *u) { transfer(u, FV_BACKUP_SEND); }
static void receive_passwords(fv_ui *u) { transfer(u, FV_BACKUP_RECEIVE); }
static void cancel_transfer(fv_ui *u) { transfer(u, FV_BACKUP_CANCEL); }
static void approve_transfer(fv_ui *u) {
    transfer(u, u->accounts.card.phase == FV_BACKUP_VERIFY_PAIR ? FV_BACKUP_SEAL : FV_BACKUP_IMPORT);
}

static const ui_menu_item items[] = {
    {"BROWSE ACCOUNTS", browse},
    {"GENERATE PASSWORD", generate},
    {"SAVE PASSWORD", manual},
    {"ADD HOTP / 6 DIGITS", six},
    {"ADD HOTP / 8 DIGITS", eight},
    {"SEND PASSWORDS", send_passwords},
    {"RECEIVE PASSWORDS", receive_passwords},
};
static const ui_menu main_menu = {items, sizeof(items)/sizeof(items[0]), 15, 10, 10, 1, 5};

static void submit(fv_ui *u) {
    fv_account_action action = u->job.account.action;
    bool saving = action == FV_ACCOUNT_ADD_PASSWORD || action == FV_ACCOUNT_GENERATE ||
                  action == FV_ACCOUNT_ADD_HOTP || action == FV_BACKUP_IMPORT;
    if (saving && !u->device.accounts_initialized && u->accounts.page != UI_AC_FIRST_SAVE) {
        page(u, UI_AC_FIRST_SAVE);
        return;
    }
    u->job.generation = u->device.generation;
    ui_submit(u, UI_ACCOUNT);
}
static void selected(fv_ui *u, fv_account_action action) {
    u->job.account.index = u->accounts.card.index;
    u->job.account.action = action;
    memcpy(u->job.account.revision, u->accounts.card.revision, 32);
    submit(u);
}
static void remove_selected(fv_ui *u) { selected(u, FV_ACCOUNT_DELETE); }
static void card(fv_ui *u) { page(u, UI_AC_CARD); }
static void type(fv_ui *u) { page(u, UI_AC_TYPING); }

void ui_accounts_complete(fv_ui *u, const fv_account_reply *reply) {
    u->accounts.card = *reply;
    if (reply->phase == FV_BACKUP_CANCELLED) menu(u);
    else if (reply->phase != FV_BACKUP_CLOSED) page(u, UI_AC_TRANSFER);
    else if (reply->status != FV_ACCOUNT_OK) page(u, UI_AC_MESSAGE);
    else if (reply->value[0]) page(u, UI_AC_REVEAL);
    else card(u);
}

void fv_ui_typing_done(fv_ui *u, bool success) {
    if (u->screen != UI_ACCOUNTS || u->accounts.page != UI_AC_TYPING) return;
    if (success) card(u);
    else {
        u->accounts.card.status = FV_ACCOUNT_DENIED;
        page(u, UI_AC_MESSAGE);
    }
    fv_ui_render(u);
}

void ui_accounts_tick(fv_ui *u, uint32_t now) {
    fv_ui_accounts *a = &u->accounts;
    bool entering = a->page == UI_AC_VALUE || a->page == UI_AC_SAVE || a->page == UI_AC_FIRST_SAVE;
    bool transferring = a->page == UI_AC_TRANSFER ||
                        (a->page == UI_AC_FIRST_SAVE && u->job.account.action == FV_BACKUP_IMPORT);
    if (!entering && !transferring && a->page != UI_AC_REVEAL && a->page != UI_AC_TYPE && a->page != UI_AC_TYPING) return;
    if (!a->timed) {
        a->started = now;
        a->timed = true;
    } else if ((uint32_t)(now - a->started) >= (transferring ? 120000u : 20000u)) {
        if (transferring) ui_submit(u, UI_LOCK);
        else if (entering) menu(u);
        else card(u);
        fv_ui_render(u);
    }
}

static const char *characters(const fv_ui *u) {
    static const char *const sets[] = {
        "abcdefghijklmnopqrstuvwxyz0123456789@._",
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@._",
        "!\"#$%&'()*+,-./:;<=>?@[\\]^_\x60{|}~"
    };
    if (u->accounts.page == UI_AC_VALUE && u->job.account.digits) return FV_BASE32;
    return sets[u->accounts.alphabet];
}

static char *field(fv_ui *u, unsigned *limit) {
    if (u->accounts.page == UI_AC_LABEL) {
        *limit = FV_LABEL_MAX;
        return u->job.account.label;
    }
    if (u->accounts.page == UI_AC_LOGIN) {
        *limit = FV_LOGIN_MAX;
        return u->job.account.login;
    }
    *limit = FV_VALUE_MAX;
    return u->job.account.value;
}

static void next_field(fv_ui *u) {
    fv_account_request *q = &u->job.account;
    u->accounts.alphabet = 0;
    switch (u->accounts.page) {
    case UI_AC_LABEL:
        if (q->label[0] && q->label[0] != ' ') page(u, UI_AC_LOGIN);
        break;
    case UI_AC_LOGIN:
        page(u, q->action == FV_ACCOUNT_GENERATE ? UI_AC_SAVE : UI_AC_VALUE);
        break;
    default:
        if (q->value[0]) page(u, UI_AC_SAVE);
        break;
    }
}

/* Three 13-column rows and a fourth row of action keys. */
static void edit(fv_ui *u, fv_ui_key key) {
    unsigned limit;
    char *buffer = field(u, &limit);
    const char *set = characters(u);
    bool seed = u->accounts.page == UI_AC_VALUE && u->job.account.digits;
    unsigned n = (unsigned)strlen(buffer), count = (unsigned)strlen(set);
    unsigned row = u->cursor / 13, column = u->cursor % 13;
    if (key == UI_BACK) {
        if (n) buffer[n-1] = 0;
        else menu(u);
    } else if (key == UI_SELECT) {
        if (row == 3) {
            if (seed || column == 3) next_field(u);
            else if (column == 2) {
                if (n < limit && (n || u->accounts.page != UI_AC_LABEL)) buffer[n] = ' ';
            } else {
                u->accounts.alphabet = column ? 2 : u->accounts.alphabet == 0 ? 1 : 0;
                u->cursor = 0;
            }
        } else if (u->cursor < count && n < limit) buffer[n] = set[u->cursor];
    } else {
        if (key == UI_UP || key == UI_DOWN) {
            row = (row + (key == UI_UP ? 3 : 1)) % 4;
            if (row == 3) column = seed ? 0 : column / 4;
        }
        unsigned width = row == 3 ? (seed ? 1 : 4) : row == 2 ? count - 26 : 13;
        if (column >= width) column = width - 1;
        if (key == UI_RIGHT || key == UI_LEFT)
            column = (column + (key == UI_RIGHT ? 1 : width - 1)) % width;
        u->cursor = row * 13 + column;
    }
}

static void actions(fv_ui *u, fv_ui_key key) {
    if (key == UI_BACK) { card(u); return; }
    bool login = u->accounts.card.login[0] != 0;
    ui_selection_move(&u->cursor, login ? 3 : 2, key);
    if (key != UI_SELECT) return;
    if (!u->cursor) selected(u, FV_ACCOUNT_REVEAL);
    else if (login && u->cursor == 1) {
        u->accounts.login = true;
        page(u, UI_AC_TYPE);
    } else page(u, UI_AC_DELETE);
}

static void account_key(fv_ui *u, fv_ui_key key) {
    if (!u->device.unlocked || u->device.mode != FV_ACCESS_ACCOUNTS || !u->accounts_enabled) {
        menu(u);
        ui_submit(u, UI_LOCK);
        return;
    }
    if (u->accounts.page == UI_AC_VALUE || u->accounts.page == UI_AC_SAVE ||
        u->accounts.page == UI_AC_FIRST_SAVE || u->accounts.page == UI_AC_TRANSFER)
        u->accounts.timed = false;
    fv_account_reply *r = &u->accounts.card;
    switch (u->accounts.page) {
    case UI_AC_MENU:
        if (key == UI_BACK) ui_submit(u, UI_LOCK);
        else ui_menu_key(u, &main_menu, key);
        break;
    case UI_AC_CARD:
        if (key == UI_BACK || !r->count) menu(u);
        else if (key == UI_SELECT) page(u, UI_AC_ACTIONS);
        else if (r->count > 1) {
            unsigned step = key == UI_LEFT || key == UI_UP ? r->count-1 : 1;
            u->job.account.index = (uint8_t)((r->index + step) % r->count);
            u->job.account.action = FV_ACCOUNT_BROWSE;
            submit(u);
        }
        break;
    case UI_AC_ACTIONS: actions(u, key); break;
    case UI_AC_LABEL: case UI_AC_LOGIN: case UI_AC_VALUE: edit(u, key); break;
    case UI_AC_SAVE: ui_confirmation_key(u, key, submit, menu); break;
    case UI_AC_FIRST_SAVE:
        ui_confirmation_key(u, key, submit, u->job.account.action == FV_BACKUP_IMPORT ? cancel_transfer : menu);
        break;
    case UI_AC_DELETE: ui_confirmation_key(u, key, remove_selected, card); break;
    case UI_AC_REVEAL:
        if (key == UI_BACK) card(u);
        else if (key == UI_SELECT) {
            u->accounts.login = false;
            page(u, UI_AC_TYPE);
        }
        break;
    case UI_AC_TYPE:
        if (key == UI_LEFT || key == UI_RIGHT) u->keyboard_uk = !u->keyboard_uk;
        else ui_confirmation_key(u, key, type, card);
        break;
    case UI_AC_TYPING:
        if (key == UI_BACK) card(u);
        break;
    case UI_AC_MESSAGE: menu(u); break;
    case UI_AC_TRANSFER:
        if (r->phase == FV_BACKUP_IMPORTED) menu(u);
        else if (r->phase == FV_BACKUP_VERIFY_PAIR || r->phase == FV_BACKUP_VERIFY_FILE)
            ui_confirmation_key(u, key, approve_transfer, cancel_transfer);
        else if (key == UI_BACK) cancel_transfer(u);
        else if (key == UI_SELECT && r->phase != FV_BACKUP_READY) transfer(u, FV_BACKUP_CHECK);
        break;
    }
}

static void keycap(fv_ui *u, unsigned x, unsigned y, unsigned width, const char *s, bool selected) {
    if (selected)
        for (unsigned i = 0; i < width; i++)
            for (unsigned j = 0; j < 10; j++) ui_draw_pixel(u, x+i, y+j, UI_COLOUR_ACCENT);
    ui_draw_text_at(u, x + (width - (unsigned)strlen(s)*6)/2, y+1, s, 1,
                    selected ? UI_COLOUR_BACKGROUND : UI_COLOUR_TEXT);
}

static void render_editor(fv_ui *u) {
    unsigned limit;
    const char *value = field(u, &limit);
    const char *set = characters(u);
    bool seed = u->accounts.page == UI_AC_VALUE && u->job.account.digits;
    unsigned n = (unsigned)strlen(value);
    char position[24];
    snprintf(position, sizeof(position), "%u/%u", n, limit);
    ui_draw_header(u, u->accounts.page == UI_AC_LABEL ? "SITE / LABEL" :
                      u->accounts.page == UI_AC_LOGIN ? "LOGIN (OPTIONAL)" :
                      seed ? "BASE32 / NO =" : "PASSWORD", position);
    ui_draw_text_at(u, 4, 16, n ? value + (n > 24 ? n-24 : 0) : "CHOOSE A CHARACTER", 1,
                    n ? UI_COLOUR_TEXT : UI_COLOUR_MUTED);
    for (unsigned i = 0; set[i]; i++) {
        char s[2] = {set[i],0};
        keycap(u, 2 + (i%13)*12, 26 + (i/13)*10, 12, s, i == u->cursor);
    }
    if (seed) keycap(u, 4, 56, 152, "DONE", u->cursor == 39);
    else {
        const char *keys[] = {u->accounts.alphabet ? "abc" : "ABC", "#+=", "SPACE", "DONE"};
        for (unsigned i = 0; i < 4; ++i) keycap(u, 4+i*38, 56, 38, keys[i], u->cursor == 39+i);
    }
    ui_draw_footer(u, n ? "\005 ERASE" : "\005 CANCEL", "\006 PICK");
}

static void lines(fv_ui *u, unsigned y, const char *text) {
    while (*text) {
        char part[25] = {0};
        size_t n = strlen(text);
        if (n > 24) n = 24;
        memcpy(part, text, n);
        ui_draw_text_at(u, 5, y, part, 1, UI_COLOUR_TEXT);
        fv_ui_wipe(part, sizeof(part));
        text += n;
        y += 11;
    }
}

/* Show 128 bits in two groups of four words. The worker checks the full
 * digest on approval. No digest on a host screen is a trusted reference. */
static void fingerprint(fv_ui *u, const uint8_t digest[32]) {
    static const char hex[] = "0123456789ABCDEF";
    for (unsigned row = 0; row < 2; ++row) {
        char line[20];
        unsigned j = 0;
        for (unsigned i = 0; i < 8; ++i) {
            uint8_t b = digest[row*8+i];
            if (i && !(i%2)) line[j++] = ' ';
            line[j++] = hex[b>>4];
            line[j++] = hex[b&15];
        }
        line[j] = 0;
        ui_draw_text_at(u, 23, 26 + row*10, line, 1, UI_COLOUR_ACCENT);
    }
}

static void render_transfer(fv_ui *u, const fv_account_reply *r) {
    bool waiting = r->status == FV_ACCOUNT_WAITING;
    bool pair = r->phase == FV_BACKUP_VERIFY_PAIR;
    char result[26];
    switch (r->phase) {
    case FV_BACKUP_WAIT_PAIR:
        ui_draw_header(u, "SEND ALL PASSWORDS", NULL);
        ui_draw_text_at(u, 5, 18, "ON RECEIVING VAULT PICK", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 5, 29, "RECEIVE PASSWORDS", 1, UI_COLOUR_ACCENT);
        ui_draw_text_at(u, 5, 43, "COPY ITS PAIR.FV TO", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 5, 54, waiting ? "CHECK FILE / TRY AGAIN" : "FV SEND THEN PRESS CHECK",
                        1, waiting ? UI_COLOUR_WARNING : UI_COLOUR_TEXT);
        ui_draw_footer(u, "\005 CANCEL", "\006 CHECK");
        break;
    case FV_BACKUP_WAIT_FILE:
        ui_draw_header(u, "RECEIVER CODE", NULL);
        ui_draw_text_at(u, 5, 16, "1 SEND PAIR.FV TO SENDER", 1, UI_COLOUR_TEXT);
        fingerprint(u, r->revision);
        ui_draw_text_at(u, 5, 48, "2 ADD BACKUP.FV HERE", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 5, 58, waiting ? "CHECK FILE / TRY AGAIN" : "THEN PRESS CHECK", 1,
                        waiting ? UI_COLOUR_WARNING : UI_COLOUR_MUTED);
        ui_draw_footer(u, "\005 CANCEL", "\006 CHECK");
        break;
    case FV_BACKUP_VERIFY_PAIR: case FV_BACKUP_VERIFY_FILE:
        ui_draw_header(u, pair ? "MATCH RECEIVER CODE?" : "MATCH BACKUP CODE?", NULL);
        ui_draw_text_at(u, 5, 16, "COMPARE BOTH SCREENS", 1, UI_COLOUR_WARNING);
        fingerprint(u, r->revision);
        ui_draw_confirm_choices(u, pair ? "MATCH / SEAL PASSWORDS" : "MATCH / ADD PASSWORDS");
        break;
    case FV_BACKUP_READY:
        ui_draw_header(u, "BACKUP CODE", NULL);
        ui_draw_text_at(u, 5, 16, "COPY BACKUP.FV TO TARGET", 1, UI_COLOUR_TEXT);
        fingerprint(u, r->revision);
        ui_draw_text_at(u, 5, 53, "CHECK CODE ON RECEIVER", 1, UI_COLOUR_WARNING);
        ui_draw_footer(u, "\005 DONE", NULL);
        break;
    case FV_BACKUP_IMPORTED:
        ui_draw_header(u, "IMPORT COMPLETE", NULL);
        snprintf(result, sizeof(result), "PASSWORDS ADDED %u", r->count);
        ui_draw_text_at(u, 5, 25, r->count ? result : "ALL ALREADY PRESENT", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 5, 40, "NO ACCOUNTS REPLACED", 1, UI_COLOUR_ACCENT);
        ui_draw_footer(u, "\005 MENU", NULL);
        break;
    default: break;
    }
}

static void render(fv_ui *u) {
    const fv_account_reply *r = &u->accounts.card;
    const fv_account_request *q = &u->job.account;
    char counter[16];
    switch (u->accounts.page) {
    case UI_AC_MENU:
        snprintf(counter, sizeof(counter), "%u/%u", (u->cursor % main_menu.count) + 1, main_menu.count);
        ui_draw_header(u, "LOCAL ACCOUNTS", counter);
        ui_menu_render(u, &main_menu);
        ui_draw_footer(u, "\005 LOCK", "\006 SELECT");
        break;
    case UI_AC_CARD:
        snprintf(counter, sizeof(counter), "%u/%u", r->count ? r->index+1 : 0, r->count);
        ui_draw_header(u, !r->count ? "ACCOUNTS" : r->digits ? "HOTP" : "PASSWORD", counter);
        ui_draw_text_at(u, 5, 19, r->count ? r->label : "NO SAVED ACCOUNTS", 1, UI_COLOUR_ACCENT);
        lines(u, 33, r->login);
        if (r->count > 1) ui_draw_text_at(u, 5, 57, "\003\001 CHANGE ACCOUNT", 1, UI_COLOUR_MUTED);
        ui_draw_footer(u, "\005 MENU", r->count ? "\006 OPTIONS" : NULL);
        break;
    case UI_AC_ACTIONS:
        ui_draw_header(u, r->label, NULL);
        ui_draw_choice(u, 18, r->digits ? "USE NEXT HOTP CODE" : "REVEAL PASSWORD", !u->cursor);
        if (r->login[0]) ui_draw_choice(u, 32, "TYPE LOGIN", u->cursor == 1);
        ui_draw_choice(u, 46, "DELETE ACCOUNT", u->cursor == (r->login[0] ? 2u : 1u));
        ui_draw_footer(u, "\005 BACK", "\006 SELECT");
        break;
    case UI_AC_LABEL: case UI_AC_LOGIN: case UI_AC_VALUE: render_editor(u); break;
    case UI_AC_FIRST_SAVE:
        ui_draw_header(u, "FIRST ACCOUNT SAVE", NULL);
        ui_draw_text_at(u, 4, 16, "CHANGES VAULT FORMAT", 1, UI_COLOUR_WARNING);
        ui_draw_text_at(u, 4, 26, "OLDER FIRMWARE CANNOT", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 4, 36, "OPEN THIS VAULT", 1, UI_COLOUR_TEXT);
        ui_draw_danger_choices(u, "UPDATE AND SAVE");
        break;
    case UI_AC_SAVE:
        ui_draw_header(u, q->action == FV_ACCOUNT_GENERATE ? "GENERATE 24 CHARACTERS?" :
                          q->digits ? "SAVE HOTP / COUNTER 0?" : "SAVE PASSWORD?", NULL);
        ui_draw_text_at(u, 4, 17, q->label, 1, UI_COLOUR_TEXT);
        lines(u, 26, q->login);
        ui_draw_confirm_choices(u, "SAVE");
        break;
    case UI_AC_DELETE:
        ui_draw_header(u, "DELETE ACCOUNT?", NULL);
        ui_draw_text_at(u, 4, 17, r->label, 1, UI_COLOUR_WARNING);
        lines(u, 26, r->login);
        ui_draw_danger_choices(u, "DELETE");
        break;
    case UI_AC_REVEAL:
        ui_draw_header(u, r->label, NULL);
        if (r->digits) ui_draw_text_at(u, (160-r->digits*18)/2, 23, r->value, 3, UI_COLOUR_TEXT);
        else lines(u, 18, r->value);
        ui_draw_text_at(u, 5, 56, "HIDES AFTER 20 SECONDS", 1, UI_COLOUR_MUTED);
        ui_draw_footer(u, "\005 HIDE", "\006 TYPE...");
        break;
    case UI_AC_TYPE:
        ui_draw_header(u, u->accounts.login ? "TYPE LOGIN?" : r->digits ? "TYPE CODE?" : "TYPE PASSWORD?", NULL);
        ui_draw_text_at(u, 4, 16, "HOST CAN RECORD THIS", 1, UI_COLOUR_WARNING);
        ui_draw_text_at(u, 4, 26, "CHECK FOCUS / CAPS OFF", 1, UI_COLOUR_TEXT);
        ui_draw_text_at(u, 4, 36, u->keyboard_uk ? "\003\001 UK KEYBOARD" : "\003\001 US KEYBOARD", 1, UI_COLOUR_ACCENT);
        ui_draw_confirm_choices(u, "TYPE NOW");
        break;
    case UI_AC_TYPING:
        ui_draw_header(u, "USB KEYBOARD", NULL);
        ui_draw_text_at(u, 4, 31, "TYPING...", 1, UI_COLOUR_TEXT);
        ui_draw_footer(u, "\005 STOP", NULL);
        break;
    case UI_AC_MESSAGE:
        ui_draw_header(u, "LOCAL ACCOUNTS", NULL);
        ui_draw_text_at(u, 4, 25, r->status == FV_ACCOUNT_FULL ? "ACCOUNT STORE FULL" :
                        r->status == FV_ACCOUNT_DUPLICATE ? "DUPLICATE ACCOUNT" :
                        r->status == FV_ACCOUNT_NO_PASSWORDS ? "NO SAVED PASSWORDS" :
                        r->status == FV_ACCOUNT_CONFLICT ? "CONFLICT / NONE ADDED" :
                        r->status == FV_ACCOUNT_BAD_BACKUP ? "WRONG DEVICE OR FILE" :
                        r->status == FV_ACCOUNT_INVALID ? "CHECK ENTRY / BASE32" : "ACTION STOPPED",
                        1, UI_COLOUR_WARNING);
        ui_draw_footer(u, "\005 MENU", NULL);
        break;
    case UI_AC_TRANSFER: render_transfer(u, r); break;
    }
}

const ui_scene ui_accounts_scene = {.enter = menu, .key = account_key, .render = render};
