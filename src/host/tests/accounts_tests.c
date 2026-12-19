#include "fuse_vault/accounts.h"
#include "fido_test_platform.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static fv_fido_fixture fixture;
static fv_account_workspace work;
static fv_account_reply reply;
static fv_session_access access = {FV_ACCESS_ACCOUNTS, 99};
static const fv_account_request seed = {
    .action = FV_ACCOUNT_ADD_HOTP, .digits = 6, .label = "RFC 4226",
    .value = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
};
static int fail(void *ctx, uint64_t previous, const fv_device_state *s) {
    (void)ctx; (void)previous; (void)s;
    return -1;
}
static int no_entropy(void *ctx, uint8_t *p, size_t n) {
    (void)ctx; (void)p; (void)n;
    return -1;
}
static void run(fv_account_request q, fv_account_status status) {
    static const fv_account_workspace blank;
    memset(&reply, 0xab, sizeof(reply));
    fv_accounts_execute(&fixture.vault, &access, 99, &q, &reply, &work, NULL);
    assert(!memcmp(&work, &blank, sizeof(work)));
    assert(reply.status == status);
    if (status != FV_ACCOUNT_OK || q.action != FV_ACCOUNT_REVEAL)
        for (unsigned i = 0; i < sizeof(reply.value); ++i) assert(!reply.value[i]);
}
static fv_account_request selected(fv_account_action action) {
    fv_account_request q = {.action = action, .index = reply.index};
    memcpy(q.revision, reply.revision, 32);
    return q;
}
static void browse(unsigned i) {
    run((fv_account_request){.index = i}, FV_ACCOUNT_OK);
}
static void reveal(const char *value) {
    run(selected(FV_ACCOUNT_REVEAL), FV_ACCOUNT_OK);
    assert(!strcmp(reply.value, value));
}
static void reset_fixture(void) {
    fv_fido_fixture_init(&fixture, (uint16_t[]){1,0,0,0}, 1);
}
static void lifecycle(void) {
    reset_fixture();
    for (int i = FV_ACCESS_LOCKED; i <= FV_ACCESS_FILES_READ_ONLY; ++i) {
        access.mode = (fv_access_mode)i;
        run(seed, FV_ACCOUNT_DENIED);
    }
    access.mode = FV_ACCESS_ACCOUNTS;
    assert(!fv_access_files(access.mode) && !fv_access_admin(access.mode) && !fv_access_fido(access.mode));
    access.generation++;
    run(seed, FV_ACCOUNT_DENIED);
    access.generation--;
    fixture.authority.attempt_pending = true;
    run(seed, FV_ACCOUNT_DENIED);
    fixture.authority.attempt_pending = false;
    assert(!fixture.reads && !fixture.writes);
    browse(0);
    assert(!reply.count);
    const fv_account_request password = {.action=FV_ACCOUNT_ADD_PASSWORD, .label="Web",
                                        .login="a@example.org", .value="Fixture123!"};
    run(password, FV_ACCOUNT_OK);
    assert(reply.count == 1 && !strcmp(reply.login, password.login));
    for (size_t i = 0; i + 11 < FV_TEST_CAPACITY * 512u; ++i)
        assert(memcmp(fixture.durable + i, password.value, 11));
    reveal(password.value);
    fv_account_request stale = selected(FV_ACCOUNT_DELETE);
    run(password, FV_ACCOUNT_DUPLICATE);
    run((fv_account_request){.action=FV_ACCOUNT_GENERATE, .label="Random"}, FV_ACCOUNT_OK);
    assert(reply.count == 2 && reply.index == 1);
    run(stale, FV_ACCOUNT_DENIED);
    browse(1);
    run(selected(FV_ACCOUNT_REVEAL), FV_ACCOUNT_OK);
    assert(strlen(reply.value) == 24);
    char saved[25]; memcpy(saved, reply.value, sizeof(saved));
    fv_fido_fixture_change(&fixture);
    browse(1);
    reveal(saved);
    run(selected(FV_ACCOUNT_DELETE), FV_ACCOUNT_OK);
    assert(reply.count == 1 && reply.index == 0);
    reveal(password.value);
    fv_account_request bad = password;
    bad.value[2] = '\n';
    run(bad, FV_ACCOUNT_INVALID);
    memset(bad.value, 'X', sizeof(bad.value));
    run(bad, FV_ACCOUNT_INVALID);
    for (unsigned i = 1; i < FV_ACCOUNT_COUNT; ++i) {
        fv_account_request q = password;
        snprintf(q.label, sizeof(q.label), "Site %u", i);
        run(q, FV_ACCOUNT_OK);
    }
    run(seed, FV_ACCOUNT_FULL);
    fv_vault_lock(&fixture.vault);
    run(password, FV_ACCOUNT_DENIED);
    fv_fido_fixture_close(&fixture);
}

