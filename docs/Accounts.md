# Local accounts (experimental)

Build with `-DFV_LOCAL_ACCOUNTS=ON` in addition to the normal product options.
This requires FIDO, the physical screen and no CDC console. The experimental
image enumerates as CAFe:4025 with mass storage, FIDO and a separate non-boot
keyboard HID interface. Default builds leave the keyboard and account entry
point disabled. The USB IDs are development values.

To test on an enrolled board without saving accounts to that vault, use the
[RAM-only USB test image](HardwareBench.md#test-accounts-in-ram). It runs
the menus against two disposable enrollments and sends key reports to a test
reader. The ordinary accounts image below uses persistent storage.

**Before testing** use a spare board and disposable accounts. Existing vaults
start with an empty account list. The first successful save uses previously
reserved bytes in the authenticated internal journal. Older firmware rejects
those records and may leave the device inaccessible. Do not downgrade after
saving an account. The first save or import requires a separate **Update and
save** confirmation. Cancelling leaves the journal format unchanged. Deleting
all the accounts later does not undo this change. No re-enrollment or FIDO
reset is needed to try this image.

With the Pico SDK and build dependencies in place, use a fresh build directory.

```sh
cmake -S src/pico/device -B build-accounts -DCMAKE_BUILD_TYPE=Release \
  -DPICO_SDK_PATH="$PICO_SDK_PATH" -DFV_LOCAL_ACCOUNTS=ON
cmake --build build-accounts -j4
python3 src/host/tools/test_usb_profile.py build-accounts/fuse_vault_security.elf --accounts
```

## On the device

1. Press Back on the locked access screen, then enter the ordinary vault
   credential. This session does not mount your files or permit FIDO commands
   that use secrets. Full, Passkeys only and Read-only files cannot open the
   account store. Press Back in the local menu to lock before changing modes.
2. Choose Generate password, Save password, or Add HOTP. Enter a site label
   and optionally a login. Move with the D-pad, press Select to enter a
   character, and use the bottom row to change case, enter symbols or finish.
   Back erases one character, then cancels on an empty field. The editor
   displays input locally. Keep the screen private. Secret entry and save
   confirmation cancel after 20 seconds without input.
3. A generated password has 24 independent six-bit characters from letters,
   digits, hyphen and underscore. Manual passwords support 1–64 printable
   ASCII characters. Confirm Save. The device can hold 32 accounts.
4. Browse with Left/Right. Select opens the actions. Reveal shows a password
   or consumes the next HOTP value. Viewing a code advances the counter even
   if you never type it. The displayed value hides after 20 seconds.
5. To type, focus the correct field on a trusted host, turn Caps Lock off,
   choose Type and check the layout (Left/Right for US or UK). The layout
   defaults to US and stays selected for this unlocked session. Move from
   Cancel to Type now and confirm. Back stops further typing. The host can
   capture everything typed. No Enter, Tab, navigation or automatic form
   submission is sent. A lost connection can leave a partial value in the
   field. Typing is a convenience, not phishing protection.

## HOTP

Use only with services that explicitly support [RFC 4226](https://www.rfc-editor.org/rfc/rfc4226)
HOTP, a starting counter of zero, HMAC-SHA-1 and six or eight decimal digits.
Enter the unpadded uppercase Base32 seed (16–40 decoded bytes). There is no
QR scanner. Do not reuse a seed. Deleting an account and adding the same
seed starts it at zero. Keep recovery codes separately. Excessive unused
codes or interrupted confirmations can put the token ahead of the service.

[TOTP](https://www.rfc-editor.org/rfc/rfc6238) needs Unix time. This hardware
has no battery-backed clock and the [USB frame counter](https://www.usb.org/sites/default/files/bwpaper2.pdf)
only measures bus intervals. The mass-storage and HID interfaces provide no
reliable automatic UTC source. Filesystem timestamps are host-controlled.
This build deliberately does not offer TOTP.

## Transfer passwords between vaults

Use two independently enrolled devices running the accounts build. Both
must be available for the screen comparisons. The source retains its
passwords. The recipient becomes a second copy, so protect it accordingly.
Use disposable credentials while testing.

1. Unlock **Local accounts** on both devices. On the destination select
   **Receive passwords**. On the source select **Send passwords**.
   The two temporary USB drives are called `FV RECEIVE` and `FV SEND`.
2. Copy `PAIR.FV` from `FV RECEIVE` to `FV SEND`. Wait for the copy to
   finish and flush pending writes. Press **Check** on the source.
3. Compare **every group of the receiver code** on the two physical screens.
   If any character differs, press Back on both devices. Never use a code
   supplied by the computer. Approving the wrong receiver gives the holder
   of that key all your passwords. When both codes match, choose **Match /
   seal passwords** on the source. Cancel is selected by default.
4. A read-only `FV BACKUP` drive replaces `FV SEND`. Copy `BACKUP.FV` from
   it to `FV RECEIVE`. Wait for the write to finish and press **Check** on
   the destination. Compare **every group of the backup code** against
   the source screen. Only if they match, choose **Match / add passwords**.
5. Verify the count and browse the destination. Back on the source closes
   the drive. Lock both devices. Test a disposable account from the second
   vault before relying on a copy.

Keep the original 8.3 filenames at the drive root. If the file is still
being flushed, finish the copy and retry Check. Use the device buttons to
close a drive. Eject, disconnect, suspend and lock interrupt the transfer.
The transfer screen locks after two minutes without a button press or at
the vault idle timeout, whichever comes first. USB traffic cannot keep it
open. Operating systems may cache writes or add extra hidden files. The
64 KiB FAT12 drives have been exercised with Linux and UDisks on a physical
board. Other hosts and two simultaneous physical devices still need testing.

All passwords, labels and logins move together. Exact duplicates are skipped.
A different password for the same label and login, insufficient space, or
an invalid file stops the entire import. An old approved backup can re-add a
deleted password. Keep a trusted copy of the **backup code** separately if
you archive the file. Anyone with the pairing file can create a new encrypted
file for that receiver. Its encryption alone does not establish who sent it.

Only the receiving enrollment can open a saved file. Changing that vault's
unlock credential keeps the key. Losing its enrollment, VMK or necessary
media can make archived copies useless. This is a way to prepare a second
device in advance. It cannot recover a lost vault from scratch.
Destroying the source enrollment does not revoke passwords already sent to
another vault or invalidate encrypted backups made for that other enrollment.

**Excluded** are HOTP seeds and counters, file contents, unlock credentials,
passkeys and PRF secrets. Cloning an HOTP seed can cause counter reuse.
Existing passkeys are device-bound and [WebAuthn fixes backup eligibility at
registration](https://www.w3.org/TR/webauthn-3/#sctn-credential-backup).
Register a second passkey with each service and make separate recovery
arrangements for any data protected with PRF outputs.

## Transfer format

`PAIR.FV` contains `FVPAIR01` and the receiver's 32-byte X25519 public key.
The private key is derived with HKDF-SHA256 from the VMK, volume ID salt
and the purpose string `Fuse Vault/backup recipient/v1`. The public key is
stable for that enrollment and allows transfers to it to be linked.

`BACKUP.FV` is always 5,209 bytes. Its authenticated header contains
`FVBACK01` and the intended receiver key. The next 32 bytes are the
encapsulation, followed by 5,121 ciphertext bytes and a 16-byte tag. Each
export uses fresh randomness and [RFC 9180](https://www.rfc-editor.org/rfc/rfc9180)
base mode with X25519, HKDF-SHA256, ChaCha20-Poly1305 and info
`Fuse Vault/password backup/v1`. The plaintext contains one count byte
and 32 fixed 160-byte password records with unused bytes zeroed. The
temporary drive never contains a plaintext catalog written by the firmware.

The device withdraws input media before approval. Each display shows the
first 128 bits of SHA-256 of the respective complete file. Approval is bound
to the full digest, session generation and catalog revision. The suite uses
the [RFC test vector](https://www.rfc-editor.org/rfc/rfc9180.html#appendix-A.2.1)
and mounts the firmware's FAT12 output with FatFs. The board test uses RAM
for both enrollments. Physical storage durability and independent review
are outstanding.

## Persistence and limits

SD sectors 2030–2061 were unused padding between the FIDO redo journal and
its controls. Two 8 KiB banks each hold a fixed-size catalog encrypted with
ChaCha20-Poly1305. A purpose-specific HKDF-SHA256 key is derived from the VMK,
fresh random salt, volume ID and internal sequence per write. A fixed zero
nonce is used only under that revision key. The header is authenticated.
The internal state journal commits the active bank and its SHA-256 digest at
body offsets 124 and 125–156. A zero bank and zero digest mean unused.

The worker checks the authorization generation and active enrollment, reads
only the committed bank, checks the digest and verifies the tag before use.
It writes the other bank, syncs and checks its readback before committing
the new digest. Only then can a generated code be returned to the screen.
An uncertain commit can skip a code. SD replay cannot roll back the selected
counter. Internal flash rollback remains outside the model. Each change and
code consumes an internal journal write. Qualify wear and interrupted flash
operations on hardware before relying on this. Logical deletion leaves
encrypted historical sectors. FIDO reset does not erase these accounts.
