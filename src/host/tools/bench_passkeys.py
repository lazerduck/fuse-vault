"""Bounded real-HID operations for the bench runner, using only public test records."""
from contextlib import contextmanager
import errno
import json
import multiprocessing
import os
from pathlib import Path
import re
import signal
import tempfile
import time

from fido2.ctap import CtapError
from fido2.ctap2 import Ctap2
from fido2.hid import STATUS
from fido2.webauthn import AttestedCredentialData
from fido_smoke import check, login, new_rp, open_device, register


def discover(ctap, record, event, keepalive):
    """Inspect this RP using resident discovery even when MakeCredential's reply was lost."""
    user_id = bytes.fromhex(record['user_id'])
    if len(user_id) != 16:
        raise ValueError('Expected the account identifier saved before registration')
    challenge = os.urandom(32)
    try:
        assertion = ctap.get_assertion(record['rp'], challenge, options={'uv': True},
                                       event=event, on_keepalive=keepalive)
    except CtapError as error:
        if error.code == CtapError.ERR.NO_CREDENTIALS:
            return {'outcome': 'not_discoverable'}
        raise

    check(assertion.auth_data, record['rp'])
    if (not assertion.user or assertion.user.get('id') != user_id or
            assertion.number_of_credentials not in (None, 1) or
            not assertion.credential or assertion.credential.get('type') != 'public-key' or
            not assertion.credential.get('id') or not assertion.signature):
        raise ValueError('Unexpected resident assertion for the interrupted registration')
    verified = False
    if record.get('credential'):
        credential = AttestedCredentialData(bytes.fromhex(record['credential']))
        if credential.credential_id != assertion.credential['id']:
            raise ValueError('Discovered credential differs from the registration reply')
        credential.public_key.verify(bytes(assertion.auth_data) + challenge, assertion.signature)
        verified = True
    return {'outcome': 'discoverable', 'signature_verified': verified}


def _hid_request(serial, action, record, cancel, prompt, result):
    def keepalive(status):
        if status == STATUS.UPNEEDED:
            prompt.set()

    try:
        device = open_device(serial)
        try:
            ctap = Ctap2(device)
            if action == 'register':
                user_id = bytes.fromhex(record['user_id']) if 'user_id' in record else None
                value = register(ctap, record['rp'], cancel, keepalive, user_id=user_id)
            elif action == 'discover':
                value = discover(ctap, record, cancel, keepalive)
            else:
                value = login(ctap, record, cancel, keepalive)
        finally:
            device.close()
        response = ('ok', value)
    except CtapError as exc:
        response = ('ctap', int(exc.code))
    except OSError as exc:
        response = ('io', (exc.errno, str(exc)))
    except Exception as exc:
        response = ('error', f'{type(exc).__name__}: {exc}')
    try:
        result.send(response)
    finally:
        result.close()


