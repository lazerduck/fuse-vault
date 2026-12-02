"""Exercise the real bench worker lifecycle over pipes, without opening a device."""

import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import bench_passkeys as bench
from bench_passkeys import _hid_request as real_hid_request
from fido2.ctap import CtapError


SERIAL = '0000000000001234'
RP = '1234567890abcdef.fuse-vault.test'
CANCEL = CtapError.ERR.KEEPALIVE_CANCEL


def fixture_worker(serial, action, record, cancel, prompt, writer):
    assert serial == SERIAL and action in ('login', 'register') and record['rp'] == RP
    mode = record['reply']
    if mode == 'open_failed':
        writer.send(('error', 'PermissionError opening fixture'))
    elif mode == 'readonly':
        writer.send(('ctap', int(CtapError.ERR.OPERATION_DENIED)))
    else:
        prompt.set()
        gate = Path(record['gate'])
        deadline = time.monotonic() + 6
        while not gate.exists() and not cancel.is_set() and time.monotonic() < deadline:
            time.sleep(.01)
        if mode == 'crash':
            os._exit(7)
        if mode == 'wire_reply':
            writer.send(record['reply_value'])
        elif mode == 'success':
            writer.send(('ok', None))
        elif mode == 'io':
            writer.send(('error', 'OSError reading fixture'))
        elif mode == 'reject':
            writer.send(('ctap', int(CtapError.ERR.OPERATION_DENIED)))
        else:
            writer.send(('ctap', int(CANCEL)))
    writer.close()


class PasskeyBenchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gate = Path(tmp.name) / 'allow'
        self.record = {'rp': RP, 'gate': str(self.gate)}
        process = patch.object(bench, '_hid_request', fixture_worker)
        process.start()
        self.addCleanup(process.stop)

    def test_explicit_cancel_only_after_presence(self):
        ui = Mock()
        bench.exercise(SERIAL, ui, 'pattern', dict(self.record, reply='cancel'), 'cancel')
        ui.wait_fido_prompt.assert_called_once_with('login', RP, 'pattern')
        ui.respond_to_fido.assert_not_called()

    def test_reject_and_readonly(self):
        ui = Mock()
        ui.respond_to_fido.side_effect = lambda *args: self.gate.touch()
        bench.exercise(SERIAL, ui, 'pattern', dict(self.record, reply='reject'), 'reject')
        ui.respond_to_fido.assert_called_once_with('login', RP, 'pattern', 'reject')
        ui.reset_mock()
        bench.exercise(SERIAL, ui, 'pattern', dict(self.record, reply='readonly'), 'readonly')
        self.assertEqual(ui.method_calls, [])

    def test_constructor_failure_before_presence(self):
        ui = Mock()
        with self.assertRaisesRegex(RuntimeError, 'PermissionError'):
            bench.exercise(SERIAL, ui, 'pattern', dict(self.record, reply='open_failed'))
        self.assertEqual(ui.method_calls, [])

    def test_child_publishes_only_user_presence_from_its_transaction(self):
        device, cancel, prompt, writer = Mock(), Mock(), Mock(), Mock()
        def request(ctap, record, event, keepalive):
            self.assertIs(event, cancel)
            keepalive(bench.STATUS.PROCESSING)
            prompt.set.assert_not_called()
            keepalive(bench.STATUS.UPNEEDED)
            raise CtapError(CANCEL)

        with patch.object(bench, 'open_device', return_value=device), patch.object(bench, 'Ctap2'), \
                patch.object(bench, 'login', side_effect=request):
            # Use the real worker function in this process for the HID callback contract.
            real_hid_request(SERIAL, 'login', self.record, cancel, prompt, writer)
        prompt.set.assert_called_once_with()
        writer.send.assert_called_once_with(('ctap', int(CANCEL)))
        device.close.assert_called_once_with()
        writer.close.assert_called_once_with()

    def test_eject_records_exact_reply_or_live_silence(self):
        for reply in ('ctap_cancelled', 'discarded_or_unanswered'):
            with self.subTest(reply=reply):
                self.gate.unlink(missing_ok=True)
                with bench.pending_request(SERIAL, 'login', dict(self.record, reply='cancel')) as (_, result):
                    if reply == 'ctap_cancelled':
                        self.gate.touch()
                    self.assertEqual(result(CANCEL, timeout=.4, allow_silence=True), reply)

    def test_eject_rejects_success_crash_and_other_errors(self):
        for mode in ('success', 'io', 'crash', 'reject'):
            with self.subTest(mode=mode):
                self.gate.unlink(missing_ok=True)
                with bench.pending_request(SERIAL, 'login', dict(self.record, reply=mode)) as (_, result):
                    self.gate.touch()
                    with self.assertRaises(RuntimeError):
                        result(CANCEL, timeout=2, allow_silence=True)

    def test_cut_registration_preserves_racing_reply_or_records_disconnect(self):
        credential = {'rp': RP, 'credential': '10'}
        for response, expected in [(('ok', credential), credential),
                                   (('io', (errno.ENODEV, 'device disappeared')), None)]:
            with self.subTest(response=response):
                self.gate.unlink(missing_ok=True)
                record = dict(self.record, reply='wire_reply', reply_value=response)
                with bench.pending_request(SERIAL, 'register', record) as (_, result):
                    self.gate.touch()
                    self.assertEqual(result(after_registration_cut=True), expected)

    def test_cut_registration_tolerates_only_live_silence_or_disconnect_io(self):
        with bench.pending_request(SERIAL, 'register', dict(self.record, reply='cancel')) as (_, result):
            self.assertIsNone(result(after_registration_cut=True, timeout=.1))
        cases = [('wire_reply', ('io', (errno.EACCES, 'permission denied'))),
                 ('wire_reply', ('error', 'InvalidSignature')),
                 ('reject', None), ('cancel', None), ('crash', None)]
        for mode, value in cases:
            with self.subTest(mode=mode, value=value):
                self.gate.unlink(missing_ok=True)
                record = dict(self.record, reply=mode, reply_value=value)
                with bench.pending_request(SERIAL, 'register', record) as (_, result):
                    self.gate.touch()
                    with self.assertRaises(RuntimeError):
                        result(after_registration_cut=True)

    def test_login_cannot_use_registration_disconnect_semantics(self):
        with bench.pending_request(SERIAL, 'login', dict(self.record, reply='cancel')) as (_, result):
            with self.assertRaises(ValueError):
                result(after_registration_cut=True)

    def test_ambiguous_registration_reserves_the_rp_and_never_retries(self):
        path = self.gate.parent / 'test.json'
        with patch.object(bench, 'exercise', side_effect=TimeoutError) as submit:
            with self.assertRaises(TimeoutError):
                bench.test_record(path, SERIAL, None, 'pattern')
            self.assertEqual(json.loads(path.read_text())['serial'], SERIAL)
            with self.assertRaisesRegex(RuntimeError, 'earlier registration'):
                bench.test_record(path, SERIAL, None, 'pattern')
            self.assertEqual(submit.call_count, 1)

    def test_failed_public_record_publication_remains_ambiguous(self):
        path = self.gate.parent / 'test.json'
        with patch.object(bench, 'new_rp', return_value=RP), \
                patch.object(bench, 'exercise', return_value={'rp': RP, 'credential': '01'}) as submit:
            with patch.object(Path, 'replace', side_effect=OSError('mock write error')):
                with self.assertRaises(OSError):
                    bench.test_record(path, SERIAL, None, 'pattern')
            self.assertEqual(list(path.parent.iterdir()), [path])
            with self.assertRaisesRegex(RuntimeError, 'earlier registration'):
                bench.test_record(path, SERIAL, None, 'pattern')
            self.assertEqual(submit.call_count, 1)

    def test_recovery_discovery_only_accepts_no_credentials_as_absence(self):
        record = {'rp': RP, 'user_id': '19' * 16}
        ctap = Mock()
        ctap.get_assertion.side_effect = CtapError(CtapError.ERR.NO_CREDENTIALS)
        self.assertEqual(bench.discover(ctap, record, None, None), {'outcome': 'not_discoverable'})
        for error in (CtapError(CANCEL), OSError('HID disconnected')):
            ctap.get_assertion.side_effect = error
            with self.assertRaises(type(error)):
                bench.discover(ctap, record, None, None)

    def test_only_the_intended_resident_account_counts_as_present(self):
        record = {'rp': RP, 'user_id': '19' * 16}
        ctap = Mock()
        assertion = ctap.get_assertion.return_value
        assertion.user = {'id': bytes.fromhex(record['user_id'])}
        assertion.credential = {'id': b'credential', 'type': 'public-key'}
        assertion.signature = b'signature'
        assertion.number_of_credentials = 1
        with patch.object(bench, 'check') as check:
            self.assertEqual(bench.discover(ctap, record, None, None),
                             {'outcome': 'discoverable', 'signature_verified': False})
            check.assert_called_once_with(assertion.auth_data, RP)
            assertion.user = {'id': b'other'}
            with self.assertRaisesRegex(ValueError, 'Unexpected resident assertion'):
                bench.discover(ctap, record, None, None)

    def test_registration_requires_es256_on_both_attestation_and_credential(self):
        for attestation_alg, key_alg in [(-8, -7), (-7, -8), (None, -7), (-7, None)]:
            with self.subTest(attestation_alg=attestation_alg, key_alg=key_alg):
                ctap = Mock()
                response = ctap.make_credential.return_value
                response.fmt = 'packed'
                response.att_stmt = {'alg': attestation_alg, 'sig': b'signature'}
                response.auth_data.credential_data.public_key = {3: key_alg}
                with self.assertRaisesRegex(ValueError, 'Expected ES256'):
                    bench.register(ctap, RP, None)

    def test_reserved_intent_is_exclusive_and_retained_in_verified_record(self):
        path = self.gate.parent / 'second.json'
        intent = bench.reserve_registration(path, SERIAL)
        self.assertEqual(json.loads(path.read_text()), intent)
        self.assertEqual(len(bytes.fromhex(intent['user_id'])), 16)
        with self.assertRaises(FileExistsError):
            bench.reserve_registration(path, SERIAL)
        complete = bench.publish_registration(path, intent, {'rp': intent['rp'], 'credential': '01'})
        self.assertEqual(complete, dict(intent, credential='01'))
        self.assertEqual(bench.existing_record(path, SERIAL), complete)


if __name__ == '__main__':
    unittest.main()
