# Fuse Vault hardware checks

19 December 2026 · one RP2354 board on Linux · Pico SDK 2.3.0 · Arm GCC 13.2.1

## Outcome

The [final on-board run](accounts-ram-20261219.txt) passed all **20 checks in 352.2 seconds** using the 400-clock RAM test image. The Linux kernel recorded no further USB resets on this port from 15:36 UTC through the final checks. The earlier SD warning was reproduced in a build with no SD driver. The chip had reported a random source failure. The new error message distinguishes the two conditions.

**Keep this board for development.** The physical SD read checks passed, but the random source still raised a warning in four of 2,048 trials under USB load. The firmware withheld the affected output and locked the vault when this happened during an HOTP operation.

After the tests, the board was flashed with the normal Accounts build from `63135eb` on `codex/vault-authenticator-features`. Before copying the UF2, the application payload was checked against the linked binary. It ended at `0x1007fb00`, below the journal at `0x101fe000`. The board returned as `cafe:4025`. The device, configuration and both HID descriptors matched the compiled image. This verifies the USB profile without reading back the full flash.

Linux detected the keyboard and no serial test port. The RAM test runner refused the normal device. A public FIDO query reported FIDO 2.1, local user verification and both `hmac-secret` and `hmac-secret-mc`. The vault stayed locked with zero visible sectors before and after that query.

## Physical card and random source

The card initialized on all 16 attempts. All 1,024 pairs of eight-sector reads matched across four standalone boots. Each pass sampled 64 locations from the beginning to the end of the card. The check returned counts only. It made no writes to the card and never mounted a filesystem.

The board did record failures of its hardware random source. Each trial started a fresh driver instance and requested up to 16 blocks. The first failure stopped that trial. Each run contained 256 trials. The counts below refer to interrupted diagnostic trials. They do not measure the rate of account failures.

| Sampling interval | Before USB startup, two runs | Two cores with USB active, eight runs |
| --- | --- | --- |
| 100 clocks | 116 of 512 | 10 of 2,048 |
| 400 clocks | 0 of 512 | 4 of 2,048 |

