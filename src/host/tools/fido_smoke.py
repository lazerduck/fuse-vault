#!/usr/bin/env python3
"""Create a test passkey and verify a fresh signature through real USB HID."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from threading import Event, Timer

from fido2.cose import ES256
from fido2.ctap2 import Ctap2
from fido2.hid import list_descriptors, open_device as open_hid
from fido2.webauthn import AttestedCredentialData


def open_device(selector):
    def selected(descriptor):
        return (descriptor.vid == 0xcafe and descriptor.pid in (0x4022, 0x4023)
                and (not selector or os.fsdecode(descriptor.path) == selector or
                     descriptor.serial_number == selector))

    candidates = [d for d in list_descriptors() if selected(d)]
    if len(candidates) == 1:
        device = open_hid(candidates[0].path)
        if selected(device.descriptor):
            return device
        device.close()
        raise RuntimeError('The selected HID interface changed during connection')
    raise RuntimeError(f'Expected one accessible Fuse Vault FIDO interface; found {len(candidates)}. '
                       'Check hidraw permissions and device selection.')


def new_rp():
    return os.urandom(8).hex() + '.fuse-vault.test'


def check(data, rp):
    if data.rp_id_hash != hashlib.sha256(rp.encode()).digest():
        raise ValueError('Unexpected relying party')
    if not data.is_user_present() or not data.is_user_verified() or data.counter != 0:
        raise ValueError('Unexpected user presence, verification or signature counter')


def register(ctap, rp, event, keepalive=None, user_id=None):
    challenge = os.urandom(32)
    result = ctap.make_credential(
        challenge, {'id': rp, 'name': 'Fuse Vault local test'},
        {'id': user_id if user_id is not None else os.urandom(16), 'name': 'Local test'},
        [{'type': 'public-key', 'alg': ES256.ALGORITHM}],
        options={'rk': True, 'uv': True}, event=event, on_keepalive=keepalive)
    credential = result.auth_data.credential_data
    if result.fmt != 'packed' or 'x5c' in result.att_stmt or credential is None:
        raise ValueError('Unexpected test credential attestation')
    # COSE_Key common parameter 3 is the key's algorithm.
    if result.att_stmt.get('alg') != ES256.ALGORITHM or credential.public_key.get(3) != ES256.ALGORITHM:
        raise ValueError('Expected ES256 for both the packed attestation and credential key')
    credential.public_key.verify(bytes(result.auth_data) + challenge, result.att_stmt['sig'])
    check(result.auth_data, rp)
    return {'rp': rp, 'credential': bytes(credential).hex()}


def login(ctap, record, event, keepalive=None):
    challenge = os.urandom(32)
    rp = record['rp']
    credential = AttestedCredentialData(bytes.fromhex(record['credential']))
    result = ctap.get_assertion(
        rp, challenge, allow_list=[{'type': 'public-key', 'id': credential.credential_id}],
        options={'uv': True}, event=event, on_keepalive=keepalive)
    if result.credential['id'] != credential.credential_id:
        raise ValueError('Unexpected assertion credential')
    credential.public_key.verify(bytes(result.auth_data) + challenge, result.signature)
    check(result.auth_data, rp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['info', 'register', 'login'])
    parser.add_argument('--credential', type=Path, default=Path('fido-test-credential.json'))
    parser.add_argument('--device', help='Board serial number or exact hidraw path')
    args = parser.parse_args()
    try:
        device = open_device(args.device)
    except RuntimeError as exc:
        parser.error(str(exc))
    try:
        ctap = Ctap2(device)
        if args.action == 'info':
            print(json.dumps({'versions': ctap.info.versions, 'options': ctap.info.options,
                              'aaguid': str(ctap.info.aaguid)}, indent=2))
            return
        cancel = Event()
        timer = Timer(120, cancel.set)
        timer.start()
        try:
            print('Use the device screen to unlock/verify, then approve or reject. Ctrl-C cancels.')

            def keepalive(status):
                print(f'Waiting: {status.name}', flush=True)

            if args.action == 'register':
                if args.credential.exists():
                    parser.error('Credential file already exists; use login or choose a new path.')
                record = register(ctap, new_rp(), cancel, keepalive)
                with args.credential.open('x') as out:
                    json.dump(record, out, indent=2)
                print(f'Registration verified. Public test record saved to {args.credential}.')
            else:
                login(ctap, json.loads(args.credential.read_text()), cancel, keepalive)
                print('Login signature, RP, UV/UP flags and zero counter verified.')
        except KeyboardInterrupt:
            cancel.set()
            raise
        finally:
            timer.cancel()
    finally:
        device.close()


if __name__ == '__main__':
    main()
