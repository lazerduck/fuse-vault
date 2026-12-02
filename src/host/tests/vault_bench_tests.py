"""Exercise the bench CLI with fake storage, UI, USB enumeration and power."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_copy
import vault_bench as runner
from bench_storage import TestFile


SERIAL = "1234567890ABCDEF"
PATTERN = "UDLRUDLR"


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Fixture:
    def __init__(self):
        self.address = 2
        self.bay = "5-1"
        self.mode = "locked"
        self.status_code = 2
        self.slot = 0
        self.probe = self
        self.mounted = False
        self.serial_open = False
        self.file = None
        self.hash_matches = True
        self.disk_exposed = False

    def __enter__(self):
        assert not self.serial_open
        self.serial_open = True
        return self

    def close(self):
        self.serial_open = False

    def status(self):
        return {"usb_address": self.address, "usb_path": self.bay}

    def state(self):
        assert self.serial_open
        unlocked = self.mode != "locked"
        return {"scene": "dashboard" if unlocked else "home", "mode": self.mode,
                "status": self.status_code, "busy": False, "worker_busy": False,
                "unlocked": unlocked, "fido_modal": False, "auto_lock_seconds": 60}

    def media(self):
        return {"unlocked": self.disk_exposed, "blocks": 1 if self.disk_exposed else 0}

    def transact(self, command, reply):
        assert self.serial_open and (command, reply) == ('STATE', 'state')
        return {'status': self.status_code, 'token_slot': self.slot, 'open_result': 0,
                'journal_result': 0, 'pending': False}

    def erase_enrollment(self, expected_slot):
        assert self.serial_open and self.mode == 'full' and not self.mounted
        assert self.status_code == 2 and self.slot == expected_slot
        self.mode = 'locked'
        self.status_code = 5
        return self.transact('STATE', 'state')

    def require_unmounted(self):
        assert not self.mounted

    def wait_no_media(self):
        assert self.mode in ("locked", "passkeys")

    def unlock(self, mode, pattern):
        assert self.serial_open and self.mode == "locked" and pattern == PATTERN
        self.mode = mode

    def mount(self, read_only=False):
        assert self.mode == ("readonly" if read_only else "full")
        self.mounted = True
        return Path("/fixture")

    def write_file(self, mib=4, on_started=None):
        assert self.mounted and self.mode == "full"
        self.file = TestFile("sample.bin", mib * 1024 * 1024, "test-hash")
        on_started(self.file.name)
        return self.file

    def verify_file(self, sample):
        assert self.mounted and self.file == sample
        if not self.hash_matches:
            raise RuntimeError("File hash mismatch")

    def remove_file(self, sample):
        assert self.mode == "full"
        self.verify_file(sample)
        self.file = None

    def inspect_file(self, name, max_bytes):
        if self.file is not None and self.file.name == name:
            return {"name": name, "present": True, "size": self.file.size, "sha256": self.file.sha256}
        return {"name": name, "present": False}

    def assert_write_protected(self):
        assert self.mounted and self.mode == "readonly"

    def unmount(self):
        self.mounted = False

    def lock(self):
        assert not self.mounted
        self.mode = "locked"

    def eject(self, *, during_prompt=False):
        self.unmount()
        self.lock()

    def cycle(self, serial, test_mount=None):
        assert serial == SERIAL and not self.serial_open
        assert test_mount == (Path("/fixture") if self.mounted else None)
        self.address += 1
        self.unmount()
        self.lock()


class VaultBenchTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.events = []
        for mock in (patch.object(runner, "VaultStorage", return_value=self.f),
                     patch.object(runner, "BenchUI", return_value=self.f),
                     patch.object(runner, "port_for", return_value=Path(__file__)),
                     patch.object(runner, "time", Clock()),
                     patch.object(runner.socket, "socket"),
                     patch.object(runner.os, "geteuid", return_value=1000)):
            mock.start()
            self.addCleanup(mock.stop)
        self.cycle = MagicMock(side_effect=self.f.cycle)
        self.preflight = MagicMock()
        def request_power(serial, test_mount=None, *, check_only=False):
            if check_only:
                self.preflight(serial)
            else:
                self.cycle(serial, test_mount=test_mount)
        power = patch.object(runner, "cycle_right_bays", request_power)
        power.start()
        self.addCleanup(power.stop)

    def cli(self, scenario, *flags, pattern=PATTERN):
        output = io.StringIO()
        with patch.dict(os.environ), redirect_stdout(output):
            if pattern is None:
                os.environ.pop("FV_BENCH_PATTERN", None)
            else:
                os.environ["FV_BENCH_PATTERN"] = pattern
            result = runner.main([scenario, "--device", SERIAL, *flags])
        self.assertNotIn(PATTERN, output.getvalue())
        self.events = [json.loads(line) for line in output.getvalue().splitlines()]
        return result

    def test_saved_pattern_is_bound_to_serial_with_environment_override(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runner, 'PATTERN_DIR', Path(folder)), \
                patch.object(sys.stdin, 'isatty', return_value=False):
            other = Path(folder) / '0000000000000000.pattern'
            other.write_text(PATTERN)
            other.chmod(0o600)
            self.assertEqual(self.cli('smoke', pattern=None), 1)
            self.cycle.assert_not_called()
            saved = other.rename(Path(folder) / f'{SERIAL}.pattern')
            self.assertEqual(self.cli('smoke', pattern=None), 0)
            saved.write_text('invalid')
            self.assertEqual(self.cli('smoke'), 0)
            self.assertEqual(self.cli('smoke', pattern=None), 1)
            self.assertEqual(self.f.mode, 'locked')

    def test_missing_saved_pattern_uses_masked_prompt(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runner, 'PATTERN_DIR', Path(folder)/'absent'), \
                patch.object(sys.stdin, 'isatty', return_value=True), \
                patch.object(runner.getpass, 'getpass', return_value=PATTERN) as prompt:
            self.assertEqual(self.cli('smoke', pattern=None), 0)
            prompt.assert_called_once()

    def test_saved_pattern_rejects_readable_or_linked_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runner, 'PATTERN_DIR', Path(folder)):
            saved = Path(folder) / f'{SERIAL}.pattern'
            saved.write_text(PATTERN)
            saved.chmod(0o644)
            self.assertEqual(self.cli('smoke', pattern=None), 1)
            target = saved.rename(Path(folder) / 'other.pattern')
            target.chmod(0o600)
            saved.symlink_to(target)
            self.assertEqual(self.cli('smoke', pattern=None), 1)
            self.cycle.assert_not_called()

    def test_smoke_round_trip(self):
        self.assertEqual(self.cli("smoke"), 0)
        self.cycle.assert_called_once_with(SERIAL, test_mount=None)
        self.preflight.assert_called_once_with(SERIAL)
        modes = [item["mode"] for item in self.events if item["event"] == "unlocked"]
        self.assertEqual(modes, ["full", "readonly", "passkeys", "full"])
        self.assertIn("file_verified_after_cycle", [item["event"] for item in self.events])
        self.assertEqual(self.events[-1]["event"], "passed")
        self.assertEqual(self.f.mode, "locked")
        self.assertIsNone(self.f.file)
        self.assertFalse(self.f.serial_open)

    def test_eject_recovers_from_cdc_rebind_without_repeating_eject(self):
        for during_prompt in (False, True):
            with self.subTest(during_prompt=during_prompt):
                b = runner.Bench(SERIAL, PATTERN, lambda *args, **fields: None)
                b.connect()
                self.f.mode = "full"
                self.f.mounted = True
                address = self.f.address
                original_eject = self.f.eject

                def eject(*, during_prompt):
                    original_eject(during_prompt=during_prompt)
                    return "sent"

                def reconnect():
                    self.assertFalse(self.f.serial_open)
                    if connect.call_count == 1:
                        raise OSError(errno.ENODEV, "tty rebinding")
                    b.ui = self.f.__enter__()

                observed_state = self.f.state()
                observed_state.update(mode="locked", scene="home", unlocked=False)
                with patch.object(self.f, "eject", side_effect=eject) as send_eject, \
                        patch.object(b, "connect", side_effect=reconnect) as connect, \
                        patch.object(self.f, "state", side_effect=[OSError(errno.EIO, "stale fd"), observed_state]), \
                        patch.object(self.f, "wait_no_media", wraps=self.f.wait_no_media) as linux_empty:
                    self.assertEqual(b.eject(during_prompt=during_prompt), "sent")
                    send_eject.assert_called_once_with(during_prompt=during_prompt)
                    self.assertEqual(connect.call_count, 3)
                    linux_empty.assert_called_once()
                self.assertEqual(self.f.address, address)
                b.close()

    def test_eject_waits_a_bounded_time_for_exact_serial(self):
        b = runner.Bench(SERIAL, PATTERN, lambda *args, **fields: None)
        b.connect()
        missing = MagicMock()
        missing.exists.return_value = False
        with patch.object(runner, "port_for", return_value=missing) as port, \
                patch.object(self.f, "eject", wraps=self.f.eject) as send_eject:
            with self.assertRaisesRegex(TimeoutError, SERIAL):
                b.eject()
            self.assertTrue(all(args == (SERIAL,) for args, _ in port.call_args_list))
            send_eject.assert_called_once_with(during_prompt=False)
        self.assertFalse(self.f.serial_open)

    def test_resume_uses_only_verified_file_from_this_board(self):
        sample = TestFile('fvbench-' + 'a' * 32 + '.bin', 4 * 1024**2, 'b' * 64)
        self.f.file = sample
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / 'first.jsonl'
            def save(serial):
                report.write_text('\n'.join(json.dumps(e) for e in (
                    {'event': 'start', 'scenario': 'smoke', 'serial': serial},
                    {'event': 'file_synced', **vars(sample)}, {'event': 'failed'})))
            save('FFFFFFFFFFFFFFFF')
            self.assertEqual(self.cli('smoke', '--resume-smoke', str(report)), 1)
            self.assertIs(self.f.file, sample)
            self.assertNotIn('unlocked', [e['event'] for e in self.events])
            save(SERIAL)
            self.assertEqual(self.cli('smoke', '--resume-smoke', str(report)), 0)
            self.assertIn('previously_synced_file_verified', [e['event'] for e in self.events])
            self.assertNotIn('file_created', [e['event'] for e in self.events])
            self.assertIsNone(self.f.file)

    def test_other_bay_reconnect_fails(self):
        def wrong_bay(*args, **kwargs):
            self.f.cycle(*args, **kwargs)
            self.f.bay = "7-1"
        self.cycle.side_effect = wrong_bay
        self.assertEqual(self.cli("smoke"), 1)
        self.assertIn("Same vault did not enumerate", self.events[-1]["reason"])
        self.assertIsNotNone(self.f.file)
        self.assertFalse(self.f.serial_open)

    def test_reconnect_rejects_exposed_media(self):
        def bad_recovery(*args, **kwargs):
            self.f.cycle(*args, **kwargs)
            self.f.disk_exposed = True
        self.cycle.side_effect = bad_recovery
        self.assertEqual(self.cli("smoke"), 1)
        self.assertIn("still exposes media", self.events[-1]["reason"])
        self.assertIsNotNone(self.f.file)

    def test_hash_mismatch_preserves_evidence(self):
        def corrupt(*args, **kwargs):
            self.f.cycle(*args, **kwargs)
            self.f.hash_matches = False
        self.cycle.side_effect = corrupt
        self.assertEqual(self.cli("smoke"), 1)
        self.assertIn("hash mismatch", self.events[-1]["reason"])
        self.assertIsNotNone(self.f.file)
        self.assertEqual(self.f.mode, "locked")

    def test_destructive_selections_require_explicit_options(self):
        for args in [("interrupt-copy",), ("interrupt-format",),
                     ("interrupt-passkey", "--record", "control.json", "--trial-record", "second.json"),
                     ("interrupt-passkey", "--disposable-media", "--record", "control.json"),
                     ("interrupt-passkey", "--disposable-media", "--trial-record", "second.json"),
                     ("interrupt-passkey", "--disposable-media", "--record", "control.json",
                      "--trial-record", "control.json"),
                     ("interrupt-format", "--sacrificial-board"),
                     ("interrupt-format", "--disposable-media")]:
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    self.cli(*args)
                self.assertEqual(exc.exception.code, 2)
        self.cycle.assert_not_called()
        self.preflight.assert_not_called()
        self.assertFalse(self.f.serial_open)

    def test_probe_leaves_active_session_alone(self):
        self.f.mode = "full"
        self.f.mounted = True
        self.assertEqual(self.cli("probe"), 0)
        self.assertTrue(self.f.mounted)
        self.assertEqual(self.f.mode, "full")
        self.assertFalse(self.f.serial_open)
        self.preflight.assert_not_called()
        self.cycle.assert_not_called()

    def test_occupied_enrollment_refuses_format_even_with_flags(self):
        self.assertEqual(self.cli("interrupt-format", "--sacrificial-board", "--disposable-media"), 1)
        self.assertIn("unused or empty sacrificial board", self.events[-1]["reason"])
        self.assertIsNone(self.f.file)
        self.cycle.assert_not_called()

    def test_erase_requires_named_active_slot(self):
        flags = ('--sacrificial-board', '--disposable-media', '--erase-enrollment-slot', '1')
        self.assertEqual(self.cli('interrupt-format', *flags), 1)
        self.preflight.assert_not_called()
        self.assertEqual(self.f.status_code, 2)
        self.f.status_code = 5
        self.assertEqual(self.cli('interrupt-format', *flags), 1)
        self.assertEqual(self.f.mode, 'locked')

    def test_erase_then_interrupt_setup_using_saved_pattern(self):
        flags = ('--sacrificial-board', '--disposable-media', '--erase-enrollment-slot', '0')
        ui_state = self.f.state
        def state():
            return {**ui_state(), 'formatting': self.f.status_code == 5}
        def cycle(serial, test_mount):
            self.f.cycle(serial, test_mount)
            self.f.slot = 1
            self.f.status_code = 1
        self.cycle.side_effect = cycle
        with patch.object(self.f, 'state', side_effect=state), \
                patch.object(self.f, 'start_setup', create=True) as start, \
                patch.object(runner, 'saved_pattern', return_value=PATTERN) as saved:
            self.assertEqual(self.cli('interrupt-format', *flags, pattern=None), 0)
        saved.assert_called_once_with(SERIAL)
        start.assert_called_once_with(PATTERN)
        self.cycle.assert_called_once()
        self.assertEqual([e['token_slot'] for e in self.events if 'token_slot' in e], [0, 0, 1])
        self.assertEqual(self.f.mode, 'locked')

    def test_failed_power_preflight_leaves_fixture_locked(self):
        self.preflight.side_effect = RuntimeError("No sudo ticket for installed helper")
        self.assertEqual(self.cli("smoke"), 1)
        self.assertEqual(self.f.mode, "locked")
        self.assertIsNone(self.f.file)
        self.assertFalse(self.f.serial_open)
        self.cycle.assert_not_called()

    def test_setup_interruption_uses_observed_sd_formatting(self):
        for recovered, expected_exit in [(1, 0), (2, 2)]:
            with self.subTest(recovered=recovered):
                self.f.status_code = 0
                original_state = self.f.state
                formatting = False

                def state():
                    snapshot = original_state()
                    snapshot['formatting'] = formatting and self.f.status_code == 0
                    if snapshot['formatting']:
                        snapshot['scene'] = 'wait'
                        snapshot['busy'] = True
                    return snapshot

                def start_setup(pattern):
                    nonlocal formatting
                    self.assertEqual(pattern, PATTERN)
                    formatting = True

                def cycle(serial, test_mount):
                    self.assertTrue(formatting)
                    self.f.cycle(serial, test_mount)
                    self.f.status_code = recovered

                self.cycle.side_effect = cycle
                self.cycle.reset_mock()
                with patch.object(self.f, 'start_setup', start_setup, create=True), patch.object(self.f, 'state', state):
                    code = self.cli('interrupt-format', '--sacrificial-board', '--disposable-media')
                self.assertEqual(code, expected_exit)
                self.cycle.assert_called_once()
                self.assertEqual(self.f.mode, 'locked')
                self.assertIn('sd_formatting_observed', [item['event'] for item in self.events])

    def test_missed_formatter_stops_without_cut(self):
        self.f.status_code = 1
        with patch.object(self.f, 'serial_open', True):
            home = self.f.state()
        with patch.object(self.f, 'start_setup', create=True) as start, \
                patch.object(self.f, 'state', return_value={**home, 'formatting': False}):
            code = self.cli('interrupt-format', '--sacrificial-board', '--disposable-media')
        start.assert_called_once_with(PATTERN)
        self.assertEqual(code, 2)
        self.cycle.assert_not_called()

    def passkey_trial(self, *, visible=True, reply='lost', second='not_discoverable',
                      control_lost=False, inspect_only=False):
        """Keep CLI, board rediscovery and lock checks live; replace the HID endpoint."""
        self.cycle.reset_mock()
        self.preflight.reset_mock()
        before = self.f.address
        history = []
        approved = False
        first = {'serial': SERIAL, 'rp': 'a' * 16 + '.fuse-vault.test', 'credential': '01'}
        intent = {'serial': SERIAL, 'rp': 'b' * 16 + '.fuse-vault.test', 'user_id': '34' * 16}
        acknowledgement = {'rp': intent['rp'], 'credential': '02'}
        state = self.f.state
        client = MagicMock()

        def observe():
            return {**state(), 'registration_saving': int(visible and approved and self.f.address == before)}

        def approve(action, rp, pattern):
            nonlocal approved
            self.assertEqual((action, rp, pattern), ('register', intent['rp'], PATTERN))
            approved = True

        def control_sign_in(serial, ui, pattern, record):
            self.assertEqual((serial, ui, pattern, record), (SERIAL, self.f, PATTERN, first))
            history.append(('control', self.f.address))
            if control_lost and self.f.address != before:
                raise RuntimeError('First passkey failed verification after the cut')

        def reserve(path, serial):
            self.assertEqual(serial, SERIAL)
            with path.open('x') as stream:
                json.dump(intent, stream)
            return intent

        def publish(path, reserved, received):
            self.assertEqual((reserved, received), (intent, acknowledgement))
            completed = dict(intent, credential=received['credential'])
            path.write_text(json.dumps(completed))
            return completed

        @contextmanager
        def pending(serial, action, record):
            self.assertEqual((serial, action, record), (SERIAL, 'register', intent))

            def read(*, timeout, after_registration_cut=False):
                if after_registration_cut:
                    self.assertNotEqual(self.f.address, before)
                    if reply == 'invalid':
                        raise ValueError('Invalid registration reply')
                    return acknowledgement if reply == 'racing' else None
                if reply == 'early':
                    return acknowledgement
                raise TimeoutError('HID request is pending')
            yield None, read

        def inspect(serial, ui, pattern, record):
            self.assertEqual((serial, ui, pattern), (SERIAL, self.f, PATTERN))
            self.assertEqual(record['user_id'], intent['user_id'])
            history.append(('inspect', self.f.address))
            if second == 'not_discoverable':
                return {'outcome': second}
            return {'outcome': second, 'signature_verified': bool(record.get('credential'))}

        client.existing_record.side_effect = lambda path, serial: json.loads(path.read_text())
        client.exercise.side_effect = control_sign_in
        client.reserve_registration.side_effect = reserve
        client.publish_registration.side_effect = publish
        client.pending_request.side_effect = pending
        client.inspect_registration.side_effect = inspect
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, {'bench_passkeys': client}), \
                patch.object(self.f, 'state', side_effect=observe), \
                patch.object(self.f, 'respond_to_fido', side_effect=approve, create=True):
            control = Path(folder) / 'control.json'
            trial = Path(folder) / 'trial.json'
            control.write_text(json.dumps(first))
            flags = ['--inspect-only'] if inspect_only else ['--disposable-media']
            if inspect_only:
                trial.write_text(json.dumps(intent))
            code = self.cli('interrupt-passkey', '--record', str(control), '--trial-record', str(trial), *flags)
        self.assertEqual(self.f.mode, 'locked')
        self.assertFalse(self.f.serial_open)
        return code, client, history

    def test_interrupted_registration_outcomes(self):
        for reply, second, expected_code in [('lost', 'not_discoverable', 0),
                                             ('lost', 'discoverable', 2),
                                             ('invalid', 'not_discoverable', 1),
                                             ('racing', 'discoverable', 2),
                                             ('racing', 'not_discoverable', 1)]:
            with self.subTest(reply=reply, second=second):
                address = self.f.address
                code, client, history = self.passkey_trial(reply=reply, second=second)
                self.assertEqual(code, expected_code, self.events)
                self.cycle.assert_called_once_with(SERIAL, test_mount=None)
                self.assertEqual(history, [('control', address), ('control', address + 1),
                                           ('inspect', address + 1)])
                client.reserve_registration.assert_called_once()
                client.pending_request.assert_called_once()

    def test_completed_registration_does_not_trigger_power_cut(self):
        for visible in (True, False):
            with self.subTest(visible=visible):
                code, client, _ = self.passkey_trial(visible=visible, reply='early', second='discoverable')
                self.assertEqual(code, 2, self.events)
                self.cycle.assert_not_called()
                client.publish_registration.assert_called_once()

    def test_unobserved_passkey_save_times_out_without_cut(self):
        code, client, _ = self.passkey_trial(visible=False)
        self.assertEqual(code, 2, self.events)
        self.cycle.assert_not_called()
        client.reserve_registration.assert_called_once()
        client.publish_registration.assert_not_called()

    def test_lost_control_fails_even_after_observed_write(self):
        code, client, _ = self.passkey_trial(control_lost=True)
        self.assertEqual(code, 1, self.events)
        self.cycle.assert_called_once()
        client.inspect_registration.assert_called_once()

    def test_inspection_never_registers_or_cuts_power(self):
        code, client, history = self.passkey_trial(inspect_only=True)
        self.assertEqual(code, 0, self.events)
        self.preflight.assert_not_called()
        self.cycle.assert_not_called()
        client.pending_request.assert_not_called()
        client.reserve_registration.assert_not_called()
        self.assertEqual(history, [('control', self.f.address), ('inspect', self.f.address)])

    def copy(self):
        factory = patch.object(bench_copy, "CopyWorker")
        worker = factory.start().return_value.__enter__.return_value
        self.addCleanup(factory.stop)
        worker.wait_started.return_value = "in-flight.bin"
        worker.wait_progress.return_value = 1024 * 1024
        worker.bytes_synced = 1024 * 1024
        return worker

    def test_finished_copy_does_not_trigger_cut(self):
        worker = self.copy()
        worker.running.return_value = False
        self.assertEqual(self.cli("interrupt-copy", "--disposable-media"), 2)
        self.assertEqual(self.events[-1]["event"], "inconclusive")
        self.cycle.assert_not_called()

    def test_race_or_observed_writer_failure_after_cycle(self):
        for error in (None, errno.EIO, errno.ENOSPC):
            with self.subTest(error=error):
                worker = self.copy()
                worker.running.return_value = True
                if error:
                    worker.finish.side_effect = bench_copy.CopyError("writer failed", error)
                result = self.cli("interrupt-copy", "--disposable-media")
                self.assertEqual(result, {None: 2, errno.EIO: 0, errno.ENOSPC: 1}[error])
                self.cycle.assert_called_with(SERIAL, test_mount=Path("/fixture"))
                if error == errno.EIO:
                    self.assertIn("recovered_files", [item["event"] for item in self.events])
                self.assertIsNotNone(self.f.file)

    def test_cut_reports_partial_file_even_if_control_cannot_be_read(self):
        worker = self.copy()
        worker.running.return_value = True
        worker.finish.side_effect = bench_copy.CopyError('disconnected', errno.EIO)
        def inspect(name, max_bytes):
            if name == self.f.file.name:
                raise OSError(errno.EIO, 'could not read control')
            return {'name': name, 'present': True, 'size': 13, 'sha256': 'mismatch'}
        with patch.object(self.f, 'inspect_file', side_effect=inspect):
            self.assertEqual(self.cli('interrupt-copy', '--disposable-media'), 1)
        observed = next(e for e in self.events if e['event'] == 'recovered_files')
        self.assertIn('read_error', observed['control_file'])
        self.assertFalse(observed['interrupted_file']['matches_source_prefix'])
        self.assertEqual(self.f.mode, 'locked')


if __name__ == "__main__":
    unittest.main()
