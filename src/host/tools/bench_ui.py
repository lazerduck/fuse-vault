"""Headless input for a dedicated full-debug Fuse Vault test unit."""

import hashlib
import re
import time

from board_bench import SerialTransport
from device_ui import pixels, port_for
from security_probe import Probe
from storage_session import disks_for_device, mounted_partitions


# Values in device_ui.h and access_mode.h; all other scenes are observation-only.
SCENES = {0: 'wait', 1: 'home', 2: 'credential', 3: 'confirm_pattern', 4: 'layers',
          5: 'options', 6: 'review', 7: 'erase_confirm', 8: 'error', 9: 'method',
          10: 'settings', 11: 'approval', 16: 'dashboard'}
MODES = ('locked', 'full', 'passkeys', 'readonly')
CHOICES = {'full': 'SELECT', 'passkeys': 'UP', 'readonly': 'DOWN'}
DIRECTIONS = {'U': 'UP', 'D': 'DOWN', 'L': 'LEFT', 'R': 'RIGHT'}
ROTATED = {'UP': 'DOWN', 'DOWN': 'UP', 'LEFT': 'RIGHT', 'RIGHT': 'LEFT'}
DEFAULT_SETUP = {'profile': 2, 'layers': 1, 'algorithms': [1, 0, 0, 0], 'attempts': 10,
                 'action': 1, 'auto_lock_seconds': 300, 'screen_sleep_seconds': 0}
# Existing debug images omit setup metadata on DESTROYED boards. Reference
# frames from fv_ui_render with DEFAULT_SETUP: UI_STACK on Continue (AES-256)
# and UI_REVIEW on Create (one layer, destruction after 10, idle 5 min, sleep on lock).
DEFAULT_SETUP_FRAMES = {
    ('layers', 3): '3d9571ded7921743494650f57c1a6c644b911e38dfa0b7fc4572758f509cbaf6',
    ('review', 1): 'dc50568c4181fdf3658b1ce1bc84aa59f72c3fcdcfd1a190d14dbede7e0cfa02',
}


def is_destroyed_enrollment(authority):
    # The firmware constructs this terminal state only after verifying the
    # revoked token was fully burned. DESTROY_PENDING is a distinct status.
    return (authority.get('status') == 5 and authority.get('open_result') == 0 and
            authority.get('journal_result') == 0 and authority.get('sequence') == 0 and
            authority.get('credential_generation') == 1 and authority.get('attempts') == 0 and
            authority.get('pending') is False and type(authority.get('token_slot')) is int and
            0 <= authority['token_slot'] < 228)


def validate_pattern(value):
    if not isinstance(value, str) or not re.fullmatch(r'[UDLRudlr]{8,64}', value):
        raise ValueError('A test direction pattern must contain 8 to 64 letters from UDLR.')
    return value.upper()


