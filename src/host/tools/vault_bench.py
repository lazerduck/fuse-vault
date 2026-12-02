#!/usr/bin/env python3
"""Run one Fuse Vault bench scenario and record its observable results."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
import errno
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import termios
import time

from bench_power_cycle import cycle_right_bays
from bench_storage import MIB, TEST_NAME, TestFile, VaultStorage
from bench_ui import BenchUI, validate_pattern
from device_ui import port_for


PATTERN_DIR = Path(__file__).resolve().parents[3] / '.bench-local'


def saved_pattern(serial):
    # Open relative to the selected checkout, independently of the caller's cwd.
    # Pin both descriptors while checking ownership and permissions.
    with ExitStack() as stack:
        try:
            directory = os.open(PATTERN_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        stack.callback(os.close, directory)
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('The saved bench pattern directory must be private to your account (0700)')
        try:
            fd = os.open(f'{serial}.pattern', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('The saved bench pattern must be a regular file private to your account (0600)')
        raw = os.read(fd, 67)
        return validate_pattern(raw.removesuffix(b'\n').removesuffix(b'\r').decode('ascii', errors='replace'))


class Inconclusive(Exception):
    """The requested interruption or overlap was not observed."""


def wait_state(ui, predicate, message, timeout):
    deadline = time.monotonic() + timeout
    while True:
        state = ui.state()
        if predicate(state):
            return state
        if time.monotonic() >= deadline:
            raise TimeoutError(message)
        time.sleep(.1)


def is_locked(state):
    return (state['scene'] == 'home' and state['mode'] == 'locked' and
            not any(state[key] for key in ('busy', 'worker_busy', 'unlocked', 'fido_modal')))


class Bench:
    def __init__(self, serial, pattern, log):
        self.serial = serial
        self.pattern = pattern
        self.log = log
        self.disk = VaultStorage(serial)
        self.ui = None

    def connect(self):
        self.ui = BenchUI(self.serial).__enter__()

    def close(self):
        if self.ui:
            self.ui.close()
            self.ui = None

    def locked(self, timeout=20):
        state = wait_state(self.ui, is_locked, 'Vault did not return to locked home', timeout)
        media = self.ui.media()
        if media.get('unlocked') is not False or media.get('blocks') != 0:
            raise RuntimeError('Firmware still exposes media after lock')
        self.disk.wait_no_media()
        self.log('locked', enrollment=state['status'], linux_media_bytes=0)
        return state

    def unlock(self, mode):
        self.ui.unlock(mode, self.pattern)
        self.log('unlocked', mode=mode)
        if mode == 'passkeys':
            self.disk.wait_no_media()

    def reconnect_locked(self, timeout=25):
        # Linux can rebind CDC during a UDisks eject while retaining the same
        # USB address. Reopen by serial and retry only read-only observations.
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            self.close()
            if port_for(self.serial).exists():
                try:
                    self.connect()
                except (OSError, termios.error, RuntimeError) as exc:
                    last_error = exc
                else:
                    try:
                        return self.locked(timeout=max(0, deadline - time.monotonic()))
                    except (OSError, termios.error) as exc:
                        last_error = exc
            time.sleep(.2)
        raise TimeoutError(f'Cannot verify lock after reconnecting the debug port for {self.serial}: {last_error}')

    def eject(self, *, during_prompt=False):
        result = self.disk.eject(during_prompt=during_prompt)
        self.reconnect_locked()
        return result

    def cycle(self, mount=None):
        before = self.disk.status()
        self.close()
        self.log('power_requested', old_address=before['usb_address'], bay=before['usb_path'])
        try:
            cycle_right_bays(self.serial, test_mount=mount)
        except Exception:
            # A missing sudo ticket can leave the original session active.
            try:
                current = self.disk.status()
                if (current['usb_address'] == before['usb_address'] and
                        current['usb_path'] == before['usb_path']):
                    self.connect()
            except (OSError, RuntimeError) as error:
                self.log('power_recovery_unavailable', reason=str(error))
            raise
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                after = self.disk.status()
            except (FileNotFoundError, RuntimeError):
                time.sleep(.2)
                continue
            if (after['usb_address'] != before['usb_address'] and
                    after['usb_path'] == before['usb_path'] and port_for(self.serial).exists()):
                self.log('reconnected', new_address=after['usb_address'], bay=after['usb_path'])
                return self.reconnect_locked()
            time.sleep(.2)
        raise TimeoutError('Same vault did not enumerate at a new USB address in the verified bay')

    def cleanup(self):
        # Only used for a run which started locked and acquired the CDC port.
        # Never replay a credential or setup command on an unexpected screen.
        if self.ui:
            state = self.ui.state()
            if state['scene'] == 'dashboard' and state['unlocked'] and not state['fido_modal']:
                self.disk.unmount()
                self.ui.lock()
                self.log('closed_test_session')


def synced_smoke_file(report, serial):
    events = [json.loads(line) for line in report.read_text().splitlines()]
    if (not events or events[0].get('event') != 'start' or events[0].get('scenario') != 'smoke'
            or events[0].get('serial') != serial or events[-1].get('event') == 'passed'):
        raise ValueError('Expected an unfinished smoke report for this exact vault')
    synced = [event for event in events if event.get('event') == 'file_synced']
    if len(synced) != 1:
        raise ValueError('Report must identify exactly one flushed smoke file')
    event = synced[0]
    if (not TEST_NAME.fullmatch(event.get('name', '')) or event.get('size') != 4 * MIB
            or not re.fullmatch(r'[0-9a-f]{64}', event.get('sha256', ''))):
        raise ValueError('Invalid smoke filename, size or SHA-256 in prior report')
    return TestFile(event['name'], event['size'], event['sha256'])


def smoke(b, args):
    previous = synced_smoke_file(args.resume_smoke, b.serial) if args.resume_smoke else None
    b.unlock('full')
    b.disk.mount()
    if previous:
        b.disk.verify_file(previous)
        sample = previous
        b.log('previously_synced_file_verified', source=str(args.resume_smoke), **asdict(sample))
    else:
        sample = b.disk.write_file(on_started=lambda name: b.log('file_created', name=name))
        b.log('file_synced', **asdict(sample))
    b.eject()
    b.unlock('readonly')
    b.disk.mount(read_only=True)
    b.disk.verify_file(sample)
    b.disk.assert_write_protected()
    b.log('readonly_verified', sha256=sample.sha256, create_error='EROFS')
    b.eject()
    b.unlock('passkeys')
    b.cycle()
    b.unlock('full')
    b.disk.mount()
    b.disk.remove_file(sample)  # Re-reads and verifies the digest before unlinking.
    b.log('file_verified_after_cycle', sha256=sample.sha256)
    b.eject()


def pending_prompt(ui, rp):
    label = 'SIGN IN ' + rp

    def matches(state):
        if state['fido_modal'] and state['prompt'] != label:
            raise RuntimeError('Unexpected relying party or operation appeared')
        return state['fido_modal'] and state['scene'] in ('approval', 'credential')

    return wait_state(ui, matches, 'Test sign-in did not open its prompt', 15)


def passkeys(b, args):
    from bench_passkeys import CtapError, exercise, pending_request, test_record
    b.unlock('passkeys')
    record = test_record(args.record, b.serial, b.ui, b.pattern)
    for decision in ('approve', 'reject', 'cancel'):
        exercise(b.serial, b.ui, b.pattern, record, decision)
        b.log('sign_in_checked', decision=decision)
    b.locked()  # Host cancellation of an active private request ends the session.
    b.unlock('passkeys')
    b.cycle()
    b.unlock('full')
    exercise(b.serial, b.ui, b.pattern, record)
    b.log('signature_verified_after_cycle')
    # A normal host eject invalidates both USB functions in this session.
    b.disk.mount()
    b.disk.unmount()
    with pending_request(b.serial, 'login', record) as (_, result):
        pending_prompt(b.ui, record['rp'])
        eject_reply = b.eject(during_prompt=True)
        pending = result(CtapError.ERR.KEEPALIVE_CANCEL, allow_silence=True, timeout=5)
    b.log('pending_sign_in_closed_by_eject', hid=pending, host_eject=eject_reply)
    b.unlock('readonly')
    exercise(b.serial, b.ui, b.pattern, record, 'readonly')
    if b.ui.state()['mode'] != 'readonly':
        raise RuntimeError('A denied sign-in changed the session mode')
    b.log('readonly_sign_in_denied')
    b.eject()


def cut_registration(b, intent, path):
    from bench_passkeys import pending_request, publish_registration
    cut = False
    reply_error = None
    with pending_request(b.serial, 'register', intent) as (_, result):
        b.ui.respond_to_fido('register', intent['rp'], b.pattern)
        deadline = time.monotonic() + 20
        while True:
            saving = b.ui.state().get('registration_saving')
            if saving not in (0, 1):
                raise RuntimeError('Lost the firmware registration-save indicator')
            try:
                reply = result(timeout=0)
                break
            except TimeoutError:
                pass
            if saving:
                b.log('registration_save_observed')
                b.cycle()
                cut = True
                try:
                    reply = result(timeout=2, after_registration_cut=True)
                except Exception as exc:
                    # Keep the failure even as we independently check each
                    # credential after the observed disconnect.
                    reply = None
                    reply_error = exc
                    b.log('registration_reply_error', reason=str(exc))
                break
            if time.monotonic() >= deadline:
                raise Inconclusive('Save was never observed. Inspect the saved intent before another trial.')
            time.sleep(.005)
        if reply is not None:
            publish_registration(path, intent, reply)
        b.log('registration_reply', received=reply is not None, port_cycled=cut)
    return cut, reply_error


def inspect_passkeys(b, first, second):
    from bench_passkeys import exercise, inspect_registration
    # Check each independently so that a missing control cannot hide the state of
    # the interrupted registration. Never register another credential on recovery.
    try:
        exercise(b.serial, b.ui, b.pattern, first)
        b.log('control_signature_verified')
        control_error = None
    except Exception as exc:
        b.log('control_verification_failed', reason=str(exc))
        control_error = exc
    observed = inspect_registration(b.serial, b.ui, b.pattern, second)
    b.log('second_passkey_observed', **observed)
    if control_error:
        raise RuntimeError('The original passkey did not verify') from control_error
    if second.get('credential') and not observed.get('signature_verified'):
        raise RuntimeError('An acknowledged registration could not be verified during recovery')
    return observed


def interrupt_passkey(b, args):
    from bench_passkeys import existing_record, exercise, reserve_registration
    first = existing_record(args.record, b.serial)
    if not args.inspect_only:
        if b.ui.state().get('registration_saving') != 0:
            raise RuntimeError('Flash the bench image with an idle registration_saving indicator')
        if args.trial_record.exists():
            raise ValueError('The registration intent already exists. Use --inspect-only to check both passkeys.')
        b.unlock('passkeys')
        exercise(b.serial, b.ui, b.pattern, first)
        b.log('control_signature_verified_before_trial')
        intent = reserve_registration(args.trial_record, b.serial)
        b.log('registration_reserved', rp=intent['rp'])
        cut, reply_error = cut_registration(b, intent, args.trial_record)
        if not cut:
            b.ui.lock()
            b.locked()
    second = json.loads(args.trial_record.read_text())
    if second.get('serial') != b.serial or second.get('rp') == first.get('rp'):
        raise ValueError('Expected a distinct trial registration for this board')
    b.unlock('passkeys')
    observed = inspect_passkeys(b, first, second)
    b.ui.lock()
    b.locked()
    if args.inspect_only:
        b.log('inspection_completed_without_power_cycle')
    elif reply_error is not None:
        raise reply_error
    elif not cut or second.get('credential'):
        raise Inconclusive('Registration completed before the interruption could be established')
    elif observed['outcome'] == 'discoverable':
        raise Inconclusive('Second credential survived without a registration reply. The exact cut point is unknown.')


def mixed(b, args):
    from bench_copy import CopyWorker
    from bench_passkeys import pending_request, test_record
    b.unlock('full')
    record = test_record(args.record, b.serial, b.ui, b.pattern)
    mount = b.disk.mount()
    with CopyWorker(b.serial, mount, args.mib) as copy:
        b.log('copy_started', name=copy.wait_started())
        copy.wait_progress()
        started = time.monotonic()
        timing = {}
        def observe_prompt():
            timing['prompt_seconds'] = round(time.monotonic() - started, 3)
            timing['active_at_prompt'] = copy.running()
            timing['synced_at_prompt'] = copy.bytes_synced

        with pending_request(b.serial, 'login', record) as (_, result):
            b.ui.respond_to_fido('login', record['rp'], b.pattern, on_prompt=observe_prompt)
            result()
        sample = copy.finish(timeout=180)
    b.eject()
    b.unlock('full')
    b.disk.mount()
    b.disk.remove_file(sample)
    b.eject()
    b.log('mixed_result', **timing, **asdict(sample))
    if not timing['active_at_prompt'] or timing['synced_at_prompt'] >= sample.size:
        raise Inconclusive('Copy finished before sign-in approval appeared. Use a larger test file.')


def expiry(b, args):
    from bench_passkeys import CtapError, pending_request, test_record
    if b.ui.state()['auto_lock_seconds'] != 60:
        raise ValueError('Set inactivity lock to one minute on the test unit before this scenario')
    b.unlock('passkeys')
    record = test_record(args.record, b.serial, b.ui, b.pattern)
    b.ui.lock()
    b.locked()
    for with_request in (False, True):
        b.unlock('passkeys')
        started = time.monotonic()
        if with_request:
            time.sleep(8)  # Give session expiry a head start on the HID prompt's own timer.
            with pending_request(b.serial, 'login', record) as (_, result):
                pending_prompt(b.ui, record['rp'])
                b.locked(timeout=60)
                result(CtapError.ERR.KEEPALIVE_CANCEL)
        else:
            b.locked(timeout=70)
        elapsed = time.monotonic() - started
        b.log('inactivity_lock', pending_sign_in=with_request, seconds=round(elapsed, 2))
        if not 55 <= elapsed <= 75:
            raise RuntimeError('Lock occurred outside the expected one-minute interval')


def interrupt_copy(b, args):
    from bench_copy import CopyError, CopyWorker
    from bench_storage import expected_prefix_sha256
    b.unlock('full')
    mount = b.disk.mount()
    # A previously committed file provides an independent recovery invariant.
    control = b.disk.write_file(mib=1, on_started=lambda name: b.log('control_created', name=name))
    b.log('control_synced', **asdict(control))
    # A public seed lets the host verify exactly the source bytes covered by
    # the recovered file, even when the interrupted writer lost its final hash.
    seed = os.urandom(16)
    writer_problem = None
    with CopyWorker(b.serial, mount, args.mib, seed=seed) as copy:
        name = copy.wait_started()
        b.log('copy_started', name=name, planned_bytes=args.mib * MIB, source_seed=seed.hex())
        synced = copy.wait_progress()
        if not copy.running():
            copy.finish()
            raise Inconclusive('Copy completed before the power request')
        b.log('copy_in_progress', synced_bytes=synced)
        b.cycle(mount)
        try:
            copy.finish(timeout=30)
        except CopyError as exc:
            if exc.errno not in (errno.EIO, errno.ENODEV, errno.EROFS, errno.ENXIO, errno.ESTALE):
                writer_problem = exc
            b.log('copy_interrupted', errno=exc.errno, synced_bytes=copy.bytes_synced)
        except TimeoutError as exc:
            writer_problem = exc
        else:
            writer_problem = Inconclusive('Writer completed before interruption could be established')
    b.unlock('readonly')
    b.disk.mount(read_only=True)

    def observe(filename, max_bytes):
        try:
            return b.disk.inspect_file(filename, max_bytes=max_bytes)
        except (OSError, RuntimeError) as exc:
            return {'name': filename, 'read_error': str(exc)}

    original = observe(control.name, control.size)
    original['matches_source'] = (original.get('size'), original.get('sha256')) == (control.size, control.sha256)
    observed = observe(name, args.mib * MIB)
    if observed.get('present'):
        expected = expected_prefix_sha256(seed, observed['size'])
        observed.update(expected_sha256=expected, matches_source_prefix=observed['sha256'] == expected)
    b.log('recovered_files', control_sha256=control.sha256, control_file=original, interrupted_file=observed)
    b.eject()
    if not original['matches_source']:
        raise RuntimeError('The fully synced control file could not be verified after reconnect')
    if 'read_error' in observed:
        raise RuntimeError('Reading the interrupted file failed after reconnect')
    if writer_problem:
        raise writer_problem


def interrupt_format(b, args):
    initial = b.ui.state()['status']
    if args.erase_enrollment_slot is not None:
        b.unlock('full')
        # Settle desktop media discovery and unmount the selected FAT volume.
        # An eject would also close the admin session required by the erase menu.
        b.disk.mount()
        b.disk.unmount()
        b.log('erase_requested', token_slot=args.erase_enrollment_slot)
        destroyed = b.ui.erase_enrollment(args.erase_enrollment_slot)
        initial = b.locked()['status']
        if initial != 5:
            raise RuntimeError('Vault did not return to a locked, destroyed enrolment')
        b.log('enrollment_erased', token_slot=destroyed['token_slot'])
    b.log('setup_requested', initial_status=initial)
    b.ui.start_setup(b.pattern)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        state = b.ui.state()
        if state['formatting']:
            b.log('sd_formatting_observed')
            break
        if state['scene'] == 'error':
            raise RuntimeError('The normal setup flow reported an error before the SD-format trial')
        if is_locked(state):
            raise Inconclusive('Setup returned home before the formatter was observed')
        time.sleep(.02)
    else:
        raise Inconclusive('SD formatting was not observed. Inspect the fixture before another setup.')
    recovered = b.cycle()
    authority = b.ui.probe.transact('STATE', 'state')
    slot = authority.get('token_slot')
    if (authority.get('open_result') != 0 or authority.get('journal_result') != 0
            or authority.get('status') != recovered['status'] or authority.get('pending') is not False
            or type(slot) is not int or not 0 <= slot < 228 or slot == args.erase_enrollment_slot):
        raise RuntimeError('Could not verify the recovered enrolment and token slot')
    b.log('recovered_enrollment', status=recovered['status'], token_slot=slot)
    if recovered['status'] == 2:
        b.unlock('passkeys')  # Completed creation before the physical cutoff is a possible outcome.
        b.ui.lock()
        b.locked()
        b.log('setup_committed_and_credential_verified')
        raise Inconclusive('Setup completed before the cut took effect. The new vault returned locked.')
    elif recovered['status'] == 1:
        b.log('setup_interrupted_and_locked', next_action='inspect before any explicit new setup')
    else:
        raise RuntimeError('Unexpected enrollment state after SD formatting was observed')


SCENARIOS = {'smoke': smoke, 'passkeys': passkeys, 'mixed': mixed, 'expiry': expiry,
             'interrupt-copy': interrupt_copy, 'interrupt-format': interrupt_format,
             'interrupt-passkey': interrupt_passkey}


class Report:
    def __init__(self, stream):
        self.stream = stream
        self.start = time.monotonic()

    def __call__(self, event, **data):
        line = json.dumps({'event': event, 'elapsed_s': round(time.monotonic() - self.start, 3),
                           **data}, sort_keys=True)
        if self.stream:
            self.stream.write(line + '\n')
            self.stream.flush()
            os.fsync(self.stream.fileno())
        print(line, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=['probe', 'recovery-model', *SCENARIOS])
    parser.add_argument('--device', type=str.upper, help='exact 16-hex USB board serial')
    parser.add_argument('--report', type=Path, help='new host-side JSON Lines report')
    parser.add_argument('--resume-smoke', type=Path,
                        help='verify and reuse the flushed 4 MiB file from an unfinished smoke report')
    parser.add_argument('--firmware', type=Path, help='record the digest of the supplied UF2 file')
    parser.add_argument('--record', type=Path, help='host path for public test passkey record')
    parser.add_argument('--trial-record', type=Path, help='host path for the second registration in interrupt-passkey')
    parser.add_argument('--inspect-only', action='store_true', help='check both saved test records without another registration or cut')
    parser.add_argument('--mib', type=int, default=32, help='copy size for mixed and interrupt-copy')
    parser.add_argument('--disposable-media', action='store_true',
                        help='allow an unexpected disconnect on the disposable SD card')
    parser.add_argument('--sacrificial-board', action='store_true',
                        help='allow normal enrollment and permanent token use on this test board')
    parser.add_argument('--erase-enrollment-slot', type=int, metavar='N',
                        help='interrupt-format: permanently erase the active vault on this exact slot before setup')
    parser.add_argument('--host-build', type=Path, help='FIDO-enabled CTest build for recovery-model')
    args = parser.parse_args(argv)
    scenario = args.scenario
    if args.erase_enrollment_slot is not None and (scenario != 'interrupt-format' or
                                                  not 0 <= args.erase_enrollment_slot < 228):
        parser.error('--erase-enrollment-slot requires interrupt-format and a slot number from 0 to 227')
    if args.resume_smoke and scenario != 'smoke':
        parser.error('--resume-smoke applies only to smoke')
    if scenario == 'recovery-model' and args.host_build is None:
        parser.error('recovery-model requires --host-build')
    if scenario != 'recovery-model' and not re.fullmatch(r'[0-9A-F]{16}', args.device or ''):
        parser.error('hardware scenarios require --device SERIAL (16 hex digits)')
    if scenario in ('passkeys', 'mixed', 'expiry', 'interrupt-passkey') and not args.record:
        parser.error('supply --record for the reusable public test credential')
    if scenario == 'interrupt-passkey' and not args.trial_record:
        parser.error('supply --trial-record for the second registration')
    if scenario != 'interrupt-passkey' and (args.trial_record or args.inspect_only):
        parser.error('--trial-record and --inspect-only apply only to interrupt-passkey')
    if scenario.startswith('interrupt-') and not args.inspect_only and not args.disposable_media:
        parser.error('this trial requires --disposable-media')
    if scenario == 'interrupt-format' and not args.sacrificial_board:
        parser.error('this trial requires --sacrificial-board as well as --disposable-media')
    paths = [p.resolve() for p in (args.record, args.trial_record, args.report) if p]
    if len(paths) != len(set(paths)):
        parser.error('Credential records and report must be distinct host files')
    if not 1 <= args.mib <= 4095:
        parser.error('--mib must be between 1 and 4095')

    try:
        with ExitStack() as stack:
            stream = stack.enter_context(args.report.open('x')) if args.report else None
            log = Report(stream)
            log('start', scenario=scenario, serial=args.device,
                utc=datetime.now(timezone.utc).isoformat())
            try:
                run(args, log, stack)
            except Exception as exc:
                log('inconclusive' if isinstance(exc, Inconclusive) else 'failed', reason=str(exc))
                return 2 if isinstance(exc, Inconclusive) else 1
            log('passed', scenario=scenario)
            return 0
    except (OSError, KeyboardInterrupt) as exc:
        print(f'Bench stopped: {exc}', file=sys.stderr)
        return 1


def run(args, log, stack):
    secret = os.environ.pop('FV_BENCH_PATTERN', None)
    if args.firmware:
        log('supplied_firmware', sha256=hashlib.sha256(args.firmware.read_bytes()).hexdigest())
    if args.scenario == 'recovery-model':
        from bench_recovery import run_recovery
        log('recovery_tests_passed', tests=run_recovery(args.host_build))
        return
    if os.geteuid() == 0:
        raise RuntimeError('Run this from your desktop account. Only the bay helper uses sudo.')
    lock = stack.enter_context(socket.socket(socket.AF_UNIX))
    lock.bind(f'\0fuse-vault-bench-{os.getuid()}-{args.device}')
    b = Bench(args.device, None, log)
    log('device_found', **b.disk.status())
    b.connect()
    stack.callback(b.close)
    if args.scenario == 'probe':
        state = b.ui.state()
        log('ui_observed', scene=state['scene'], mode=state['mode'], enrollment=state['status'],
            auto_lock_seconds=state['auto_lock_seconds'])
        return
    b.disk.require_unmounted()
    starting = b.locked()
    if args.scenario != 'interrupt-format' and starting['status'] != 2:
        raise ValueError('An enrolled bench unit is required')
    if args.scenario == 'interrupt-format':
        if args.erase_enrollment_slot is not None:
            if starting['status'] != 2:
                raise ValueError('An explicit erase requires the selected slot to be active')
            active = b.ui.probe.transact('STATE', 'state')
            if (active.get('open_result') != 0 or active.get('journal_result') != 0 or
                    active.get('status') != 2 or active.get('pending') is not False or
                    active.get('token_slot') != args.erase_enrollment_slot):
                raise ValueError('The active enrolment does not match the slot selected for erasure')
        elif starting['status'] not in (0, 1, 5):
            raise ValueError('Setup trial requires an unused or empty sacrificial board, a completed erase, '
                             'or explicit permission to erase the active slot')
    if args.scenario in ('smoke', 'passkeys', 'interrupt-copy', 'interrupt-format', 'interrupt-passkey') and not args.inspect_only:
        cycle_right_bays(args.device, check_only=True)
        log('power_fixture_ready')
    if args.scenario in ('passkeys', 'mixed', 'expiry', 'interrupt-passkey'):
        import bench_passkeys  # Verify the host dependency before sending any input.
    if secret is None and (args.scenario != 'interrupt-format' or args.erase_enrollment_slot is not None):
        secret = saved_pattern(args.device)
    if secret is None and not sys.stdin.isatty():
        raise ValueError('Supply FV_BENCH_PATTERN, a saved pattern for the enrolled board, or a terminal')
    b.pattern = validate_pattern(secret if secret is not None else getpass.getpass('Test direction pattern (UDLR): '))
    try:
        SCENARIOS[args.scenario](b, args)
    except BaseException:
        try:
            b.cleanup()
        except Exception as exc:
            log('cleanup_incomplete', reason=str(exc))
        raise


if __name__ == '__main__':
    sys.exit(main())
