# FIDO2 and passkeys

Fuse Vault can act as a USB FIDO2 authenticator. This lets you register it with a website or service and then use it to sign in. FIDO uses a public and private key pair for each credential. The service holds the public key, and the device uses the private key to sign a challenge during authentication. The service can check that signature without receiving the private key. The browser connects this exchange to the website being visited. See the [WebAuthn specification](https://www.w3.org/TR/webauthn-2/) for the protocol model.

The FIDO store lives in the private SD card region described in [File storage](FileStorage.md). Its protection depends on the VMK. Full unlock and Passkeys only sessions authorize FIDO; Read-only files sessions do not. This page describes the current firmware with FIDO enabled. The [threat model](ThreatModel.md) distinguishes protected device secrets from protocol outputs and website sessions held by an untrusted host.

## Registering and signing in

When a website asks to register a credential or sign in, the device requires a
session permitting FIDO and approval on the device. A request arriving while
locked can open a Passkeys only credential-entry screen without exposing the file
volume. Requests cannot replace an active local credential/settings flow.
Reverification preserves the current scope. A Read-only files session rejects
private FIDO operations without prompting, charging an attempt, opening the FIDO
store or granting broader access. Local passkey management and FIDO policy/reset
actions follow the same scope restriction. Basic discovery remains available
without using secrets, and the FIDO HID interface stays enumerated in every mode.

There are two separate decisions involved:

- **User verification:** entering the vault credential establishes that you are authorized to use the vault.
- **User presence:** approving the particular registration or sign-in request establishes that you want it to proceed.

The screen shows the operation and the site's identifier supplied by the host. This gives you context for approval; the browser is responsible for checking the website's origin. A prompt expires after 60 seconds if left unanswered.

Successful verification can be reused according to the selected FIDO policy:

| Policy | When the credential needs entering again |
| --- | --- |
| Strict | Verification must first be used within 30 seconds. Reuse is tied to the same site and expires ten minutes after verification. Changing sites requires fresh verification. |
| Session | Verification can be reused across sites for the rest of the unlocked session. |

Physical approval of a registration or sign-in request still applies when verification is reused. Changing the policy clears the saved verification. Expiration of FIDO verification causes another credential prompt; the storage session can remain unlocked.

## Attempts and lockouts

FIDO uses the same on-device credential and attempt policy as vault unlocking. When destruction is enabled, an incorrect credential submitted through FIDO consumes a vault attempt and closes the unlocked session. Successful verification resets the attempt count in the normal way. With destruction disabled, incorrect credentials are still rejected and close the session, but no attempt limit is applied.

Reaching an enabled limit destroys access to both files and passkeys, as described in [Setup](Setup.md). Legacy permanent-lockout policies remain enforced, but new security settings offer only destruction enabled or disabled.

The FIDO protocol also has verification errors, short-lived authorization tokens and retry reporting. The reported verification retries come from the vault's remaining attempts, or report the byte field's maximum of 255 when unlimited; that value is not a real limit. The host cannot set up a separate FIDO PIN with its own retry allowance. Prompt timeouts, rejected requests and expired authorization are separate from submitting an incorrect vault credential.

The session inactivity timer also applies to FIDO. Successful credential creation/sign-in, reverification and local button presses renew it; discovery, retry and key-agreement queries do not. Expiry aborts outstanding prompts and suppresses private responses from the expired session, including unsent HID fragments.

## SD-backed credential storage

The firmware reads the FIDO filesystem directly from the private SD region. It
keeps an eight-sector plaintext cache, bounded record buffers and file/RP indexes
in RAM, rather than a complete filesystem image. Buffers and derived keys are
cleared when the FIDO session closes.

The existing 1 MiB reservation contains an 824 KiB filesystem, 55 KiB of sector
authentication metadata, a 128 KiB redo journal, 1 KiB of controls and 16 KiB
reserved for [local accounts](Accounts.md). File volume geometry is unchanged.
The engine supports 512 resident
slots; available bytes and fragmentation can limit unusually large records.
The desktop journal test fills all 512 slots using distinct sites, 64-byte user
IDs and 100-character account/display names, then checks reopen, signatures,
full-store rejection, deletion/reuse and reset.

Nonresident credentials remain supported. Their protected identifiers are held
by the host or service, but still depend on the device's FIDO secrets.

## Saving and protecting credentials

Separate VMK-derived keys protect the filesystem and journal. Data uses the
selected encryption stack; sectors are authenticated before decryption. Updates
first go to a bounded journal, including the replacement authentication metadata.
The device synchronizes and verifies the journal before publishing its commit
record. It then applies, synchronizes and verifies those sectors in the main
filesystem before marking the transaction complete and reporting success.

An interrupted uncommitted update leaves the main filesystem unchanged. A
committed update is replayed before normal FIDO access, including after another
interruption during recovery. Missing or corrupt committed journal data fails
closed. The journal can hold 128 destination sectors; overflow faults the session
without publishing a partial transaction. Ordinary signing uses zero signature
counters and does not write merely to increment a counter.

There is no per-sector fingerprint table or internal anti-rollback anchor.
Restoring old valid sectors/tags at their original positions, journal state, or
an entire SD image is outside the freshness guarantee and can undo deletion or
reset. The device assumes exclusive media ownership; card replacement requires
closing and reopening the session. Soldered storage does not provide cryptographic
freshness. Changing the vault credential preserves the VMK and passkeys.
Destroying the enrollment token removes the device's ability to recover the VMK.

Only the current journal format is supported. Existing journal stores need no
conversion or re-enrollment. The firmware refuses older 64 KiB and 128 KiB
snapshots and unfinished migrations without automatically rewriting the card.
Before retiring an older device, arrange another sign-in method for each account.
A fresh FIDO store requires registering replacement passkeys.

## Viewing, deleting and resetting

While unlocked, the local management interface can list resident credentials and delete a selected credential. The list contains account and site information. Private keys are not exposed by this interface.

Reset FIDO explicitly reinitializes the FIDO store. It removes resident credentials and replaces the FIDO secrets needed to use existing nonresident credentials. The vault's files, VMK and enrollment token are preserved. Accounts registered with the old credentials will need another way to sign in and register replacement credentials.

There is also a host-requested FIDO reset operation. It requires authorization and a destructive confirmation on the device, and is accepted only in the first ten seconds after USB enumeration. Reopening the vault does not restart that window. The local Reset FIDO action provides the unlocked management route outside that window.

Reset publishes an authenticated destructive-intent marker before directly
initializing the filesystem. It does not journal the credentials being erased.
A restart completes that initialization before allowing FIDO access. Host reset
preserves the local UV policy; local Reset FIDO clears it, matching the previous
behaviour. Reset is logical removal, not a promise of forensic SD erasure.

## Areas to review

On 26 November 2026, the bench requested a USB power cut after observing a staged journal write during a second passkey registration. The board returned locked and the host received no registration reply. After unlock, the original passkey signed a fresh challenge and resident discovery returned `NO_CREDENTIALS` for the second test site.

Hardware acceptance still needs to cover recovery of a committed update whose reply was lost, interruption during journal replay, memory use under combined USB/FIDO workloads and the remaining session-cleanup paths. [Hardware qualification plan](ProductionReadiness.md)

## Deriving an application secret

The FIDO build advertises [hmac-secret and hmac-secret-mc](https://fidoalliance.org/specs/fido-v2.2-ps-20250714/fido-client-to-authenticator-protocol-v2.2-ps-20250714.html#sctn-hmac-secret-extension).
Supporting clients can use them for [WebAuthn PRF](https://www.w3.org/TR/webauthn-3/#prf-extension).
Ordinary registration can request support without evaluating the function.
When a registration or sign-in requests a result, the approval screen says
**SHARE PRF**. Check the site and only approve if you intend to release an
application secret. The client can retain it and use it after the vault locks.
The same passkey and same input give the same result. Changing the vault
credential preserves it. Losing the passkey can mean losing access to data
encrypted with that result, so arrange another recovery method first.

The USB HID simulation verifies one and two inputs with python-fido2, including
reconnects, credential changes, discoverable and non-discoverable credentials.
Browser and application support still need checking on hardware.

### Optional browser check

On a trusted development computer with python-fido2 installed, start the
existing loopback test page from the repository root.

```sh
python3 src/host/tools/fido_web/server.py --database /tmp/fv-prf-test.sqlite3
```

Visit [localhost](http://localhost:8000) in a browser with WebAuthn support.
Check **Check WebAuthn PRF**, register a disposable passkey on Fuse Vault
and sign in twice with that same credential. Confirm the site and request on
the device. Some clients can enable PRF during registration but only return
results on sign-in. Successful ordinary sign-in alone does not demonstrate PRF.

The page picks two random inputs, compares hashes of the decrypted results in
page memory and reports whether both match. It omits client extension results
from requests to the test server. The signed authenticator data can still
contain the encrypted CTAP extension output. Reload to clear the comparison.
The server keeps public test credentials in the chosen database. No part of
the local password, HOTP or transfer workflow depends on this page.
