# Run the USB hardware bench

The Linux runner drives the normal menus on a debug build and checks the result through USB mass storage and FIDO HID. Start with `probe`, then `smoke` on an enrolled test unit. Choose the interrupted-setup trial separately on a sacrificial board. The runner performs each selected scenario once. [Runner](../src/host/tools/vault_bench.py)

The 26 November board record gives the outcomes of the interrupted file copy, setup and passkey registration, with links to the individual runs. [Power interruption results](ProductionReadiness.md#power-interruption-results)

## Test accounts in RAM

Use this profile to exercise the [account features](Accounts.md) without a
real unlock or a first save to an existing enrollment. Flashing replaces the
application. Keep the previous compatible UF2 for restoration. Never enter
real credentials or use this build with a real account.

```sh
cmake -S src/pico/device -B build-account-test -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DPICO_SDK_PATH="$PICO_SDK_PATH" -DFV_ACCOUNT_BENCH=ON -DFV_LOCAL_ACCOUNTS=ON \
  -DFV_USB_DEBUG_CDC=ON -DFV_DEBUG_SCREEN=ON -DFV_USB_IO_BYTES=2048 -DFV_CIPHERS_RAM=OFF
cmake --build build-account-test
python3 src/host/tools/test_usb_profile.py build-account-test/fuse_vault_ram_test.elf --account-bench
```

Flash `build-account-test/fuse_vault_ram_test.uf2` in BOOTSEL. Wait for
`Fuse Vault RAM TEST` (`cafe:4026`). Leave the board plugged in. Use a trusted
Linux host with Python 3, python3-fido2, access to the serial and hidraw
devices, and desktop permission to mount removable media with UDisks.
Disable automatic mounting of these test volumes. Substitute the physical
USB port shown by the first command below.

```sh
grep -l '^4026$' /sys/bus/usb/devices/*/idProduct
/usr/bin/python3 src/host/tools/account_bench.py --port 5-1
```

The runner creates two temporary vaults, visits each with a public test
pattern, and checks the on-board UI, password generation, HOTP, PRF and
encrypted backup. During transfer it mounts only the identified 64 KiB
temporary drives, compares the displayed codes and unmounts before each
approval. It exercises failures of the random source and storage sync, changes
a disposable unlock pattern, fills all 32 account slots and spends just over
two minutes on real-time expiry checks. The two deliberate failures briefly
show **RANDOM SOURCE ERROR** and **STORAGE ERROR**. Each must lock the
vault and withhold the HOTP value. A successful run ends locked. If a run stops early,
unmount any remaining temporary drive and reconnect to discard the fixtures.

The image excludes the physical SD and device authority drivers. It uses the
board's entropy source, two simulated OTP and flash journals, four logical
file sectors per vault, and a reduced 32 KiB FIDO store with RAM for 16
redo entries on vault A. Vault B is the transfer peer. The worker still performs encryption, authentication
and journal operations. Test input comes from CDC. An eight-byte vendor HID
report lets the runner check key presses and releases without creating a
desktop keyboard. The USB profile check rejects a keyboard usage or a
persistent storage driver in this image. The bench reports whether the
device meets boot policy and never changes that policy.

Run the same source check as the standalone application below with both
cores and USB active by using `account_bench.py --port 5-1 --health` on a
locked RAM test board. This separate check does not create a vault. An
unsuccessful hardware trial makes the command exit with a nonzero status.

After testing, put the locked test board back into BOOTSEL and flash the
previous compatible image. The following command only requests BOOTSEL.

```sh
/usr/bin/python3 src/host/tools/account_bench.py --port 5-1 --bootsel
```

## Check the SD connection and random source

This standalone application runs once per boot on the Fuse Vault board.
Connect only USB-C. Keep a compatible application UF2 ready for restoration.
The check runs before USB appears, with the display dark. It does not unlock
or mount a vault. The SD check initializes the card four times and compares
two reads of eight consecutive sectors at 64 locations per pass. No sectors
are written. The hardware random source runs 256 independent trials of up to
16 blocks each. A health error ends the current trial. A timeout stops the
test. Only aggregate results are available over USB.

```sh
cmake -S src/pico/board_check -B build-board-check -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DPICO_SDK_PATH="$PICO_SDK_PATH"
cmake --build build-board-check
```

Flash `build-board-check/fuse_vault_board_check.uf2` in BOOTSEL. Wait for
`Fuse Vault IO CHECK` (`cafe:4027`). Replace the example port with the one
identified by the first command.

```sh
grep -l '^4027$' /sys/bus/usb/devices/*/idProduct
/usr/bin/python3 src/host/tools/board_check.py --port 5-1
/usr/bin/python3 src/host/tools/board_check.py --port 5-1 --bootsel
```

The JSON field `ok` acknowledges the command. Check `sd_ok` and
`rng_failures` for the independent results. The second invocation returns
the same counters and requests BOOTSEL, even
if a check failed. Flash the compatible application. The sampled reads do
not test writes or power loss, and these short health checks cannot establish
entropy quality. Use the separate procedures below for durability tests on
a sacrificial device.

## Prepare the fixture

1. Build the bench image, or download `fuse-vault-bench-<revision>` from a passing firmware CI run. Flash it using the normal BOOTSEL procedure. Keep the existing boot and OTP permissions. Record the UF2 digest, board revision and SD model with the run. [Firmware build](../src/pico/device/README.md)
2. Use a dedicated vault and SD card, with the vault as the only load on the two right-hand bays of the tested Framework Laptop 13 AMD Ryzen AI 300. Plug the vault directly into the verified bay, supply its power only from USB, and keep the laptop charger on the left. Both right-hand bays switch together. Install the root-owned power helper on the bench host. [Power helper installation and restoration](../src/host/tools/bench_power_cycle.md)
3. Run from a Linux desktop account with access to the debug serial and hidraw interfaces and permission to mount and eject removable storage through UDisks. The host tools use Python 3, `lsblk`, `udisksctl` and `busctl`. The passkey scenarios use `python3-fido2` and `python3-cryptography`. Close the framebuffer viewer and other vault clients.
4. For the enrolled scenarios, start at the locked home screen with an unmounted vault and a known **test direction pattern**. The runner checks `FV_BENCH_PATTERN`, then the selected board's saved pattern, then prompts without echo. A wrong pattern can consume an attempt. The runner stops after an unsuccessful submission. Prepare `expiry` by setting the inactivity lock to one minute on the unit.

From the repository root, build the debug image in a separate build directory with the project's Pico SDK and picotool available.

```sh
cmake -S src/pico/device -B build-bench -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DPICO_SDK_PATH="$PICO_SDK_PATH" \
  -DFV_USB_DEBUG_CDC=ON -DFV_DEBUG_SCREEN=ON -DFV_DEBUG_BUTTONS=OFF \
  -DFV_DEVICE_UI=ON -DFV_TFT_DISPLAY=ON -DFV_USB_MSC=ON -DFV_USB_FIDO=ON
cmake --build build-bench
python3 src/host/tools/test_usb_profile.py build-bench/fuse_vault_security.elf --debug-cdc --debug-screen
```

## Run a scenario

Substitute the **test board's** USB serial. Store passkey records and reports on the PC. A report path must be new. The example creates a new results directory for each run.

```sh
serial=YOUR_16_HEX_TEST_SERIAL
runner=src/host/tools/vault_bench.py
run_dir=$(mktemp -d)
record="$HOME/fv-bench-$serial-passkey.json"
/usr/bin/python3 "$runner" probe --device "$serial"
sudo -v
/usr/bin/python3 "$runner" smoke --device "$serial" --report "$run_dir/smoke.jsonl"
```

If a host error interrupts `smoke` after `file_synced`, keep that report. Once the vault is locked, run `smoke` with `--resume-smoke "$run_dir/smoke.jsonl"` and a new `--report` path. The runner reopens and verifies the original file before continuing the mode and power checks. It removes the file only after the final hash matches.

To remember a development board's pattern on this PC, save its 8–64 U/D/L/R letters in `.bench-local/<UPPERCASE-SERIAL>.pattern` at the repository root. Git ignores this directory. This Bash snippet creates a private plaintext file and prompts without echo. After changing the vault's pattern, update the corresponding file before the next test. New-enrolment trials take their pattern from the environment or prompt.

```bash
(
  set -e
  umask 077
  install -d -m 0700 .bench-local
  read -rsp 'Enrolled test pattern (UDLR): ' pattern
  echo
  printf '%s\n' "$pattern" > ".bench-local/${serial^^}.pattern"
)
```

Only the installed power helper uses sudo. Refresh the sudo ticket immediately before any scenario that switches the bays. The runner checks the helper, bay, charger and mount before sending the first key. A missing ticket or an unexpected board stops the test. Add `--firmware path/to/image.uf2` to record the supplied file's SHA-256. Confirm the flashed image separately.

| Scenario | Invocation after `"$runner"` | Evidence |
| --- | --- | --- |
| Inspect | `probe --device "$serial"` | USB identity and address, disk and mounts, active UI mode and enrollment status. Sends read-only queries. |
| Modes and file durability | `smoke --device "$serial"` | Full-mode write and flush, eject-to-lock, SHA-256 and write rejection in read-only mode, empty disk in passkeys-only mode, locked reconnect and a final hash. Removes its verified test file. |
| Passkey lifecycle | `passkeys --device "$serial" --record "$record"` | Creates one test passkey if its host record is absent. Verifies signatures before and after a power cycle, rejection and host cancellation, cancellation of a pending sign-in on eject, and private-operation denial in read-only mode. Reuses the same record on later runs. |
| Concurrent file and passkey | `mixed --device "$serial" --record "$record" --mib 32` | Elapsed time until approval is visible, copy progress at that point, a verified signature, and a post-eject file hash. Reports inconclusive if the copy finished too early. |
| Inactivity lock | `expiry --device "$serial" --record "$record"` | Two real one-minute intervals in passkeys-only mode. Checks idle expiry, then expiry while a sign-in is awaiting input, the cancellation response and locked media. |
| Power loss during a copy | `interrupt-copy --device "$serial" --disposable-media --mib 32` | Flushes a 1 MiB control file, starts the second file and requests a cut after its first confirmed chunk. On read-only reopen, checks the control hash and records the interrupted file's presence, length and whether its readable bytes match the source prefix. Keeps the recovered files for inspection. |
| Power loss during passkey registration | `interrupt-passkey --device "$serial" --disposable-media --record "$record" --trial-record "$trial"` | Verifies the existing passkey, registers once for a new test site and requests a USB cut when firmware reports a staged journal write. After locked reconnect, checks the first signature and looks up the second credential through FIDO resident discovery. |
| Power loss during setup | `interrupt-format --device "$serial" --sacrificial-board --disposable-media` | Starts normal setup on a virgin board, an authenticated empty enrolment or a board with a verified completed erase. Requests a cut when the SD formatter reports progress. Checks the recovered enrolment, token slot, locked firmware and zero Linux media capacity. If creation already committed, verifies the credential and reports the trial as inconclusive. |

To reuse an active test board, add `--erase-enrollment-slot N` with its current slot index. This permanently revokes that enrolment and access to its files and passkeys. The runner unlocks Full access, unmounts the volume, uses **Erase and set up**, and verifies destruction of the named slot. It then submits ordinary setup with the same selected pattern. A replacement enrolment uses another one-time slot. The report records the observed formatting event and the enrolment state after the single power cycle.

During a pending passkey prompt, the current firmware can accept a lock request while returning a SCSI error to the PC and discarding the HID reply. The passkey scenario records the host's eject result, checks locked firmware and empty Linux media, and watches for five seconds for an unexpected signature. Host cancellation and inactivity expiry each require their explicit CTAP cancellation response.

For `interrupt-passkey`, flash the bench build with the `registration_saving` indicator and run from the desktop terminal with the installed USB power helper and a current sudo ticket. Use the existing first passkey's public record and a new path for `trial`. The runner saves the new site's name and account ID before registration. Reusing that path with `--inspect-only` checks both passkeys again without another registration or power cycle.

The firmware reports a live save after a journal write has been staged and before that commit returns. The PC requests a cut upon observing it. If the firmware finishes first, the report records an inconclusive trial. A successful registration reply supplies the public key for checking the second signature. If the reply was lost, discovery can still identify the account, but independent verification of its signature requires the public key. An acknowledged registration that disappears or a first passkey that no longer verifies is a failure.

To run the four routine checks together, set the one-minute timer and save the pattern for the enrolled board first. This Bash snippet saves a report for each scenario and stops at the first failure or inconclusive run.

```bash
(
  set -e
  sudo -v
  for scenario in smoke passkeys mixed expiry; do
    /usr/bin/python3 "$runner" "$scenario" --device "$serial" --record "$record" \
      --report "$run_dir/$scenario-suite.jsonl"
  done
)
```

For example, run the copy interruption only after assigning a disposable card to the enrolled test vault.

```sh
sudo -v
/usr/bin/python3 "$runner" interrupt-copy --device "$serial" --disposable-media \
  --report "$run_dir/interrupted-copy.jsonl"
```

A power trial requests a five-second off interval. The helper checks USB disappearance and controller restoration. The runner then requires the same serial, same physical USB path, a new device address, locked firmware and zero medium capacity in Linux. If the card fails to mount or a previously flushed file fails verification, retain the board and card for investigation. A lost reply during registration leaves a pending record on the host for manual inspection. The runner never automatically repeats registration or setup after an ambiguous result.

Reports contain one JSON object per line. The final event is `passed` (exit 0), `failed` (exit 1) or `inconclusive` (exit 2). A killed host process can leave a report ending at the last flushed event. Times use the PC's monotonic clock. A delay after a keypress includes UI scheduling, USB transport, host privilege checks, the embedded controller and rail discharge. Measure VBUS and the card supply once if the hardware result needs to establish electrical power loss. A visible formatting event establishes that the firmware had reached SD initialization after provisioning. The actual point where power fell remains unknown.

## Exercise exact interruption cases on the host

Use the FIDO-enabled native build. These fixtures simulate persistence failures in enrollment, OTP lifecycle, authority storage, allocation metadata, new vault creation and the FIDO journal. They exercise commit boundaries repeatably without using board OTP slots.

```sh
cmake -S . -B build-fido -DFV_ENABLE_FIDO_ENGINE=ON \
  -DFV_MBEDTLS_DIR="$PICO_SDK_PATH/lib/mbedtls" -DPython3_EXECUTABLE=/usr/bin/python3
cmake --build build-fido -j4
/usr/bin/python3 "$runner" recovery-model --host-build build-fido \
  --report "$run_dir/recovery.jsonl"
```

Physical travel and bounce, wake-only presses, SD removal and swapping, and the shipping image's local approval still need an operator. Final-attempt destruction remains a separate hardware trial. [Production hardware checklist](ProductionReadiness.md)
