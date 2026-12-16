# Fuse Vault firmware security review · 16 December 2026

> **Follow-up after this review.** Findings 3 and 4 describe the pre-change build. Local FIDO verification and USB reset eligibility now use 64-bit time, and the automatic snapshot conversion path has been removed. The FIDO preference remains in the encrypted journal with the same rollback limitations. The original evidence and line references below refer to the reviewed revision.

**Decision — Hold production sign-off.** The current design gives meaningful protection against a copied SD card and separates an unlocked session from permission to use it. The main open issue is whether a user's choice of strict passkey verification survives restoration of historical data. Resolve that boundary before promising that restoring the card cannot weaken security settings. Keep the default retry limit enabled.

This is a defensive review of the product configuration against [the project threat model](ThreatModel.md). It covers the working tree at `bb909c4e80c8a497f5b365512f7576178da0ef77`, including pending wheel/button changes in the Pico adapter, driver, header, UI documentation and host check. It excludes v1, benchmark firmware, boot/update lockdown and intentionally enabled debug facilities. No device, user vault or OTP was modified. The ratings below describe product risk and evidence gaps. None of the tests demonstrated secret extraction, credential-free vault access or an unapproved signature.

## Findings in priority order

### 1. Medium · Strict FIDO verification lacks the vault's rollback protection

