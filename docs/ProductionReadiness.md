# Path to production

**26 November 2026 · Pre-alpha.** The v3 bench board recovered as expected in three USB power interruption trials. It finished locked with enrolment slot 1 active. Development boards remain reflashable. Shipping still depends on trusted firmware, debug restrictions and a production OTP access policy. [Power interruption results](#power-interruption-results) · [Threat model](ThreatModel.md)

## Where we are

| Area | Evidence | What is still open |
| --- | --- | --- |
| Files and local controls | The debug board passed the storage smoke test across all three unlock modes. Host tests cover inactivity lock, key destruction settings and screen sleep. [Unlock modes](../results/unlock-modes-20261031.md) | Repeat the mode checks on the release candidate and verify physical approvals and inactivity expiry. |
| Passkeys | The maintainer reports trouble-free routine use across v2 and v3. Earlier board trials recorded registration, verified sign-in and reconnect. The current SD-backed implementation has 512 resident slots. [Board trial record](AI/v2-fido-progress.md#current-handoff) · [Storage implementation](../src/shared/fido/README.md) | Qualify interruption and sustained file transfers on the release candidate. Record browser versions, file hashes, prompt latency and peak stack/heap use. |
| Enrollment and data integrity | The current board recovered an empty enrolment after interrupted setup and completed setup in the same slot. Six host recovery tests passed, including OTP lifecycle and FIDO journal interruption. | Qualify interrupted attempt accounting, internal flash journal rollover, OTP programming and final-attempt destruction on hardware. |
| Hardware | The current unit is PCB v3 in the maintainer's Fusion-designed case. The supplied photo shows the assembled device powered and displaying its locked access menu. Revision L is the documented assembly in the repository's generated case series. [Case history](../CaseDesign/README.md) · [Board project](../circuit%20board/fuse-vault.eprj2) | Tie the release build and Fusion design revision to the physical unit. The firmware header still declares board revision 1 and marks card-detect polarity unconfirmed. [Board configuration](../src/pico/platform/boards/fuse_vault.h) |

## Power interruption results

Raw bench reports are retained locally. The summary below is not release qualification.

The Framework laptop switched the right-hand USB bays off for five seconds in each trial on the v3 test board. Each time, the same board reappeared locked and Linux reported zero media capacity before a fresh unlock or setup. The reports record the trigger and USB reconnection. The board and SD supply voltages were not measured.

| Operation in progress | Outcome on this board and card |
| --- | --- |
| File copy | The previously flushed 1 MiB control file retained its SHA-256. Of the 32 MiB copy in progress, the first 1 MiB was present and matched the source byte for byte. |
| SD formatting during setup | Slot 0 had already been erased. Slot 1 returned authenticated and empty at credential generation 0. Completing setup with the same pattern activated slot 1 at generation 1. A fresh unlock mounted the 7.33 GB volume read-write. |
| Passkey registration | The PC requested the cut 47 ms after observing a staged journal write. The host received no registration reply. After unlock, the original passkey signed a fresh challenge and the vault returned `NO_CREDENTIALS` for the second test site. |

The next proposed trial on this enrolment is interruption during a non-final unlock attempt. The open question is whether the charged attempt survives reboot. Other open cases include first-write metadata initialization, recovery of a committed passkey whose reply was lost, internal flash journal rollover, OTP provisioning and final-attempt destruction. [Attempt accounting](Setup.md#unlock) · [Storage checklist](AI/production-checklist.md)

## Interrupted setup on hardware

Fresh one-time programmable memory (OTP) provides **228 lifetime enrolment slots**, numbered 0 through 227. On this board slot 0 was destroyed and slot 1 is active, so **at most 226 future enrolments** remain. The bench did not inventory the other slots. Previously programmed or abandoned slots can reduce usable capacity. [Firmware allocation](../src/shared/security/include/fuse_vault/enrollment.h) · [OTP layout](KeyHandling.md#token-only-otp-enrollment)

On the test unit, confirm fresh setup locally, interrupt power during creation, then reconnect with the same card. Before retrying, record the firmware hash, PCB revision, last screen before unplugging, first screen after reboot and whether the host gained any access. The progress display tracks storage formatting, which follows OTP provisioning. A manual pull with unknown timing is evidence for interrupted setup. Evidence for a particular OTP transition needs an observed phase. [Setup implementation](../src/pico/device/commands.c) · [Display progress](../src/pico/device/device_ui_adapter.c)

| Where power failed | Expected outcome with the current token-only firmware |
| --- | --- |
| Before the slot was marked started | Explicit setup can use that blank slot. |
| After the slot was marked started, before it was marked ready | The device stays locked. The next explicit setup revokes and burns the unfinished slot before allocating a fresh one. |
| After the slot was ready | A valid empty journal lets setup restart vault creation with the same token. If vault creation already committed, the device returns locked and the test credential should unlock it. An unreadable or inconsistent enrollment must deny access. |

Record whether a subsequent explicit setup or unlock succeeds. If access is denied unexpectedly, preserve the board and card state for diagnosis before attempting another setup. An automatic replacement enrollment or an unlocked partial vault is a failure. [Enrollment state machine](../src/shared/security/enrollment.c) · [Interrupted setup](Setup.md#interrupted-setup-and-destruction)

### PC-driven bench tests

On November 26 the Framework Laptop 13's right-hand controller was disabled for five seconds and restored. The same vault disappeared at USB address 2 and returned at address 3. Both right-hand bays share that control. Use one power source and measure the supply at the board and SD card once before recording electrical power-loss results. A processor-only restart would be a separate trial; the current reboot command is confined to the startup diagnostic. [Framework controller documentation](https://github.com/FrameworkComputer/framework-system/blob/main/EXAMPLES_ADVANCED.md#pd) · [Existing reboot command](../src/pico/device/usb.c)

The Linux probe identified the locked board on USB path `5-1`. The storage smoke test resumed from a flushed 4 MiB file after an earlier host I/O error. Its SHA-256 matched after eject and after a USB power cycle. Read-only mode rejected a write, and passkeys-only mode exposed no file medium. [Runbook](HardwareBench.md)

On 26 November the slot 1 board registered a test passkey and signed fresh challenges before and after a physical USB unplug. It returned locked on reconnect. Rejection, host cancellation and denial in read-only mode passed. When Linux requested eject during a pending sign-in, it reported an eject error, but the vault locked, exposed zero media capacity and returned no signature during the five-second observation.

| Scenario | What the runner checks | Bench coverage |
| --- | --- | --- |
| Reconnect and unlock modes | The same serial returns locked. Full access permits file writes and passkey use. Passkeys only exposes no file medium. Read-only files permits reads and rejects writes and private FIDO requests. | Unattended on the debug image. |
| File durability and eject | Write a known file, flush and eject, then unlock, remount and verify its hash. Repeat after a port cycle. | Unattended with a test volume. |
| Passkey lifecycle | Register a test passkey, verify a fresh sign-in signature, cycle and verify another signature. Reject and cancel prompts separately and check that neither returns a signature. | Unattended with debug input. Repeat physical approval and rejection on the product image. |
| Live session cleanup | Lock with a request pending and check that no stale private reply is accepted. Let the one-minute inactivity timer expire both while idle and with a passkey prompt pending. Check for fresh authorization. Keep the file volume unmounted for the idle test. | Unattended. The timer tests take real elapsed time. |
| Files and passkeys together | Sign in during a sustained file transfer. Record prompt latency, verify the signature, then reopen and hash the file. | Unattended. Requires coordinated USB storage and FIDO clients. |
| Interruption during file or passkey writes | On disposable media, cycle during a file copy and, separately, during test passkey registration. Check locked recovery and record the actual file and credential outcomes. An interrupted FAT write can leave a partial file or damage the filesystem. A registration can commit before the host receives its reply. | Both trials are scripted. The passkey trial triggers on a staged journal write, checks the original credential, and looks up the interrupted registration. The FIDO journal model also covers interrupted commits. [Bench runbook](HardwareBench.md) · [File write guarantees](FileStorage.md#completing-writes) |
| Fresh setup, attempt accounting and destruction | Observe recovery after interrupted setup. Check that a charged wrong attempt persists across reconnect. On a sacrificial enrollment, verify that final destruction survives restart and the old vault stays inaccessible. | SD formatting during setup is scripted on an explicitly selected sacrificial board. Physical attempt-accounting and final destruction still need dedicated trials. Stop for review before re-enrolling. Fresh OTP has 228 slots. The existing host simulations cover exhaustive cut points and exhaustion. [Enrollment evidence](../results/otp-enrollment-20261018.md) |
| Physical behavior and shipping image | Check actual screen sleep, wake-only first press, port switching, suspend/resume and SD removal or swap. Replay core file and passkey checks on the product image. | PC can time, hash and verify signatures. A person operates the product buttons, checks the display and moves cables or cards. |

Run the coordinator as the desktop user with normal access to the serial, HID and test volume. Give only a small power helper administrator privileges to cycle the right-hand pair and restore it on error. Bind the run to the board serial and its disk, rediscover both after reconnect, and discard queued button presses. Record the firmware digest, scenario, observed progress and outcome. Save file hashes, signature results and timings; keep credential-entry screens and test secrets out of the report.

## Release-candidate regression checks

Repeat the following on the exact shipping candidate and supported hosts. The November image provides a known comparison point. Record firmware hash, board, enclosure, SD model and host/browser versions alongside each result. [November firmware and checksum](../dist/firmware-20261101-screen-sleep/README.md)

1. **Cold boot on USB-A and USB-C.** Confirm locked startup and local input/display on each port. Starting from an unlocked Passkeys only session each time, test port switching, suspend/resume and unplug/reconnect separately. Each event must end the session. One older sample failed cold start, so record which physical unit passed or failed. [Earlier cold-boot comparison](../results/boot-state-comparison-20260920.md)
2. **Exercise all three modes.** In Full access, write a test file, eject, reopen and verify its hash. Register and sign in with a test passkey. In Passkeys only, verify sign-in and absence of file media. In Read-only files, verify the file hash, host write rejection and refusal of private FIDO operations. [Mode acceptance sequence](../results/unlock-modes-20261031.md#board-acceptance-after-flashing)
3. **Lock with work pending.** Set the one-minute inactivity timer and start a fresh session after saving. Test idle expiry in Passkeys only and in Full with host automount disabled. USB eject itself locks the vault, so use a quiet, unmounted session for the countdown. Check expiry during a pending FIDO prompt, wake-only input, and display preference persistence after power removal. Finally, transfer a file while using a passkey, then verify its hash. [Security-settings checks](../results/security-settings-20261101.md#v3-board-checks) · [Screen checks](../dist/firmware-20261101-screen-sleep/README.md)

Link dated results from `results/` here. For each failure, record the observation and who will investigate it.

## From bench prototype to pilot

1. **Verify the product USB configuration on a host.** The product build exposes mass storage and FIDO. The development serial console requires `FV_USB_DEBUG_CDC=ON` at build time. Confirm real USB enumeration and local setup, storage and passkeys on the candidate. The packaged November 1 image predates this flag. [USB descriptors](../src/pico/device/usb.c) · [Build profiles](../src/README.md#build-entry-points)
2. **Choose and qualify a firmware policy for enrolled units.** A fixed-release pilot can omit a field updater. Specify which image may boot, close alternate boot and debug paths, and document how a unit is replaced if a firmware fix is needed. A field-updatable product also needs an update signing policy, downgrade protection and recovery from an interrupted update. In either design, preserve attempt accounting and demonstrate enrollment and revocation under the final OTP permissions. The current adapter rejects nonzero page-lock settings. [OTP adapter](../src/pico/platform/authority.c) · [Product security scope](ThreatModel.md#trusted-components-and-remaining-protections) · [RP2350 secure boot](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf#page=817)
3. **Qualify failures on hardware.** Cut power on sacrificial media and enrollments during provisioning, final-attempt destruction, journal rollover, file writes and FIDO commits. Check SD removal and swaps. Record the cut point and reboot outcome. Interrupted operations must never restore attempts, revive a revoked token or release unauthenticated data. Verify FIDO journal recovery, flash wear budget, peak memory under load and entropy-source behavior across the intended operating range. Repeat affected checks on the sealed configuration. [Enrollment sequence](KeyHandling.md#token-only-otp-enrollment) · [File write semantics](FileStorage.md#completing-writes) · [Entropy qualification](Randomness.md#remaining-validation)
4. **Build and screen a pilot unit from the release package.** Review crypto, authorization, sensitive-buffer cleanup and upstream FIDO changes. Bind the PCB, bill of materials, enclosure, provisioning procedure, toolchain, source and firmware digest to one revision. Include licensing and notices, supported hosts, update compatibility and recovery limits. A second builder should be able to produce and test a unit from those inputs and record its results without secrets. [FIDO dependency review](../third_party/pico_fido/README.fuse-vault.md) · [Key-wrap provenance](../third_party/nettle_keywrap/README.md) · [Fabrication inputs](../CaseDesign/source/)

Use the current v3/Fusion assembly and 32 KiB USB buffers as working baselines. Let measured failures drive buffer, cipher or case changes. Alternative styling, a smaller PCB and new recovery features can stay in the improvement backlog unless selected for the first product. The agreed scope already permits loss of availability and replay of historical file/FIDO data. [Improvements](Improvements.md) · [Threat model](ThreatModel.md#availability-and-data-history)

### Firmware after provisioning

**Current decision.** Development boards stay reflashable. Defer permanent boot and debug restrictions and the choice of a field-update policy until pilot release planning. The USB console build flag can be tested independently on these boards.

The RP2354 boot ROM can authenticate firmware against the fingerprint of a signing key in OTP. A trusted key can authorize more than one image. The 2 MiB flash inside the package is rewritable, and the vault needs to keep writing its attempt journal there. A fixed-release design must establish which executable can run and close the other supported routes for loading code. [RP2350 datasheet, secure boot](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf#page=817) · [RP2354 in-package flash](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf#page=1330)

For a fixed-release pilot, flash and verify the candidate, then seal the unit during manufacturing before enrollment. One design for accepting a single release is to trust only a key dedicated to that release, sign only that image and destroy all copies of its private key. Test the sealing design on a spare board. A later firmware fix requires replacement hardware. While the old vault works, the owner can copy files and register new passkeys with their services. Recovery after device failure depends on backups and account recovery arranged separately.

If field updates are selected, retain a protected signing key and design an explicit update path. Verify the signature and version before execution, recover from a power cut, and preserve the enrollment and attempt journal across the update. The product USB console flag is independent of either firmware policy.

This branch includes an optional startup guard and an [offline signed-image
and recovery rehearsal](SignedRecovery.md). It leaves the development-board
policy unchanged. Manufacturing and physical repair are still unqualified.

### Reviewing a pilot candidate

Record the source revision and candidate UF2 digest. For each review below, record the reviewer, evidence and any unresolved finding against that same revision.

| Review | Evidence to keep |
| --- | --- |
| Authorization and cleanup | Follow a [file read](../src/host/tests/usb_storage_bridge_tests.c) from local unlock through disconnect, and a [passkey request](../src/host/tests/fido_adapter_reference_tests.py) through local approval, cancellation and timeout. Identify where both cores discard keys, plaintext and pending replies. Link the relevant tests and any gaps. |
| Cryptography and dependencies | Have a second reviewer check key derivation, wrapping, sector authentication and verification before plaintext release. Compare the bundled Pico FIDO code with upstream security fixes. Record versions, findings and applicable distribution notices. |
| Pilot handoff | Have a second builder use the recorded source, SDK and toolchain to produce a candidate and run the acceptance checks. Include the firmware policy, supported hosts, provisioning procedure and limits on recovering files and passkeys. |

## Verification baseline

The default Release host suite now includes the encrypted snapshot lifecycle and migration tests. The repaired PR passed 35/35 default and 48/48 FIDO-enabled Release tests and merged into `main` as `50785e6` on 20 November. [PR #5](https://github.com/lazerduck/fuse-vault/pull/5)

- At the previous revision `b2edf88`, the default host suite passed 34/34. All 48 FIDO-enabled host tests passed in both the ordinary and ASan/UBSan builds, including the 512-slot reference and exhaustive journal interruption tests. Leak detection was disabled.
- On November 20 the earlier Release image rebuilt with Pico SDK 2.3.0, Arm GCC 13.2.1, and all seven `FV_DEBUG_*` flags off. Its UF2 differed from the November 1 package by two embedded build-date bytes. The record contains both hashes. [Packaged image](../dist/firmware-20261101-screen-sleep/README.md)
- The standalone button and TinyUSB scheduling checks pass with their storage-header include path restored. The generated MSC driver passed ASan/UBSan at 4,096, 16,384, 32,768 and 65,024 bytes per buffer. These checks run separately from CTest. [Button check](../src/host/tests/button_diagnostic_tests.py) · [Scheduling check](../src/host/tools/test_usb_task_budget.py) · [Driver check](../src/host/tools/test_usb_pipeline_driver.py)

The [CI workflow](../.github/workflows/firmware.yml) runs the host suite, FIDO-enabled sanitizer tests, standalone USB and button checks, and both full firmware profiles. It inspects the linked USB descriptors and archives the product UF2 with its digest, build inputs and test reports. Use the artifact from a passing run for the bench checks and record its digest with the results. [Build entry points](../src/README.md#build-entry-points)