The development build now samples every 400 clocks. The [RP2350 configuration guidance](https://cdn.sparkfun.com/assets/0/7/7/c/4/rp2350-datasheet.pdf#page=1200) describes the trade-off between collection time and failures. A batch of 256 trials under USB load took 9.45–9.67 seconds at the longer interval, roughly four times as long as before. The check is a separate diagnostic and does not run on normal startup.

All four USB-active warnings at 400 clocks were continuous-test flags. No trial timed out. The two applications differ in timing and activity, so this comparison cannot attribute the change to USB alone. One board at one workstation cannot establish entropy quality or a production failure rate. Keep this build for development pending qualification.

[Per-run counters](accounts-ram-20261219.json) · [Test procedure](../docs/HardwareBench.md#check-the-sd-connection-and-random-source)

## Scope

The isolated image ran on the physical board with CDC screen and button controls. Its SD, enrollment and flash-journal adapters used temporary RAM. Two separate vaults ran in sequence. The build used the real USB stack, screen renderer, entropy source, vault authentication, account storage, encryption, FIDO engine and journal code. The test FIDO volume on vault A was 32 KiB. Vault B was the transfer peer.

The host received eight-byte HID key reports on a vendor-defined interface. Linux created no input keyboard for the diagnostic image. The automated tests used only dummy values and synthetic credentials. No test text was typed into a desktop application.

## Checks on the board

| Area | Observed result |
| --- | --- |
| USB | All four descriptors matched the compiled image. The board exposed writable and read-only scratch storage in the corresponding modes. Files stayed hidden in passkey and account sessions. |
| Passwords | Cancelling the first save made no writes. Manual entry, 24-character generation, duplicate rejection, reveal, cancellation, UK and US key reports and re-lock passed. |
| HOTP | All ten published six-digit examples and two independent eight-digit values matched. An invalid seed and duplicate seed were rejected. Both cancellation and confirmation of deletion passed. A failed sync locked the vault and the next unlock resumed at the committed counter. |
| Transfers | Linux mounted the 64 KiB RAM disks. The two displayed codes matched across vaults. Sealed output was read-only. A changed file gave a different code and failed authentication. Original and generated passwords matched after import and re-lock. HOTP did not transfer. Re-import wrote nothing. |
| PRF | Both resident and non-resident credentials passed creation, ES256 signature verification, two salts, independent exchanges, re-lock, protocol versions 1 and 2 and refusal. Private commands were denied in Accounts. |
| Boot policy | The hardware did not meet the combined secure boot and debug-disable policy. The guarded image was built and the signing and verification tests passed offline. No boot or debug fuses were changed. |
| Expiry | A revealed value cleared after 20 seconds. The old approval was rejected. After 120 seconds without input, the receiver locked and withdrew the USB drive. |
| Account capacity | Changing the disposable unlock pattern preserved a saved password and the HOTP counter. The catalog had 32 accounts after locking and reopening. A 33rd addition was rejected without a storage write. |
| Forced faults | Separate random source and storage sync failures withheld the HOTP code, locked the vault and showed distinct errors. The failed random request wrote nothing. After both faults the next code still matched the expected counter. |

## Issues seen during testing

- The initial RAM fixture started with zero-filled simulated flash. It now initializes to the erased value. An early dual-vault setup failure did not recur during 25 consecutive creation and switching checks. That early build did not record enough detail to identify the cause.
- USB reset on several early runs. A regression test reproduced a fault in which cleaning a finished data transfer could erase a new USB command. Commit `38bae99` wipes and releases the data before the driver reuses the buffer. The runner also waits for Linux to finish scanning before withdrawing a disk. The tiny four-sector scratch volume can generate partition-scan warnings. The real SD card is separate.
- A repeat at 100 clocks stopped during a six-digit HOTP reveal. The board reported one source error with hardware status `0x04` after three accepted blocks. This is the chip's continuous random number generator check, documented in the [RP2350 register table](https://docs.sparkfun.com/SparkFun_Thing_Plus_RP2350/assets/component_documentation/rp2350-datasheet.pdf#page=1204). The original UI displayed `STORAGE ERROR / CHECK SD CONNECTION` even though this image had no SD driver. The board was locked. After a fresh test unlock, the value matched counter 6.
- The corrected firmware reports `RANDOM SOURCE ERROR` with detail `-7`. Storage errors still carry detail `-3`. The hardware health checks are unchanged. No automatic retries or fallback random source were added. A second real event at 100 clocks showed the corrected label, left no displayed value and resumed at counter 8 on the next test unlock. The physical cause remains open.

![Actual device display after a random source failure](accounts-ram-20261219.png)

## Host verification

An isolated source snapshot omitted unrelated dashboard and setup edits. The default Release suite passed 44/44 tests. The FIDO-enabled build passed 62/62 in Release and 62/62 with AddressSanitizer and UndefinedBehaviorSanitizer. These suites overlap. All five USB profiles passed the binary checks. Both signed recovery tests passed offline. The actual TinyUSB driver passed the command and status lifetime checks at 2,048, 4,096, 16,384, 32,768 and 65,024 bytes per buffer. The scheduler and button tests also passed.

## Firmware

The release and diagnostic images use different USB IDs. Their SHA-256 hashes identify the UF2s used on this board.

| Image | Development USB ID | SHA-256 |
| --- | --- | --- |
| Accounts with no serial console | `cafe:4025` | `1590f4e2f521d77adf20361cbf556b48ff86f39ce1fbd0ea8721b06d033db644` |
| RAM test with serial console | `cafe:4026` | `afee225fecfcfd59e24391d6cad56c583ec626869e42f9467191f7717e32236c` |
| Standalone SD and source checks | `cafe:4027` | `00a3820f858e6dcb0f568aef5347dc7338223cd58f27849a8dc5ec326e1abd16` |

## Limits

This was a functional test with one physical board. It did not cover two simultaneous boards, OS text entry into a focused application, interrupted physical writes, long-term flash endurance or secure boot enforcement on a provisioned chip. The first persistent account save or import changes compatibility with older firmware. The device asks for confirmation before that change. The one-time code feature uses HOTP. TOTP remains out of scope until the device has a reliable source of time.

See [hardware test instructions](../docs/HardwareBench.md#test-accounts-in-ram) and [local account usage](../docs/Accounts.md).
