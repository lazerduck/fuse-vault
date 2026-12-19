#include "account_keyboard.h"
#include "fido_test_platform.h"
#include "fuse_vault/accounts.h"
#include "tusb.h"
#include <assert.h>
#include <string.h>

static fv_ui ui;
static fv_fido_fixture fixture;
static fv_session_access access = {FV_ACCESS_ACCOUNTS,42};
static bool busy, invalid;
static unsigned presses, releases;
static uint8_t keys[128], shift[128];
uint32_t fv_usb_session_generation(void) { return access.generation; }
bool fv_usb_session_invalidated(void) { return invalid; }
bool tud_hid_n_ready(uint8_t instance) { assert(instance == 1); return !busy; }
bool tud_hid_n_keyboard_report(uint8_t instance, uint8_t report, uint8_t modifier, const uint8_t k[6]) {
    assert(instance == 1 && !report && !busy);
    for (unsigned i = 1; i < 6; ++i) assert(!k[i]);
    if (!k[0]) {
        assert(!modifier && releases+1 == presses);
        ++releases;
    } else {
        assert(releases == presses && presses < sizeof(keys) && (modifier == 0 || modifier == 2));
        assert(k[0] != 40 && k[0] != 43);
        shift[presses] = modifier;
        keys[presses++] = k[0];
    }
    return true;
}
static void key(fv_ui_key k) { fv_ui_keypress(&ui,k); }
static void accept(void) { key(UI_DOWN); key(UI_SELECT); }
static void complete(fv_ui_operation op) {
    static fv_account_workspace work;
    fv_account_reply reply = {0};
    assert(ui.pending && ui.job.op == op);
    if (op == UI_ACCOUNT) {
        assert(ui.job.generation == access.generation);
        fv_accounts_execute(&fixture.vault,&access,ui.job.generation,&ui.job.account,&reply,&work);
        assert(reply.status == FV_ACCOUNT_OK);
    }
    fv_ui_complete(&ui,(fv_ui_result){.unlocked=true,.mode=access.mode,.generation=access.generation,
                   .status=2,.account=op==UI_ACCOUNT ? &reply : NULL});
    assert(!ui.device.account && !memcmp(&reply,&(fv_account_reply){0},sizeof(reply)));
    assert(!memcmp(&ui.job.account,&(fv_account_request){0},sizeof(ui.job.account)));
}
static void done_from_first(void) {
    key(UI_UP);key(UI_LEFT);key(UI_SELECT);
}
static void reveal(void) {
    key(UI_SELECT);key(UI_SELECT);complete(UI_ACCOUNT);
    assert(ui.accounts.page == UI_AC_REVEAL);
}
static void test_ui(void) {
    fv_fido_fixture_init(&fixture, (uint16_t[]){1,0,0,0}, 1);
    fv_ui_init(&ui);
    fv_ui_complete(&ui,(fv_ui_result){.status=2,.profile=2});
    key(UI_BACK);assert(ui.screen == UI_HOME);
    ui.accounts_enabled = true;
    key(UI_BACK);assert(ui.screen == UI_SECRET && ui.job.mode == FV_ACCESS_ACCOUNTS);
    key(UI_UP);key(UI_SELECT);complete(UI_UNLOCK);
    assert(ui.screen == UI_ACCOUNTS && ui.accounts.page == UI_AC_MENU);
    key(UI_SELECT);complete(UI_ACCOUNT);
    assert(!ui.accounts.card.count);key(UI_BACK);
    key(UI_DOWN);accept();
    assert(ui.accounts.page == UI_AC_LABEL);
    key(UI_SELECT);done_from_first();
    assert(ui.accounts.page == UI_AC_LOGIN);
    key(UI_SELECT);done_from_first();
    assert(ui.accounts.page == UI_AC_VALUE);
    key(UI_SELECT);key(UI_RIGHT);key(UI_SELECT);key(UI_LEFT);done_from_first();
    assert(ui.accounts.page == UI_AC_SAVE && !ui.cursor && !strcmp(ui.job.account.value,"ab"));
    accept();complete(UI_ACCOUNT);
    assert(ui.accounts.card.count==1 && !ui.accounts.card.value[0]);
    reveal();
    assert(!strcmp(ui.accounts.card.value,"ab"));
    key(UI_SELECT);key(UI_SELECT); /* Defaults to Cancel. */
    fv_account_keyboard_poll(&ui,0);
    assert(!presses && !ui.accounts.card.value[0]);
    reveal();
    fv_ui_animate(&ui,UINT32_MAX - 1);
    fv_ui_animate(&ui,20000);
    assert(ui.accounts.page == UI_AC_CARD && !ui.accounts.card.value[0]);
    reveal();key(UI_SELECT);accept();
    busy = true;
    fv_account_keyboard_poll(&ui,1);assert(!presses);
    busy = false;
    for (unsigned i=0;i<5;++i) fv_account_keyboard_poll(&ui,i+2);
    assert(presses==2 && releases==2 && keys[0]==4 && keys[1]==5 && !shift[0]);
    assert(ui.accounts.page == UI_AC_CARD && !ui.accounts.card.value[0]);
    key(UI_SELECT);accept();assert(ui.accounts.page == UI_AC_TYPE);
    accept();
    for (unsigned i=0;i<3;++i) fv_account_keyboard_poll(&ui,i+10);
    assert(presses==3 && releases==3 && keys[2]==4);
    reveal();key(UI_SELECT);accept();
    fv_account_keyboard_poll(&ui,20);
    invalid = true;
    fv_account_keyboard_poll(&ui,21);
    invalid = false;
    fv_account_keyboard_poll(&ui,22);
    assert(presses==4 && releases==4 && !ui.accounts.card.value[0]);
    key(UI_BACK);key(UI_SELECT);complete(UI_ACCOUNT);
    key(UI_SELECT);key(UI_UP);key(UI_SELECT);
    assert(ui.accounts.page == UI_AC_DELETE && !ui.cursor);
    accept();complete(UI_ACCOUNT);assert(!ui.accounts.card.count);
    key(UI_BACK);key(UI_BACK);
    assert(ui.pending && ui.job.op == UI_LOCK);
    fv_fido_fixture_close(&fixture);
}