class BenchUI:
    def __init__(self, serial):
        if not re.fullmatch(r'[0-9A-Fa-f]{16}', serial):
            raise ValueError('Expected a 16-digit hexadecimal Fuse Vault board serial.')
        self.serial = serial.upper()
        self.transport = None

    def __enter__(self):
        self.transport = SerialTransport(str(port_for(self.serial)), product=0x4022)
        self.probe = Probe(self.transport, timeout=5)
        try:
            # Boot recovery and the startup UI can still own the worker when the
            # CDC port appears. Only UISTATE can be read during this interval.
            self._ready()
            info = self.probe.transact('INFO', 'info')
            if (info.get('device_id') != self.serial or info.get('protocol') != 1 or
                    not all(info.get(flag) is True for flag in ('usb_msc', 'device_ui', 'usb_fido', 'debug_screen')) or
                    info.get('debug_session') is not False):
                raise RuntimeError('Expected the selected full MSC/FIDO debug-screen firmware.')
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.transport is not None:
            self.transport.close()
            self.transport = None

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def state(self):
        try:
            state = self.probe.transact('UISTATE', 'ui_state')
        except RuntimeError as error:
            raise RuntimeError('UISTATE unavailable. Use current debug-screen bench firmware.') from error
        if (state.get('schema') != 1 or type(state.get('input_id')) is not int or
                state.get('access') not in range(len(MODES))):
            raise RuntimeError('Unsupported debug UI state.')
        state['scene'] = SCENES.get(state['screen'], 'other')
        state['mode'] = MODES[state['access']]
        for flag in ('busy', 'worker_busy', 'fido_modal', 'unlock_flow', 'unlocked', 'flipped', 'formatting'):
            if state.get(flag) not in (0, 1):
                raise RuntimeError('Incomplete debug UI state.')
            state[flag] = bool(state[flag])
        return state

    def media(self):
        self._ready()
        return self.probe.transact('MEDIA', 'media')

    def _key(self, state, key):
        if state['busy']:
            raise RuntimeError('UI is busy; key was not sent.')
        if state['flipped']:
            key = ROTATED.get(key, key)
        result = self.probe.transact(f'KEY {state["input_id"]} {key}', 'key')
        if result.get('accepted') is not True:
            raise RuntimeError('Device rejected a key. Input was stopped without a retry.')

    def _ready(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.state()
            if not state['busy'] and not state['worker_busy']:
                return state
            time.sleep(0.05)
        raise TimeoutError('Timed out waiting for the UI.')

    def _enter_pattern(self, pattern, start):
        # Never resume a partial entry. Each accepted key must advance the count
        # exactly once in the original modal. A lost acknowledgement ends the run.
        state = start
        for count in range(len(pattern) + 1):
            if (state['busy'] or start['scene'] not in ('credential', 'confirm_pattern') or
                    state['scene'] != start['scene'] or state['profile'] != 2 or
                    state['input_id'] != start['input_id'] or state['entered'] != count or
                    state['fido_modal'] != start['fido_modal'] or state['prompt'] != start['prompt'] or
                    state['flipped'] != start['flipped'] or state.get('setup') != start.get('setup')):
                raise RuntimeError('Credential screen or input changed. No further keys were sent.')
            if count == len(pattern):
                self._key(state, 'SELECT')
                return
            self._key(state, DIRECTIONS[pattern[count]])
            state = self.state()

    def start_setup(self, pattern):
        """Submit ordinary setup once on a consenting sacrificial fixture. Erases the SD."""
        pattern = validate_pattern(pattern)
        home = self._ready()
        status = home['status']
        if (home['scene'] != 'home' or home['mode'] != 'locked' or home['unlocked'] or
                home['fido_modal'] or status not in (0, 1, 5)):
            raise RuntimeError('Setup requires a locked virgin, EMPTY or fully destroyed test board.')
        authority = self.probe.transact('STATE', 'state')
        virgin = (status == 0 and authority.get('open_result') == 1 and authority.get('journal_result') == -1 and
                  all(authority.get(field) == 1 for field in ('mask_blank', 'tokens_blank', 'flash_blank')))
        empty = status == 1 and authority.get('open_result') == 0 and authority.get('journal_result') == 0
        destroyed = status == 5 and is_destroyed_enrollment(authority)
        if not destroyed and (not (virgin or empty) or authority.get('status') != status or
                              authority.get('pending') is not False or authority.get('attempts') != 0 or
                              authority.get('credential_generation') != 0):
            raise RuntimeError('Setup refused. The authority must confirm virgin, EMPTY or fully destroyed state.')
        if mounted_partitions(disks_for_device(self.serial)):
            raise RuntimeError('Unmount the vault volume before starting setup.')

        def step(scene, cursor=0):
            state = self.state()
            legacy_frame = destroyed and state['setup'] is None
            if (state['scene'] != scene or state['cursor'] != cursor or
                    (not legacy_frame and state['setup'] != DEFAULT_SETUP) or
                    state['busy'] or state['worker_busy'] or state['fido_modal'] or state['unlocked'] or
                    state['mode'] != 'locked' or state['status'] != status or state['flipped'] != home['flipped']):
                raise RuntimeError('Unexpected setup screen, selection or settings. No further keys were sent.')
            if legacy_frame and (scene, cursor) in DEFAULT_SETUP_FRAMES:
                frame = self.probe.transact('SCREEN', 'screen')
                data = pixels(frame)
                if state['flipped']:
                    data = data[::-1]
                if (frame.get('busy') is not False or frame.get('allow_mounted') is not False or
                        frame.get('input_id') != state['input_id'] or frame.get('screen') != state['screen'] or
                        hashlib.sha256(data).hexdigest() != DEFAULT_SETUP_FRAMES[scene, cursor]):
                    raise RuntimeError('Unexpected visible setup settings. No confirmation was sent.')
            return state

        self._key(home, 'SELECT')
        self._key(step('method'), 'SELECT')
        self._enter_pattern(pattern, step('credential'))
        self._enter_pattern(pattern, step('confirm_pattern'))
        # "Continue" and "Review" are the last rows of their respective menus.
        self._key(step('layers'), 'UP')
        self._key(step('layers', 3), 'SELECT')
        self._key(step('options'), 'UP')
        self._key(step('options', 4), 'SELECT')
        self._key(step('review'), 'DOWN')
        self._key(step('review', 1), 'SELECT')

    def unlock(self, mode, pattern):
        if mode not in CHOICES:
            raise ValueError('Expected full, passkeys or readonly.')
        pattern = validate_pattern(pattern)
        state = self._ready()
        if (state['scene'] != 'home' or state['fido_modal'] or state['unlocked'] or
                state['status'] != 2 or state['profile'] != 2):
            raise RuntimeError('Expected a locked enrolled test vault with a direction-pattern credential.')
        authority = self.probe.transact('STATE', 'state')
        if (authority.get('journal_result') != 0 or authority.get('status') != 2 or
                authority.get('pending') is not False or type(authority.get('attempts')) is not int):
            raise RuntimeError('Cannot verify the available attempts on the enrolled board.')
        if state['limit_action'] != 5 and state['max_attempts'] - authority['attempts'] <= 1:
            raise RuntimeError('Only one or fewer attempts remain. No credential was submitted.')
        self._key(state, CHOICES[mode])
        credential = self.state()
        if (credential['scene'] != 'credential' or credential['fido_modal'] or not credential['unlock_flow'] or
                credential['requested'] != MODES.index(mode)):
            raise RuntimeError('The selected unlock mode did not open its local credential screen.')
        self._enter_pattern(pattern, credential)
        result = self._ready()
        if result['scene'] != 'dashboard' or not result['unlocked'] or result['mode'] != mode:
            raise RuntimeError('The requested session was not opened. No credential retry was made.')
        return result

    def erase_enrollment(self, expected_slot):
        """Submit one normal erase and verify the old slot's terminal state."""
        dashboard = self._ready()
        if (dashboard['scene'] != 'dashboard' or dashboard['mode'] != 'full' or
                not dashboard['unlocked'] or dashboard['status'] != 2 or dashboard['fido_modal']):
            raise RuntimeError('Erase requires an active enrollment on the Full access dashboard.')
        active = self.probe.transact('STATE', 'state')
        slot = active.get('token_slot')
        if (active.get('open_result') != 0 or active.get('journal_result') != 0 or
                active.get('status') != 2 or active.get('pending') is not False or
                type(expected_slot) is not int or not 0 <= expected_slot < 228 or
                type(slot) is not int or slot != expected_slot):
            raise RuntimeError('The active enrollment does not match the authorised token slot.')

        def step(scene, cursor):
            state = self.state()
            if (state['scene'] != scene or state['cursor'] != cursor or state['status'] != 2 or
                    state['mode'] != 'full' or not state['unlocked'] or state['fido_modal'] or
                    state['busy'] or state['worker_busy'] or state['input_id'] != dashboard['input_id'] or
                    state['flipped'] != dashboard['flipped']):
                raise RuntimeError('Unexpected erase screen, session or selection. Input stopped.')
            return state

        self._key(dashboard, 'SELECT')
        self._key(step('settings', 0), 'DOWN')
        self._key(step('settings', 1), 'SELECT')  # ERASE AND SET UP
        self._key(step('erase_confirm', 0), 'DOWN')  # Initial choice is CANCEL.
        if mounted_partitions(disks_for_device(self.serial)):
            raise RuntimeError('Unmount the vault volume before confirming erase.')
        self._key(step('erase_confirm', 1), 'SELECT')
        home = self._ready(timeout=60)
        if (home['scene'] != 'home' or home['mode'] != 'locked' or home['unlocked'] or
                home['fido_modal'] or home['status'] != 5):
            raise RuntimeError('The device did not report a locked, destroyed enrollment.')
        destroyed = self.probe.transact('STATE', 'state')
        if not is_destroyed_enrollment(destroyed) or destroyed['token_slot'] != slot:
            raise RuntimeError('Cannot confirm destruction of the selected token slot.')
        return destroyed

    def lock(self):
        self._ready()
        if mounted_partitions(disks_for_device(self.serial)):
            raise RuntimeError('Unmount the vault volume before sending LOCK.')
        media = self.probe.transact('LOCK', 'media')
        if media.get('unlocked') is not False or media.get('blocks') != 0:
            raise RuntimeError('Vault did not acknowledge a locked, empty medium.')
        # Core 0 publishes the UI refresh separately from the worker's reply.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = self._ready()
            if state['scene'] == 'home' and not state['unlocked']:
                return state
            time.sleep(0.05)
        raise TimeoutError('The locked home screen did not return.')

    def wait_fido_prompt(self, action, rp, pattern, timeout=55):
        """Answer at most one credential prompt, then stop at the matching approval."""
        if action not in ('register', 'login') or not re.fullmatch(
                r'[a-z0-9-]{1,63}\.fuse-vault\.test', rp):
            raise ValueError('Expected a register/login operation for a Fuse Vault test RP.')
        expected = ('REGISTER ' if action == 'register' else 'SIGN IN ') + rp
        pattern = validate_pattern(pattern)
        credential_sent = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.state()
            if state['scene'] == 'error':
                raise RuntimeError('The device reported an error during the FIDO request.')
            if state['fido_modal'] and not state['busy']:
                if state['prompt'] != expected:
                    raise RuntimeError('Unexpected FIDO operation or site. No approval was sent.')
                if state['scene'] == 'approval':
                    return state
                if state['scene'] != 'credential' or credential_sent:
                    raise RuntimeError('Unexpected or repeated FIDO credential prompt.')
                # The bench starts FIDO operations in a successfully unlocked
                # session. Wrong verification closes that session on the device.
                if (not state['unlocked'] or state['mode'] not in ('full', 'passkeys') or
                        (state['limit_action'] != 5 and state['max_attempts'] <= 1)):
                    raise RuntimeError('Expected an active FIDO-capable test session with an available retry.')
                self._enter_pattern(pattern, state)
                credential_sent = True
            time.sleep(0.05)
        raise TimeoutError('No matching FIDO approval prompt appeared.')

    def respond_to_fido(self, action, rp, pattern, decision='approve', timeout=55, on_prompt=None):
        if decision not in ('approve', 'reject'):
            raise ValueError('Expected approve or reject.')
        state = self.wait_fido_prompt(action, rp, pattern, timeout)
        if on_prompt:
            on_prompt()
        self._key(state, 'SELECT' if decision == 'approve' else 'BACK')
