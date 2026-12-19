# RP2354 device firmware

A fresh default build enables the local controls, display, USB mass storage
and FIDO HID. It enumerates as `Fuse Vault` with provisional USB ID
`cafe:4023`, MSC on interface 0 and FIDO HID on interface 1. Disabling
`FV_USB_FIDO` builds the MSC-only profile with ID `cafe:4024`. Core 0 services
USB and core 1 owns crypto, entropy, SD and device authority.

`FV_LOCAL_ACCOUNTS=ON` selects the experimental `cafe:4025` profile with
a keyboard HID on interface 2. The first save or import changes journal
compatibility. See [Local accounts](../../../docs/Accounts.md) before testing.
`FV_REQUIRE_SECURE_BOOT=ON` adds a pre-enrollment boot policy check for
[signed recovery rehearsals](../../../docs/SignedRecovery.md). Leave it off
on ordinary development boards. Both product options require the physical
UI and FIDO with the serial console disabled.

For automated account checks, the separate
[RAM-only image](../../../docs/HardwareBench.md#test-accounts-in-ram)
uses `FV_ACCOUNT_BENCH=ON`, USB ID `cafe:4026` and a vendor-defined HID
report. Its target excludes the physical SD and enrollment adapters.
The serial test driver can view screens and send button events. Never
use this image for real credentials.

`FV_USB_DEBUG_CDC=ON` includes the development serial console and its ASCII
command dispatcher. This profile retains `cafe:4022`, the product name
`Fuse Vault SECURITY DEBUG` and CDC interfaces 0 and 1. MSC and FIDO, when
selected, use interfaces 2 and 3. Use a separate build directory for each
profile. On a fresh configure, enabling the console alone adds it to the full
device. For the CDC-only bench profile, set `FV_USB_MSC`, `FV_DEVICE_UI` and
`FV_USB_FIDO` to `OFF` as in the example below.
All `FV_DEBUG_*` options require `FV_USB_DEBUG_CDC=ON`.

The product USB profile controls the interfaces advertised by the application.
Trusted boot, the choice of field-update policy and OTP access are tracked in the
[production plan](../../../docs/ProductionReadiness.md).

## Available bring-up tests

- Read-only OTP snapshots: all 64 pages' blank/programmed/all-ones/unreadable row
  counts, raw public lock rows, lock-read errors and current software locks.
- Laptop snapshot comparison: decoded permanent Secure/Non-secure/bootloader
  locks, key-selection settings, redundant-copy agreement and occupancy changes.
- TRNG-backed AES-256 CTR-DRBG, with built-in health checks enabled, source-error
  propagation, repeated/zero/all-ones block checks and fresh reseeding per request.
- Full envelope seal/unlock/wrong-credential timing at a chosen PBKDF2 count.
- Destructive SD test: create a two-layer AES/Camellia vault, unlock, write 1 MiB,
  lock/reopen/read/verify, change credential, reject the old credential, then
  reopen and verify all data using the new credential. Batches are 32 KiB.

The persistent path stores root/token in fixed application OTP pages and attempts/
header authority in an authenticated flash journal. See the
[allocation, record format and debug workflow](../../../docs/AI/v2-persistent-authority.md).
These operations are implemented and host-tested; physical OTP programming and
power-cycle verification remain pending. No automatic initial provisioning occurs.

The separate `vault-test` command still uses RAM-only enrollment and now refuses
an already provisioned device. All test credentials are public literals. No VMK,
root, token, entropy bytes or raw data-row contents are returned. The existing
benchmark image/protocol remains separate.

## Build and remove debug commands

```sh
cmake -S src/pico/device -B build-pico-security \
  -DPICO_SDK_PATH=/home/adam/pico-sdk -DPICO_NO_PICOTOOL=1 \
  -DCMAKE_BUILD_TYPE=Release -DFV_USB_DEBUG_CDC=ON -DFV_USB_MSC=OFF \
  -DFV_DEVICE_UI=OFF -DFV_USB_FIDO=OFF -DFV_DEBUG_OTP_INSPECT=ON \
  -DFV_DEBUG_ENROLLMENT=ON
cmake --build build-pico-security -j4
v1/firmware/build/_deps/picotool/picotool uf2 convert \
  build-pico-security/fuse_vault_security.elf \
  build-pico-security/fuse_vault_security.uf2 --family rp2350-arm-s --platform rp2350
```

The archived picotool is reused only as a build executable. An installed picotool
can be substituted. Source dependencies stay in V2 / the configured Pico SDK.

`FV_DEBUG_OTP_INSPECT` and `FV_DEBUG_ENROLLMENT` default **OFF**. The OFF build
excludes inspection and the prepare-flash/provisioning/create/check/change/wrong/destroy command
handlers; binary symbols and command strings were checked. Internal final-attempt
destruction remains enabled. This console-enabled image is a debug harness.
There are no arbitrary
OTP-row, raw-memory, secret-export or software-lock-change commands.

## First-run commands

Flash `build-pico-security/fuse_vault_security.uf2` using BOOTSEL, then reconnect
normally. Use its `/dev/serial/by-id/usb-Fuse_Vault_Fuse_Vault_SECURITY_DEBUG_...`
port (the tool validates the distinct USB VID/PID).

```sh
python3 src/host/tools/security_probe.py --port "$PORT" info
python3 src/host/tools/security_probe.py --port "$PORT" snapshot --out results/otp-before.json
python3 src/host/tools/security_probe.py --port "$PORT" rng
python3 src/host/tools/security_probe.py --port "$PORT" kdf --iterations 60000
python3 src/host/tools/security_probe.py --port "$PORT" vault-test --erase-sd
```

The last command destroys the SD layout: headers at LBA 0/8, metadata at 2064,
and 2,048 payload sectors. It leaves the private-object reservation untouched,
but the card's previous partition/filesystem layout is no longer usable. No writes
occur from info/snapshot/rng/kdf themselves. On boot, an enrolled device can finish
a previously pending final-attempt destruction; virgin devices are never enrolled
automatically.

The KDF command is a configurable timing diagnostic. Enrollment and the vault
self-test now use the agreed **60,000 iterations**; persistent header acceptance
bounds are exactly 60,000. Previous hardware timing measured about 1.40 seconds.

For persistent provision/create/power-cycle/check/rotation, follow the
[persistent workflow](../../../docs/AI/v2-persistent-authority.md#debug-workflow).
Capture a new snapshot after provisioning or advancement:

```sh
python3 src/host/tools/security_probe.py --port "$PORT" snapshot --out results/otp-after.json
python3 src/host/tools/security_probe.py diff results/otp-before.json results/otp-after.json
```

Snapshot files are created exclusively, so a baseline cannot be overwritten by
mistake. Diffs reject different device identities. An unreadable row/page is not
reported as blank, erased or securely destroyed. Occupancy is aggregate: programming
more bits in an already-programmed row may leave counts unchanged. Lock rows show
individual redundant copies so partial lock transitions can be seen. These tools
do not by themselves verify irreversible destruction or authorize an allocation.
Factory/boot/key-reserved pages must be identified before selecting application slots.
No data-row hashes are exported as an indirect secret fingerprint.

The protocol is bounded ASCII requests and JSON responses, one command at a time.
Malformed/oversized framing requires reconnect. A timeout does not retry a command;
a running SD test can continue after USB disconnect and erases its temporary keys
when it finishes. None of these commands is intended as a production host API.

## Entropy implementation and remaining work

`src/pico/platform/entropy.c` uses chain 0, sample period 400 system clocks and
normal VN/CRNGT/autocorrelation checks. Each 192-bit collection has a one-second
bound. A health failure or timeout aborts the operation. See
[RP2350 datasheet §12.12](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf)
and the [board comparison](../../../results/accounts-ram-20261219.md).
`pico_rand` is not linked or used. Mbed TLS CTR-DRBG consumes 48 entropy bytes for
initialization/reseeding and reseeds every generation request. Its standard
self-test runs before bring-up use. Diagnostics return status/timings only.

This development adapter still reports occasional health failures.
Qualification must cover temperature, clock and supply conditions, entropy
assessment and failure recovery policy. There is no fallback to
SDK PRNG, serial numbers, timers or test seeds on entropy failure.

The current allocation is a raw status mask on OTP page 3 and 228 token slots
on pages 4–60 (fresh token area), with no permanent device root. Flash offsets
0x1fe000–0x1fffff are reserved by both V2 firmware linker layouts. Commands recheck live
contents/permissions and verify writes. Permanent access locks are deliberately
unchanged during development. Hardware interruption testing, Secure access/debug
policy and protected RAM isolation are tracked in the
[production checklist](../../../docs/AI/production-checklist.md).

More passing RNG smoke tests show reliable integration, not entropy quality. We
rely on vendor source design and focus remaining checks on failure handling and
the intended board operating conditions.

## Current validation

[PR #1](https://github.com/lazerduck/fuse-vault/pull/1) merged on 2026-10-18.
Its final head passed 30/30 standard host tests and 44/44 full host/FIDO tests
under ASan/UBSan; full Pico firmware with UI, USB MSC and FIDO built successfully.
Physical OTP/ECC and interruption acceptance for this design remains pending.
See the [validation record](../../../results/otp-enrollment-20261018.md).

## Historical bring-up validation

The results below predate the token-only allocation and do not validate it.

- 19 desktop tests pass, also under ASan/UBSan. They include entropy failures,
  OTP inspection contracts, CLI wrong-device/debug-option guards, byte-cut journal
  failures, token lifecycle and a full vault pipeline using the persistent model.
- ARM builds succeed with both debug options enabled and both disabled. The debug
  ELF has 129,484 bytes BSS, including a 32 KiB worker stack and 32 KiB data buffer.
  Physical runtime stack verification remains a release task.
- [First hardware run, 2026-09-17](../../../results/security-bringup-20260917.md): five
  RNG diagnostics, three 60,000-iteration envelope timing runs and three complete
  SD lifecycle runs passed. Median unlock: 1.40151 s. This used the previous
  RAM-authority firmware; OTP snapshots matched and no OTP writes were performed.
- The new persistent image still needs flashing, real provisioning and power-cycle
  tests. Host failure injection does not prove physical OTP/ECC behavior.

## Reused-board initialization (2026-09-18)

The first persistent-image connection showed blank root/token OTP pages but a
failed authority open. No provisioning was attempted. The updated image adds
occupancy fields to `state` to distinguish stale flash from an OTP/read failure,
and an explicit `prepare-flash --confirm-device ID` command guarded by entirely
blank/readable enrollment OTP. See the
[hardware run record](../../../results/security-persistence-20260918.md). The cause
is not yet confirmed; a new flash is needed to run those diagnostics.

## Startup isolation image

`FV_DEBUG_STARTUP=ON` on the CDC-only bench build delays worker launch and authority recovery
until an explicit `START` command. This is diagnostic-only: it deliberately delays
pending-policy recovery and must not appear in production. Build output lives in
`build-pico-security-startup/`; journal reservation and OTP allocation are unchanged.

Use `python3 src/host/tools/security_startup.py --port "$PORT" boot` for core0 startup stage
and USB A/C sense inputs; `start` requests the worker. Neither unlocks. START runs
normal authority recovery, which can complete an already pending destruction.
Normal `security_probe.py` commands work after stage 14. Stages: 0 awaiting START,
1 core0 flash-lockout setup, 2 core1 launch, 10 worker entered, 11 worker lockout
ready, 12 authority adapter ready/open starting, 13 open finished/recovery starting,
14 worker ready. The existing USB mux selection/interlock remains unchanged.

### Automatic boot trace fallback

`FV_DEBUG_BOOT_TRACE=ON` requires `FV_DEBUG_STARTUP=ON`. This separate diagnostic
arms a five-second ROM BOOTSEL watchdog before SDK clock initialization and cancels
it when USB mounts. It records a tagged progress stage in watchdog scratch0. Other scratch fields
were unreliable across the ROM/load path and are no longer treated as trace data. Stages: 1 early runtime, 2 clocks returned,
3 main entered, 4 before TinyUSB init, 5 TinyUSB returned, 6 USB mounted;
7 early peripheral resets returned, 8 early USB power-down returned,
254 watchdog arming returned an error.
On a subsequent warm image load, BOOT exposes the previous trace only if its magic
matches. Do not unplug after a fallback: power loss clears the retained trace.
The watchdog cannot capture faults before its early hook executes. This is a
diagnostic mechanism, not a production recovery policy. It never starts the
worker, unlocks, provisions or changes the journal by itself.

Trace-only link wrappers also mark crystal oscillator entry/return (10/11),
system PLL (12/13), USB PLL (14/15) and voltage adjustment (16/17). They preserve
SDK calls and do not change clocks/voltages beyond the original initialization.
Observed tagged stage 8 on cold boot narrowed the failure to SDK clock setup.

Clock-switch/tick checkpoints: entry `20+2*clock_index`, return `+1`; tick entry
`60+2*tick_index`, return `+1` (SDK enum values). Trace-only `security_startup.py
--port "$PORT" reboot` requests a normal ROM restart and is accepted only while
stage 0 and START has not been requested. It does not run authority callbacks.
A software restart is useful for reproduction, not proof of physical cold boot.

## USB mass-storage bring-up

The `FV_USB_DEBUG_CDC` + `FV_USB_MSC` + `FV_DEBUG_SESSION` bench build exposes an existing encrypted
vault as a removable disk with CDC debug lock/unlock. See [USB_STORAGE.md](USB_STORAGE.md)
for the build, host commands, filesystem setup, lock behaviour and limitations.

## Device UI / full-card setup

See [DEVICE_UI.md](DEVICE_UI.md) for the firmware-owned framebuffer, GTK debug
viewer, physical D-pad, full-capacity initialization, failure policy settings and
USB-C-preferred mux. This build preserves existing volumes until explicit erase
and setup; it does not silently enlarge the earlier 1 MiB test vault.
