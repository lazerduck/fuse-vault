# Signed firmware and recovery rehearsal

This branch implements the **fixed-release** option of the
[pilot plan](ProductionReadiness.md#firmware-after-provisioning). Recovery
means identifying a byte-for-byte copy of an approved firmware image for a
controlled repair. It cannot recover a destroyed enrollment, a forgotten
credential, damaged flash state or a lost SD card. There is no field updater,
automatic fallback or hardware anti-downgrade provisioned here.

## Development vs gated builds

Leave `FV_REQUIRE_SECURE_BOOT=OFF` on development boards. The optional gated
build checks the RP2350 latched secure-boot and debug-disable flags and
requires no active debug override. Failure displays a refusal before USB,
worker startup and enrollment operations. This is an accidental-deployment
guard. Only a provisioned boot ROM can enforce trust before firmware
executes. Code running on a reflashable board can be replaced.

No command below accesses USB hardware, programs OTP, or sets debug locks.
The [Raspberry Pi security white paper](https://pip-assets.raspberrypi.com/categories/1260-security/documents/RP-009377-WP-1-Understanding%20RP2350_s%20security%20features.pdf)
and [Pico SDK guide](https://datasheets.raspberrypi.com/pico/raspberry-pi-pico-c-sdk.pdf)
describe the independent hardware decisions. The enrollment adapter still
requires writable application OTP pages. Boot keys, alternative boot paths,
OTP permissions and the repair interface need a coordinated hardware review.

## Offline test with disposable keys

Use the SDK and picotool 2.3.0 with signing support, Arm binutils, Python
and cryptography. This example includes accounts. Omit both the accounts
CMake flag and `--accounts` for an ordinary product interface.

```sh
cmake -S src/pico/device -B build-guard -DCMAKE_BUILD_TYPE=Release \
  -DPICO_SDK_PATH="$PICO_SDK_PATH" -DFV_REQUIRE_SECURE_BOOT=ON -DFV_LOCAL_ACCOUNTS=ON
cmake --build build-guard -j4
python3 src/host/tests/signed_firmware_tests.py build-guard/fuse_vault_security.elf \
  --accounts --picotool /path/to/picotool
```

The test generates temporary secp256k1 key pairs and checks correct and
incorrect keys, versions, digests, unsigned input, image damage, block
ordering and journal overlap. Neither a disposable private key nor an
artifact signed with it is a release credential.

## Preparing an approved image

On a trusted offline signing workstation, use the reviewed product ELF
and an owner-only PEM signing key outside the source tree. Pass the
independently authenticated public key as a separate PEM. The script
checks profile markers and the startup guard. These checks do not attest
source provenance or establish that an arbitrary ELF is safe to sign.

```sh
python3 src/host/tools/signed_firmware.py --picotool /path/to/picotool sign \
  build-guard/fuse_vault_security.elf candidate.uf2 --accounts \
  --key "$SIGNING_KEY" --public-key "$TRUSTED_PUBLIC_KEY" --version 1.2
```

Keep the returned SHA-256, exact version, board revision, source and public
key in a trusted release record separate from the recovery media. The
script signs a temporary copy, uses picotool's normal RP2350 absolute-block
workaround and checks the resulting UF2 before publishing it. It requires
contiguous ARM Secure payloads below 0x101fe000, the start of the two
reserved 4 KiB journal sectors. The only exception is the exact separate
picotool RP2350-E10 dummy block. An existing output is never overwritten.

## Checking a recovery copy

```sh
python3 src/host/tools/signed_firmware.py --picotool /path/to/picotool verify \
  recovered.uf2 --sha256 "$APPROVED_SHA256" --public-key "$TRUSTED_PUBLIC_KEY" --version 1.2
```

A mismatched record stops the repair. A successful check establishes the
identity of the file. It does not prove that a programmer preserves the
journal or that a sealed unit accepts USB recovery. Never mass-erase an
enrolled unit. Before choosing a hardware policy, demonstrate on sacrificial
boards that the selected repair path preserves the journal and OTP, rejects
unauthorised images and older releases, and survives power loss. If no such
path is qualified, replace failed hardware and recover accounts separately.