@contextmanager
def pending_request(serial, action, record, expect_prompt=True):
    # A disconnected hidraw device can block a reader. Keep it separate from
    # the CDC/UI owner and bound its lifetime, including on cancellation.
    rp = record.get('rp')
    if (action not in ('login', 'register', 'discover') or not isinstance(rp, str) or
            not re.fullmatch(r'[0-9a-f]{16}\.fuse-vault\.test', rp)):
        raise ValueError('Expected a login or registration for a generated Fuse Vault test RP')
    ctx = multiprocessing.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    cancel = ctx.Event()
    prompt = ctx.Event()
    worker = ctx.Process(target=_hid_request, args=(serial, action, record, cancel, prompt, writer))
    try:
        worker.start()
    except BaseException:
        reader.close()
        raise
    finally:
        writer.close()

    def terminate():
        if worker.is_alive():
            worker.terminate()
            worker.join(2)
        if worker.is_alive():
            worker.kill()
            worker.join(2)
        if worker.is_alive():
            raise RuntimeError('HID worker remains blocked in the OS. Inspect the fixture.')

    def result(expected_error=None, timeout=15, allow_silence=False, *, after_registration_cut=False):
        if after_registration_cut and (action != 'register' or not prompt.is_set() or expected_error is not None):
            raise ValueError('A lost registration reply requires an approved registration and an observed disconnect')
        if allow_silence and (expected_error != CtapError.ERR.KEEPALIVE_CANCEL or not prompt.is_set()):
            raise ValueError('A discarded reply is only meaningful after a pending HID cancellation')
        discarded = False
        if not reader.poll(timeout):
            if not (allow_silence or after_registration_cut):
                raise TimeoutError('Timed out waiting for a HID response')
            if not worker.is_alive():
                raise RuntimeError('HID worker exited before reporting a result')
            # On MSC eject the firmware can discard the HID channel. Stop a live
            # reader before declaring silence, and still reject a racing result.
            terminate()
            discarded = worker.exitcode in (-signal.SIGTERM, -signal.SIGKILL)
        try:
            kind, value = reader.recv()
        except EOFError:
            if discarded:
                return None if after_registration_cut else 'discarded_or_unanswered'
            raise RuntimeError('HID worker exited before reporting a result') from None
        if after_registration_cut and kind == 'io' and value[0] in (errno.ENODEV, errno.ENXIO, errno.EIO, errno.EPIPE):
            return None
        if kind == 'ok' and expected_error is None:
            return value
        if expected_error is not None and kind == 'ctap' and value == int(expected_error):
            return 'ctap_cancelled' if allow_silence else None
        if kind == 'ok':
            raise RuntimeError('Device accepted a FIDO operation that should have been denied')
        raise RuntimeError(f'Unexpected FIDO result: {kind} {value}')

    try:
        if expect_prompt:
            # A UI label may already be on screen while our child is still
            # opening its channel. Require user-presence keepalive from our own
            # HID transaction before inspecting the corresponding generation.
            deadline = time.monotonic() + 20
            while not prompt.wait(.05):
                if reader.poll() or not worker.is_alive():
                    result(timeout=0)
                    raise RuntimeError('HID request finished before a user-presence prompt')
                if time.monotonic() >= deadline:
                    raise TimeoutError('The selected HID channel did not report a user-presence prompt')
            if reader.poll():
                result(timeout=0)
                raise RuntimeError('HID request finished before the prompt could be handled')
        yield cancel, result
    finally:
        if worker.is_alive():
            cancel.set()
            worker.join(2)
        try:
            terminate()
        finally:
            reader.close()
            if not worker.is_alive():
                worker.close()


def exercise(serial, ui, pattern, record, decision='approve', action='login'):
    """Approve/reject only a generated test RP; require the actual CTAP response."""
    rp = record['rp']
    with pending_request(serial, action, record, expect_prompt=decision != 'readonly') as (cancel, result):
        if decision == 'readonly':
            return result(CtapError.ERR.OPERATION_DENIED)
        if decision == 'cancel':
            ui.wait_fido_prompt(action, rp, pattern)
            cancel.set()
            return result(CtapError.ERR.KEEPALIVE_CANCEL)
        ui.respond_to_fido(action, rp, pattern, decision)
        if decision == 'reject':
            return result(CtapError.ERR.OPERATION_DENIED)
        return result()


def inspect_registration(serial, ui, pattern, record):
    if record.get('serial') != serial or not re.fullmatch(r'[0-9a-f]{32}', record.get('user_id', '')):
        raise ValueError('Expected the registration intent for the selected board')
    with pending_request(serial, 'discover', record) as (_, result):
        ui.respond_to_fido('login', record['rp'], pattern)
        return result()


def existing_record(path, serial):
    record = json.loads(path.read_text())
    if not record.get('credential'):
        raise RuntimeError(f'An earlier registration may have committed. Inspect {path} before retry.')
    if record.get('serial', serial) != serial:
        raise ValueError('Test credential belongs to a different board')
    return record


def reserve_registration(path, serial):
    """Persist the RP and account before touching the authenticator; never retry an ambiguous write."""
    intent = {'rp': new_rp(), 'serial': serial, 'user_id': os.urandom(16).hex()}
    with path.open('x') as out:
        json.dump(intent, out)
        out.flush()
        os.fsync(out.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return intent


def publish_registration(path, intent, record):
    if record.get('rp') != intent['rp'] or not record.get('credential'):
        raise ValueError('Registration reply does not match the saved test RP')
    record = dict(intent, credential=record['credential'])
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        temporary.replace(path)
        os.fsync(parent)
    finally:
        os.close(parent)
        if temporary:
            temporary.unlink(missing_ok=True)
    return record


def test_record(path, serial, ui, pattern):
    if path.exists():
        return existing_record(path, serial)
    intent = reserve_registration(path, serial)
    result = exercise(serial, ui, pattern, intent, action='register')
    return publish_registration(path, intent, result)
