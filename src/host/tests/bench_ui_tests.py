"""Exercise the headless bench driver without opening a serial port."""

import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from bench_ui import BenchUI, DEFAULT_SETUP, DEFAULT_SETUP_FRAMES, MODES, ROTATED


SERIAL = '1234567890ABCDEF'
PATTERN = 'UDLRUDLR'
RP = '1234.fuse-vault.test'


def snapshot(screen, **updates):
    state = dict(schema=1, screen=screen, input_id=1, busy=0, worker_busy=0, formatting=0,
                 cursor=0, setup=None, fido_modal=0, prompt='',
                 unlocked=0, access=0, status=2, profile=2, requested=0, unlock_flow=0,
                 flipped=0, entered=0, max_attempts=10, limit_action=1, auto_lock_seconds=60)
    state.update(updates)
    return state


class Transcript:
    def __init__(self, events):
        self.events = iter(events)
        self.sent = []

    def transact(self, command, expected):
        self.sent.append(command)
        name, reply = next(self.events)
        assert command == name, f'Expected {name!r}, received {command!r}'
        return reply


class EraseEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.ui = BenchUI(SERIAL)
        disks = patch('bench_ui.disks_for_device', return_value=['/dev/test'])
        mounts = patch('bench_ui.mounted_partitions', return_value=[])
        disks.start()
        self.addCleanup(disks.stop)
        self.mounts = mounts.start()
        self.addCleanup(mounts.stop)

    def transcript(self, active_slot=8, terminal_slot=8):
        generation = 17
        session = dict(input_id=generation, status=2, unlocked=1, access=1, flipped=1)
        active = dict(status=2, open_result=0, journal_result=0, pending=False, token_slot=active_slot)
        destroyed = dict(status=5, open_result=0, journal_result=0, pending=False, token_slot=terminal_slot,
                         sequence=0, attempts=0, credential_generation=1)
        def key(name):
            return f'KEY {generation} {name}', {'accepted': True}
        # UISTATE cursor is logical. The physical direction is reversed on this fixture.
        return [('UISTATE', snapshot(16, **session)), ('STATE', active), key('SELECT'),
                ('UISTATE', snapshot(10, **session)), key('UP'),
                ('UISTATE', snapshot(10, cursor=1, **session)), key('SELECT'),
                ('UISTATE', snapshot(7, **session)), key('UP'),
                ('UISTATE', snapshot(7, cursor=1, **session)), key('SELECT'),
                ('UISTATE', snapshot(0, busy=1, worker_busy=1)),
                ('UISTATE', snapshot(1, flipped=1, status=5)), ('STATE', destroyed)]

    def test_only_selected_enrollment_erased_and_terminal_state_verified(self):
        events = self.transcript()
        self.ui.probe = Transcript(events)
        self.assertEqual(self.ui.erase_enrollment(8), events[-1][1])
        self.assertEqual(len(self.ui.probe.sent), len(events))
        self.mounts.assert_called_once_with(['/dev/test'])

    def test_slot_mismatch_stops_before_keys(self):
        self.ui.probe = Transcript(self.transcript(active_slot=9))
        with self.assertRaisesRegex(RuntimeError, 'slot'):
            self.ui.erase_enrollment(8)
        self.assertEqual(self.ui.probe.sent, ['UISTATE', 'STATE'])

    def test_mismatched_confirmation_or_new_mount_stops_before_erase(self):
        for changed in ('scene', 'generation', 'selection', 'mounted'):
            with self.subTest(changed=changed):
                events = self.transcript()
                state = events[9][1]
                if changed == 'scene':
                    state['screen'] = 12  # RESET FIDO has its own confirmation.
                elif changed == 'generation':
                    state['input_id'] += 1
                elif changed == 'selection':
                    state['cursor'] = 0
                self.mounts.return_value = ['/test'] if changed == 'mounted' else []
                self.ui.probe = Transcript(events)
                with self.assertRaisesRegex(RuntimeError, 'Unexpected erase|Unmount'):
                    self.ui.erase_enrollment(8)
                self.assertEqual(self.ui.probe.sent.count('KEY 17 SELECT'), 2)

    def test_unverified_post_erase_state_stops_without_resubmission(self):
        events = self.transcript(terminal_slot=9)
        self.ui.probe = Transcript(events)
        with self.assertRaisesRegex(RuntimeError, 'confirm destruction'):
            self.ui.erase_enrollment(8)
        self.assertEqual(len(self.ui.probe.sent), len(events))