**Evidence from source.** The vault matches its credential generation, retry policy and timers against internal state and checks the complete header digest before use ([vault.c, lines 62–79](../src/shared/security/vault.c#L62)). The FIDO preference is a separate two-byte file in the private FIDO filesystem ([port.c, lines 362–379](../third_party/pico_fido/port.c#L362)). The adapter reads it when opening the engine and saves changes through that file alone ([fido_adapter.c, lines 164–190](../src/pico/device/fido_adapter.c#L164)). The FIDO journal authenticates its control records on the card. Its key derivation uses the VMK and volume descriptor, and the live-session checks do not establish the newest FIDO policy across boots ([store.c, lines 50–60 and 276–308](../src/shared/fido/store.c#L276)).

**Impact.** For the same vault, a valid historical FIDO image can carry the previous “While unlocked” preference even after the owner selects “Timed / same site”. That changes when another credential entry is required across sites and over time. A permitted session and physical approval are still required. This does not restore a revoked enrollment or an old vault password. Existing [adapter tests](../src/host/tests/fido_adapter_reference_tests.py#L74) demonstrate the difference between policies and persistence across reopen. The historical-image outcome is a design inference, unverified on hardware.

**Decision and acceptance test.** Treat this preference as authorization state. Store it in the authenticated internal authority, default legacy records to strict, and clear cached verification and tokens on any change. Give local and host resets explicit semantics. Test that restoring older FIDO data cannot relax the current internal policy, including after interrupted changes. If historical policy is intentionally accepted along with historical passkeys, disclose that consequence in [FIDO2](FIDO2.md) and narrow the security-settings guarantee.

### 2. Medium when configured · Turning off destruction also removes the retry bound

Setup defaults to ten failures and five minutes of inactivity ([home.c](../src/shared/ui/scenes/home.c#L19)). The UI permits up to 100 failures or unlimited attempts ([setup.c](../src/shared/ui/scenes/setup.c#L37)). The worker accepts these settings and the vault skips attempt accounting in unlimited mode ([commands.c](../src/pico/device/commands.c#L375), [vault.c](../src/shared/security/vault.c#L158)). This is an intentional policy choice with security consequences for a lost device.

| Local method | Maximum choices at the indicated length |
|---|---:|
| Eight presses, four directions | 65,536 |
| Four words from the device list | 16,777,216 |
| Four 00–99 wheels | 100,000,000 |

These are upper bounds assuming unrestricted choices at each position. Human selection can reduce strength considerably. The wheels start at zero and the entry flow accepts confirmation without requiring a value change ([credential_entry.c](../src/shared/ui/credential_entry.c#L18), [credential.c](../src/shared/ui/scenes/credential.c#L60)). These figures concern local verification. A copied SD card alone lacks the enrollment binding.

**Recommendation.** Separate retry limiting from destruction. Offer a persistent non-destructive limit with a defined recovery policy, reject unchanged defaults at enrollment and credential change, and discourage trivial patterns. Preserve verification of existing credentials. Test all three methods through local and FIDO verification, including restart. [NIST SP 800-63B-4 §3.2.10](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/) provides a useful benchmark of at most ten consecutive failures for activation secrets, with a blocklist recommended. This comparison does not establish compliance.

### 3. Low · Long-lived sessions need a wider FIDO clock

The inactivity timer uses 64-bit milliseconds. The FIDO adapter narrows uptime to 32-bit milliseconds, and strict verification computes age in that type ([adapter](../src/pico/device/fido_adapter.c#L59), [verification](../src/shared/fido/verification.c#L8)). Subtraction handles an ordinary counter crossing. It cannot distinguish elapsed intervals a full counter period apart, about 49.7 days. Verification age is checked on use. There is no absolute session lifetime. This matters only if verification remains cached in a continuously open session for that long. Site binding and physical presence remain separate controls.

Use 64-bit monotonic timestamps for local verification and the enumeration-based reset window, or expire them irrevocably from periodic processing. Keep protocol-specific clocks separate. Extend the [existing short wrap test](../src/host/tests/fido_transport_tests.c#L46) to cover a full period of elapsed time, as well as exact 30-second and ten-minute boundaries. The [reset window](../src/pico/device/fido_adapter.c#L142) uses the same arithmetic but depends on time since enumeration, even across separate vault sessions. Reset still requires authorization and confirmation. This is a static timing assessment.

### 4. Release evidence needed · Migration stack margin

The product ELF reserves 65,536 bytes for the worker ([main.c](../src/pico/device/main.c#L23)). GCC stack reports and linked ARM call sites show the following nested path during automatic legacy migration.

| Function | Static frame in bytes |
|---|---:|
| security_worker | 864 |
| fv_device_ui_execute | 816 |
| fv_fido_policy_get | 8 |
| ensure_engine | 112 |
| fv_fido_journal_open | 152 |
| j_migrate_start | 20,472 |
| j_migrate_finish | 24,496 |
| j_blank | 8,288 |
| **Subtotal** | **55,208** |

That leaves 10,328 bytes before further callees, exceptions and runtime overhead. This is a partial stack budget. No overflow was observed. Closing the first bank context does not release its caller's frame before the nested migration call ([store.c](../src/shared/fido/store.c#L526)). Return from staging before starting the finish phase or reuse a single worker-owned workspace with explicit cleanup. Measure high-water marks on both cores for both legacy sizes, interrupted recovery, re-verification and concurrent USB traffic. Check this budget on compiler changes.

## Controls examined

| Boundary | Evidence and residual limitation |
|---|---|
| Copied SD and key recovery | [Enrollment](../src/shared/security/enrollment.c#L241) supplies a token-derived binding. [Envelope opening](../src/shared/security/envelope.c#L107) checks the MAC before reconstructing the VMK. The KDF incorporates the credential length, bytes and binding. [Working keys](../src/shared/security/key_derivation.c) use distinct derivation labels. This depends on keeping the token private and on sound entropy. Changing the local credential rewraps the VMK. It does not rotate all file and FIDO keys. |
| Attempts and interruption | [Unlock](../src/shared/security/vault.c#L149) commits a pending attempt before credential evaluation when limited. Recovery preserves the charge and enforces the limit. [Journal scanning](../src/shared/security/journal.c#L59) rejects ambiguous commit pages. [Enrollment](../src/shared/security/enrollment.c#L252) records revocation before finishing token destruction. A cut on the final attempt can cost access even if the user entered the right credential. This is the fail-closed tradeoff. |
| Files | [Sector tags](../src/shared/storage/auth_store.c#L145) bind the volume, logical address and ciphertext. [Reads](../src/shared/security/vault.c#L235) authenticate before decrypting. Authenticated old data can return and unset flags can produce zeros. The design does not establish freshness or protect files a host has already read or modified. Treat logical passkey deletion and reset as reversible if old valid media exists. Revoke important credentials at each relying party. |
| Authorization | [Session access](../src/shared/security/session_access.c) ties mode to an unlocked vault. [The worker](../src/pico/device/commands.c#L354) independently gates administration. [FIDO verification](../src/pico/device/commands.c#L645) from locked state grants passkeys only. Reverification preserves scope. Read-only files deny private FIDO commands. These are software permissions around a shared VMK. |
| Approval and transport | [Prompt ownership](../src/pico/device/fido_adapter.c#L77), [button release](../src/pico/platform/buttons.c) and [generation checks](../src/pico/device/fido_adapter.c#L262) separate requests. Wheel repeats are limited to up/down in wheel entry. The displayed site ID is host-supplied. Physical approval cannot establish browser origin. |
| Lock and cleanup | [USB invalidation](../src/pico/device/usb_storage_bridge.c#L135) covers unplug, reset and suspend. [Port switching](../src/pico/device/usb_mux.c#L46) calls unmount. [Storage cleanup](../src/pico/device/usb_storage.c#L25) waits for outstanding work before wiping buffers. [FIDO close](../third_party/pico_fido/port.c#L146) clears tokens, keys and engine state. [Vault lock](../src/shared/security/vault.c#L59) wipes the session. The enrollment journal authentication key intentionally outlives lock. No claim of complete SRAM erasure follows from those explicit wipes. |
| Timeouts | [Worker expiry](../src/pico/device/session_timeout.c) takes precedence over queued activity. Successful nonempty reads and writes renew the timer, so an unattended connected host can keep file access alive. Display sleep does not lock. Consider a maximum time since local authorization for deployments where this is unacceptable. |
| Random generation | [CTR-DRBG](../src/shared/security/random.c) requests fresh entropy on each generation and latches failures, including all-zero, all-ones and repeated source blocks. [The hardware driver](../src/pico/platform/entropy.c) checks status and configuration. Host tests can check error handling but cannot estimate physical source entropy. |

## Validation record

Fresh out-of-tree builds used GCC 13.3.0 on the host, Arm GCC 13.2.1, Pico SDK `98a542c1a62fb549ffb5d66a3e5892b06276b670`, Mbed TLS `0bebf8b8c7f07abe3571ded48a11aa907a1ffb20` and TinyUSB `86ad6e56c1700e85f1c5678607a762cfe3aa2f47`. The [CI workflow](../.github/workflows/firmware.yml) gives the corresponding build recipes. The local build used the existing picotool package. This was not a reproducible-build comparison.

| Check | Outcome |
|---|---|
| Default host Release | 40/40 passed |
| FIDO-enabled Release | 54/54 passed |
| FIDO-enabled Debug with -O2, ASan and UBSan | 54/54 passed on both completed runs |
| Additional leak detection | 12/12 passed covering the vault, authority, enrollment, random source, session timeout, USB invalidation, UI, setup and four FIDO tests |
| RP2350 Arm product Release | Built for fuse_vault with UI, TFT, 32 KiB USB batches, MSC and FIDO. All cached FV_DEBUG options and USB debug CDC were off. USB profile inspection passed. |
| Standalone checks | Button diagnostics passed. USB scheduling regression check distinguished the original starvation case from the fixed implementation. TinyUSB transfer overlap and durable completion checks passed at 4096, 16384, 32768 and 65024 bytes under sanitizers. |

The optimized host results include 514 simulated page-program cuts, torn erases, OTP rotation, and restart checks. The FIDO reference client registered 512 resident credentials, checked the capacity limit, reopened the store, verified signatures, reused a deleted slot and reset the store. The interruption model covered 431 writes and four sync points for reset, 1,219 writes and seven sync points for 128 KiB migration, and 826 writes and seven sync points for 64 KiB migration. These counts describe the operations in the simulated fixtures. Physical media and USB event timing can differ.

Product ELF SHA-256 was `370e06a36cc494d44aa00676d6b966bfd86b496a72620469f86380b40d9c71ef`. This identifies only the local build. Test counts overlap. An initial sanitizer launch failed because a desktop library loaded before ASan. One rerun relaxed the ASan load-order check. The definitive run removed the desktop preload and used normal CI sanitizer settings. The separate leak checks ran outside process tracing because LeakSanitizer could not initialize under it. Leak checks detect lost allocations, not secrets retained in reachable memory.

## Before sign-off

1. Decide and enforce the FIDO policy rollback requirement. Add persistence and recovery coverage for policy changes independently of credential-data history.
2. Keep a bounded retry policy for high-assurance use. Require explicit acknowledgement of weaker configuration and irreversible final-attempt behavior.
3. Qualify real entropy, OTP revocation, flash power cuts, stack margin and residual memory on a sacrificial product board. Include the last allowed attempt, interrupted destruction and subsequent cold boot. Verify that both old and current media remain denied after destruction.
4. Exercise physical approval and rejection, dark-screen wake, port changes, eject, suspend and media removal during concurrent file and passkey use. Confirm fresh authorization and absence of stale replies. Follow the [hardware plan](ProductionReadiness.md).
5. Retain independent review of the USB stack, FIDO implementation, CBOR handling, cryptographic dependencies and release configuration. The existing host tests exercise selected behaviors under simulated timing. They cannot establish absence of parsing defects, data races, hardware leakage or third-party defects.