static void type_field(const char *s) {
    ui.screen=UI_ACCOUNTS;ui.accounts.page=UI_AC_TYPING;
    ui.accounts.login=false;ui.accounts.uk=true;
    strcpy(ui.accounts.card.value,s);
}
static void test_keyboard(void) {
    presses=releases=0;
    type_field("aA@#");
    for(unsigned i=0;i<10;++i) fv_account_keyboard_poll(&ui,i);
    assert(presses==4 && releases==4 && keys[0]==4 && keys[1]==4 && !shift[0] && shift[1]);
    assert(keys[2]==52 && shift[2] && keys[3]==50 && !shift[3]);
    type_field("abc\n");
    fv_account_keyboard_poll(&ui,1);
    assert(presses==4 && !ui.accounts.card.value[0]);
    type_field("test");
    busy=true;
    fv_account_keyboard_poll(&ui,10);fv_account_keyboard_poll(&ui,5010);
    busy=false;
    fv_account_keyboard_poll(&ui,5011);
    assert(presses==4 && !ui.accounts.card.value[0]);
    type_field("test");
    fv_account_keyboard_poll(&ui,6000);
    ++access.generation;
    for(unsigned i=0;i<10;++i) fv_account_keyboard_poll(&ui,6001+i);
    assert(presses==5 && releases==5 && !ui.accounts.card.value[0]);
    type_field("secret");
    fv_ui_cancel(&ui);
    assert(!ui.accounts.card.value[0]);
}
int main(void) {
    test_ui();
    test_keyboard();
    puts("Local entry, approval, display timeout, keyboard isolation and cancellation passed");
}