class BenchUiTests(unittest.TestCase):
    def setUp(self):
        self.ui = BenchUI(SERIAL)

    def test_unlock_modes_and_rotation(self):
        for mode, choice in [('full', 'SELECT'), ('readonly', 'UP'), ('passkeys', 'DOWN')]:
            with self.subTest(mode=mode):
                access = MODES.index(mode)
                events = [('UISTATE', snapshot(1, flipped=1)), ('STATE', {
                    'journal_result': 0, 'status': 2, 'pending': False, 'attempts': 0}),
                          (f'KEY 1 {choice}', {'accepted': True})]
                for count, key in enumerate(['DOWN', 'UP', 'RIGHT', 'LEFT'] * 2 + ['SELECT']):
                    events.extend([('UISTATE', snapshot(2, input_id=2, flipped=1, unlock_flow=1,
                                                        requested=access, entered=count)),
                                   (f'KEY 2 {key}', {'accepted': True})])
                events.append(('UISTATE', snapshot(16, flipped=1, unlocked=1, access=access)))
                self.ui.probe = Transcript(events)
                self.assertEqual(self.ui.unlock(mode, PATTERN)['mode'], mode)

    def test_never_submits_last_attempt(self):
        self.ui.probe = Transcript([
            ('UISTATE', snapshot(1)), ('STATE', dict(journal_result=0, status=2, pending=False, attempts=9))])
        with self.assertRaisesRegex(RuntimeError, 'attempt'):
            self.ui.unlock('full', PATTERN)
        self.assertEqual(self.ui.probe.sent, ['UISTATE', 'STATE'])

    def test_stale_generation_stops_partial_entry(self):
        self.ui.probe = Transcript([
            ('UISTATE', snapshot(1)),
            ('STATE', dict(journal_result=0, status=2, pending=False, attempts=0)),
            ('KEY 1 SELECT', {'accepted': True}),
            ('UISTATE', snapshot(2, input_id=2, unlock_flow=1, requested=1)),
            ('KEY 2 UP', {'accepted': True}),
            ('UISTATE', snapshot(2, input_id=3, unlock_flow=1, requested=1, entered=1))])
        with self.assertRaisesRegex(RuntimeError, 'input changed'):
            self.ui.unlock('full', PATTERN)
        self.assertEqual(self.ui.probe.sent[-1], 'UISTATE')

    def test_only_matching_site_and_action_get_a_decision(self):
        for decision, key in [('reject', 'BACK'), ('approve', 'SELECT')]:
            frame = snapshot(11, fido_modal=1, prompt=f'SIGN IN {RP}')
            self.ui.probe = Transcript([('UISTATE', frame), (f'KEY 1 {key}', {'accepted': True})])
            self.ui.respond_to_fido('login', RP, PATTERN, decision)
        for mismatch in [f'REGISTER {RP}', 'SIGN IN different.fuse-vault.test', 'RESET ALL PASSKEYS']:
            self.ui.probe = Transcript([('UISTATE', snapshot(11, fido_modal=1, prompt=mismatch))])
            with self.assertRaisesRegex(RuntimeError, 'Unexpected FIDO'):
                self.ui.respond_to_fido('login', RP, PATTERN)
            self.assertEqual(self.ui.probe.sent, ['UISTATE'])

    def test_no_key_retry_on_lost_response(self):
        self.ui.probe = Mock()
        self.ui.probe.transact.side_effect = [snapshot(11, fido_modal=1, prompt=f'SIGN IN {RP}'),
                                              TimeoutError('serial timeout')]
        with self.assertRaises(TimeoutError):
            self.ui.respond_to_fido('login', RP, PATTERN)
        self.assertEqual(self.ui.probe.transact.call_count, 2)

    def test_wait_through_one_reverification_stops_before_approval(self):
        events = []
        for count, key in enumerate(['UP', 'DOWN', 'LEFT', 'RIGHT'] * 2 + ['SELECT']):
            events.extend([('UISTATE', snapshot(2, input_id=2, fido_modal=1, prompt=f'REGISTER {RP}',
                                                 worker_busy=1, unlocked=1, access=2, entered=count)),
                           (f'KEY 2 {key}', {'accepted': True})])
        events.extend([('UISTATE', snapshot(0, busy=1, worker_busy=1)),
                       ('UISTATE', snapshot(11, input_id=4, worker_busy=1, fido_modal=1,
                                            prompt=f'REGISTER {RP}'))])
        self.ui.probe = Transcript(events)
        frame = self.ui.wait_fido_prompt('register', RP, PATTERN)
        self.assertEqual(frame['input_id'], 4)
        self.assertEqual(self.ui.probe.sent[-1], 'UISTATE')

    def test_media_waits_for_worker_after_prompt(self):
        self.ui.probe = Transcript([('UISTATE', snapshot(16, worker_busy=1)),
                                    ('UISTATE', snapshot(16)),
                                    ('MEDIA', {'unlocked': True})])
        self.assertTrue(self.ui.media()['unlocked'])

    @patch('bench_ui.disks_for_device', return_value=[])
    @patch('bench_ui.mounted_partitions', return_value=[])
    def test_setup_uses_two_entries_and_review_before_create(self, _mounts, _disks):
        for status, flipped in ((0, 0), (1, 0), (5, 0), (5, 1)):
            with self.subTest(status=status, flipped=flipped):
                authority = dict(status=status, pending=False, attempts=0, credential_generation=0,
                                 open_result=1-status, journal_result=status-1,
                                 mask_blank=1-status, tokens_blank=1-status, flash_blank=1-status)
                if status == 5:
                    authority.update(open_result=0, journal_result=0, credential_generation=1,
                                     sequence=0, token_slot=2, mask_blank=0, tokens_blank=0, flash_blank=0)
                events = [('UISTATE', snapshot(1, status=status, flipped=flipped)), ('STATE', authority),
                          ('KEY 1 SELECT', {'accepted': True})]
                expected = {}

                def expect(screen, generation, key, **fields):
                    events.append(('UISTATE', snapshot(screen, input_id=generation, status=status, flipped=flipped,
                                                       setup=None if status == 5 else DEFAULT_SETUP, **fields)))
                    point = {4: 'layers', 6: 'review'}.get(screen), fields.get('cursor')
                    if status == 5 and point in DEFAULT_SETUP_FRAMES:
                        data = bytes([screen]) + bytes(12799)
                        expected[point] = hashlib.sha256(data).hexdigest()
                        events.append(('SCREEN', dict(screen=screen, input_id=generation, busy=False,
                                                      allow_mounted=False, format='rgb332', width=160, height=80,
                                                      pixels=(data[::-1] if flipped else data).hex())))
                    if flipped:
                        key = ROTATED.get(key, key)
                    events.append((f'KEY {generation} {key}', {'accepted': True}))

                expect(9, 1, 'SELECT')
                for screen in (2, 3):
                    for count, key in enumerate(['UP', 'DOWN', 'LEFT', 'RIGHT'] * 2 + ['SELECT']):
                        expect(screen, screen, key, entered=count)
                for screen, cursor, key in [(4, 0, 'UP'), (4, 3, 'SELECT'), (5, 0, 'UP'),
                                            (5, 4, 'SELECT'), (6, 0, 'DOWN'), (6, 1, 'SELECT')]:
                    expect(screen, 3, key, cursor=cursor)
                self.ui.probe = Transcript(events)
                with patch.dict(DEFAULT_SETUP_FRAMES, expected):
                    self.ui.start_setup(PATTERN)
                self.assertEqual(len(self.ui.probe.sent), len(events))

                # Interference immediately before the final destructive selection.
                if status == 5:
                    events[-2][1]['pixels'] = '00' * 12800
                else:
                    events[-2][1]['setup'] = dict(DEFAULT_SETUP, attempts=1)
                self.ui.probe = Transcript(events)
                with patch.dict(DEFAULT_SETUP_FRAMES, expected), self.assertRaisesRegex(RuntimeError, 'settings'):
                    self.ui.start_setup(PATTERN)
                self.assertEqual(self.ui.probe.sent[-1], 'SCREEN' if status == 5 else 'UISTATE')

    def test_setup_refuses_interrupted_ambiguous_and_existing_boards(self):
        virgin = dict(open_result=1, journal_result=-1, status=0, attempts=0,
                      credential_generation=0, pending=False, mask_blank=1, tokens_blank=1, flash_blank=1)
        for status, changes in [(0, {'open_result': 2}), (0, {'mask_blank': 0}), (0, {'tokens_blank': -1}),
                                (0, {'flash_blank': 0}), (1, {'journal_result': -1}),
                                (1, {'pending': True}), (2, {}), (3, {}), (4, {}), (5, {}),
                                (5, {'open_result': 0, 'journal_result': 0, 'sequence': 0, 'token_slot': 0,
                                     'credential_generation': 0})]:
            authority = {**virgin, 'status': status, **changes}
            self.ui.probe = Transcript([('UISTATE', snapshot(1, status=status)), ('STATE', authority)])
            with self.assertRaisesRegex(RuntimeError, 'Setup'):
                self.ui.start_setup(PATTERN)
            self.assertFalse(any(command.startswith('KEY') for command in self.ui.probe.sent))

    def test_formatting_is_readable_during_worker_use(self):
        self.ui.probe = Transcript([('UISTATE', snapshot(0, worker_busy=1, busy=1, formatting=1)),
                                    ('UISTATE', snapshot(0, worker_busy=1, busy=1, formatting=0))])
        self.assertIs(self.ui.state()['formatting'], True)
        self.assertIs(self.ui.state()['formatting'], False)


if __name__ == '__main__':
    unittest.main()
