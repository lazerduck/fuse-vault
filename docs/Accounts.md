# Local accounts (experimental)

Build with `-DFV_LOCAL_ACCOUNTS=ON` in addition to the normal product options.
This requires FIDO, the physical screen and no CDC console. The experimental
image enumerates as CAFe:4025 with mass storage, FIDO and a separate non-boot
keyboard HID interface. Default builds leave the keyboard and account entry
point disabled. The USB IDs are development values.

**Before testing** use a spare board and disposable accounts. Existing vaults
start with an empty account list. The first successful save uses previously
reserved bytes in the authenticated internal journal. Older firmware rejects
those records and may leave the device inaccessible. Do not downgrade after
saving an account. No re-enrollment or FIDO reset is needed to try this image.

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
   choose Type and check the layout (Left/Right for US or UK). Move from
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