static void counters(void) {
    static const char *const codes[] = {"755224","287082","359152","969429","338314",
                                       "254676","287922","162583","399871","520489"};
    reset_fixture();
    fv_account_request bad = seed;
    bad.value[1] = '0';
    run(bad, FV_ACCOUNT_INVALID);
    bad = seed; bad.value[26] = 0; memset(bad.value + 27, 0, sizeof(bad.value) - 27);
    bad.value[25] = 'B'; /* nonzero padding */
    run(bad, FV_ACCOUNT_INVALID);
    bad = seed; bad.digits = 7;
    run(bad, FV_ACCOUNT_INVALID);
    run(seed, FV_ACCOUNT_OK);
    fv_account_request duplicate = seed;
    strcpy(duplicate.label, "Other label");
    run(duplicate, FV_ACCOUNT_DUPLICATE);
    uint8_t saved[sizeof(work.image) * 2];
    memcpy(saved, fixture.durable + FV_ACCOUNTS_BASE * 512, sizeof(saved));
    browse(0);
    for (unsigned i = 0; i < 10; ++i) {
        reveal(codes[i]);
        fv_vault_lock(&fixture.vault);
        fv_fido_fixture_unlock(&fixture);
        browse(0);
    }
    /* An old but authentic SD image must not roll back a counter. */
    assert(fixture.device.ops->write(&fixture.device, FV_ACCOUNTS_BASE,
                                    FV_ACCOUNTS_BANK_SECTORS * 2, saved) == FV_BLOCK_OK);
    run(selected(FV_ACCOUNT_REVEAL), FV_ACCOUNT_FAILED);
    fv_fido_fixture_close(&fixture);
    reset_fixture();
    bad = seed; bad.digits = 8;
    run(bad, FV_ACCOUNT_OK);
    reveal("84755224");
    fv_fido_fixture_close(&fixture);
}

static void interruptions(void) {
    reset_fixture();
    run(seed, FV_ACCOUNT_OK);
    for (unsigned i = 0; i < 6; ++i) {
        fv_fido_fixture_io_reset(&fixture);
        fv_vault_platform old = fixture.platform;
        switch (i) {
        case 0: fixture.fail_write = 1; fixture.tear_bytes = 4100; break;
        case 1: fixture.fail_sync = 1; break;
        case 2: fixture.corrupt_write = 1; break;
        case 3: fixture.fail_read = 2; break;
        case 4: fixture.platform.authority.commit = fail; break;
        case 5: fixture.platform.random = no_entropy; break;
        }
        run(selected(FV_ACCOUNT_REVEAL), FV_ACCOUNT_FAILED);
        fixture.platform = old;
        fv_vault_lock(&fixture.vault);
        fv_fido_fixture_power_cut(&fixture, true);
        fv_fido_fixture_unlock(&fixture);
        browse(0);
    }
    reveal("755224");
    fv_fido_fixture_close(&fixture);
}

static void disjoint_storage(void) {
    reset_fixture();
    fv_fido_journal journal = {0};
    assert(!fv_fido_journal_initialize(&journal, &fixture.vault, true));
    uint8_t marker[32] = {123}, check[32];
    assert(fv_fido_journal_write(&journal, FV_FIDO_DISK_BYTES - 32, marker, sizeof(marker)));
    assert(fv_fido_journal_commit(&journal));
    fv_fido_journal_close(&journal);
    run(seed, FV_ACCOUNT_OK);
    reveal("755224");
    assert(!fv_fido_journal_open(&journal, &fixture.vault));
    assert(fv_fido_journal_read(&journal, FV_FIDO_DISK_BYTES - 32, check, sizeof(check)));
    assert(!memcmp(check, marker, sizeof(check)));
    assert(fv_fido_journal_reset(&journal, -1));
    fv_fido_journal_close(&journal);
    browse(0);
    reveal("287082");
    fv_fido_fixture_close(&fixture);
}

int main(void) {
    lifecycle();
    counters();
    interruptions();
    disjoint_storage();
    puts("Local passwords, HOTP, persistence, replay, interruptions and FIDO isolation passed");
}
