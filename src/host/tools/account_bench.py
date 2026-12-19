#!/usr/bin/env python3
"""Drive only the isolated RAM-test firmware via CDC, raw HID and UDisks."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import select
import subprocess
import termios
import time

from board_bench import SerialTransport
from board_check import source_passed
from device_ui import pixels
from security_probe import Probe

PATTERN = 'UDLRUDLR'
KEYS = dict(U='UP', D='DOWN', L='LEFT', R='RIGHT', S='SELECT', B='BACK')
RAW_INPUT = bytes.fromhex('0631ff0901a1010902150026ff00750895088102c0')
ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789@._'
BASE32 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
SEED = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
MANUAL = 'badger@23'
LOGIN = 'a@b'
(MENU, CARD, ACTIONS, LABEL, LOGIN_PAGE, VALUE, SAVE, DELETE, REVEAL, TYPE,
 TYPING, MESSAGE, TRANSFER, FIRST_SAVE) = range(14)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def passed(message):
    print('PASS  ' + message, flush=True)


def only(paths):
    items = list(paths)
    check(len(items) == 1, 'Expected exactly one matching test interface')
    return items[0]


def editor_input(text, seed=False):
    """Navigate the 13-column on-board editor using normal D-pad events."""
    alphabet = BASE32 if seed else ALPHABET
    row = col = 0
    keys = ''
    for ch in text:
        y, x = divmod(alphabet.index(ch), 13)
        keys += 'D' * (y-row) + 'U' * (row-y)
        width = min(13, len(alphabet) - 13*y)
        col = min(col, width-1)
        steps = (x-col) % width
        keys += ('R' * steps if steps <= width//2 else 'L' * (width-steps)) + 'S'
        row, col = y, x
    keys += 'D' * (3-row)
    if not seed:
        keys += 'R' * (3-col//4)
    return keys + 'S'


def key_char(mod, code, uk):
    check(mod in (0, 2), 'Unexpected modifier')
    if 4 <= code <= 29:
        return chr((65 if mod else 97) + code - 4)
    if mod and code == (52 if uk else 31):
        return '@'
    if code == 45:
        return '_' if mod else '-'
    check(not mod and 30 <= code <= 39, 'Unexpected key code')
    return '1234567890'[code-30]


class Board:
    def __init__(self, port):
        check(re.fullmatch(r'[0-9]+-[0-9.]+', port), 'Use a physical USB port such as 5-1')
        self.root = Path('/sys/bus/usb/devices') / port
        self.identify()
        path = only(self.root.glob('*:1.0/tty/ttyACM*'))
        self.disk = only(self.root.glob('*:1.2/host*/target*/*/block/sd*'))
        self.fido = '/dev/' + only(self.root.glob('*:1.3/*/hidraw/hidraw*')).name
        raw = only(self.root.glob('*:1.4/*/hidraw/hidraw*'))
        check((raw.parent.parent / 'report_descriptor').read_bytes() == RAW_INPUT
              and not list(raw.parent.parent.glob('input/input*/event*')), 'Expected vendor-only HID')
        self.transport = SerialTransport('/dev/' + path.name, product=0x4026)
        # With VMIN=0 a transient empty read can look like a hangup.
        settings = termios.tcgetattr(self.transport.fd)
        settings[6][termios.VMIN] = 1
        termios.tcsetattr(self.transport.fd, termios.TCSANOW, settings)
        self.probe = Probe(self.transport, timeout=12)
        try:
            self.hid = os.open('/dev/' + raw.name, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            self.transport.close()
            raise
        self.pattern = PATTERN

    def identify(self):
        actual = [(self.root / name).read_text().strip() for name in ('idVendor', 'idProduct', 'product')]
        check(actual == ['cafe', '4026', 'Fuse Vault RAM TEST'], 'Refusing non-test board')

    def close(self):
        os.close(self.hid)
        self.transport.close()

    def bench(self, cmd='BENCH'):
        return self.probe.transact(cmd, 'ram_test')

    def state(self):
        return self.probe.transact('UISTATE', 'ui_state')

    def ready(self):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            state = self.state()
            if not state['busy'] and not state['worker_busy']:
                return state
            time.sleep(.02)
        raise TimeoutError('UI did not become ready')

    def page(self, expected, **fields):
        state = self.ready()
        card = self.probe.transact('RAMUI', 'ram_ui')
        check(state['screen'] == 18 and state['access'] == 4 and card['page'] == expected
              and all(card[k] == v for k, v in fields.items()),
              f"Expected account page {expected} {fields}, got screen {state['screen']} and {card}")
        return card

    def keys(self, sequence, generation=None):
        prefix = 'KEY ' if generation is None else f'KEY {generation} '
        for key in sequence:
            check(self.probe.transact(prefix + KEYS[key], 'key')['accepted'], 'Key rejected by board')

    def frame(self):
        return pixels(self.probe.transact('SCREEN', 'screen'))

    def lock(self):
        self.ready()
        check(self.bench('LOCK')['locked'], 'Worker did not lock')
        check(self.ready()['access'] == 0, 'UI did not lock')

    def fixture(self, name):
        self.lock()
        result = self.bench('FIXTURE ' + name)
        check(result['fixture'] == ('A' if name == 'NEW' else name), 'Wrong fixture')
        s = self.ready()
        check(s['screen'] == 1 and s['status'] == 2 and not s['unlocked'], 'Expected enrolled test vault')
        self.pattern = PATTERN

    def unlock(self, mode=4):
        state = self.ready()
        check(state['screen'] == 1 and not state['unlocked'] and not state['flipped'], 'Expected locked home')
        self.keys({1: 'S', 2: 'U', 3: 'D', 4: 'B'}[mode])
        check(self.ready()['requested'] == mode, 'Wrong unlock mode')
        self.keys(self.pattern + 'S')
        check(self.ready()['access'] == mode, 'Test unlock failed')
        if mode == 4:
            self.page(MENU)

    def add(self, option, label, login='', value='', cancel=False):
        self.page(MENU)
        self.keys('D' * option + 'S')
        self.page(LABEL)
        self.keys(editor_input(label))
        self.page(LOGIN_PAGE)
        self.keys(editor_input(login))
        if option != 1:
            self.page(VALUE)
            self.keys(editor_input(value, seed=option in (3, 4)))
        first = not self.page(SAVE)['initialized']
        self.keys('DS')
        if first:
            self.page(FIRST_SAVE)
            check(self.ready()['cursor'] == 0, 'Compatibility warning must default to cancel')
            self.keys('S' if cancel else 'DS')

    def reveal(self):
        self.page(CARD, value_length=0)
        self.keys('SS')
        return self.page(REVEAL)

    def capture(self, login=False, switch=False):
        self.keys('SDS' if login else 'S')
        self.page(TYPE)
        if switch:
            self.keys('R')
        uk = self.page(TYPE)['uk']
        check(not select.select([self.hid], [], [], .04)[0], 'Typing before approval')
        self.keys('DS')
        chars = ''
        while select.select([self.hid], [], [], .15 if chars else 1)[0]:
            data = os.read(self.hid, 64)
            check(len(data) == 8 and not data[1] and not any(data[3:]), 'Unexpected HID report')
            chars += key_char(data[0], data[2], uk)
            check(select.select([self.hid], [], [], 1)[0] and os.read(self.hid, 64) == bytes(8),
                  'Missing all-keys-up report')
        check(chars, 'No captured keys')
        self.page(CARD, value_length=0)
        return chars


def passwords(board):
    board.unlock()
    board.keys('S')
    board.page(CARD, count=0)
    board.keys('B')
    before = board.bench()['writes']
    board.add(1, 'cancel', cancel=True)
    board.page(MENU, initialized=0)
    check(before == board.bench()['writes'], 'Cancelled first save wrote media')
    board.add(2, 'web', LOGIN, MANUAL)
    board.page(CARD, count=1, initialized=1)
    passed('Cancel first save, then approve manual password and login')
    board.reveal()
    board.keys('SS')
    board.page(CARD, value_length=0)
    check(not select.select([board.hid], [], [], .1)[0], 'Default cancel typed a key')
    check(board.capture(login=True) == LOGIN, 'US login mismatch')
    board.reveal()
    check(board.capture(switch=True) == MANUAL, 'UK password mismatch')
    board.page(CARD, uk=1)
    passed('Default typing cancellation and USB press/release reports for US and UK layouts')
    board.keys('B')
    board.add(2, 'web', LOGIN, MANUAL)
    board.page(MESSAGE, status=2)
    board.keys('B')
    board.add(1, 'generated')
    board.page(CARD, index=1, count=2)
    check(board.reveal()['value_length'] == 24, 'Wrong generated length')
    generated = board.capture()
    check(re.fullmatch(r'[a-zA-Z0-9_-]{24}', generated), 'Generated alphabet mismatch')
    board.keys('BB')
    board.unlock()
    board.keys('S')
    board.page(CARD, uk=0, count=2)
    board.keys('R')
    board.reveal()
    check(board.capture() == generated, 'Generated password changed across lock')
    passed('Duplicate rejection, 24-character generator, re-lock, persistence and layout reset')
    return generated


def hotp_value(seed, counter, digits):
    digest = hmac.digest(base64.b32decode(seed), counter.to_bytes(8, 'big'), 'sha1')
    start = digest[-1] & 15
    n = int.from_bytes(digest[start:start+4], 'big') & 0x7fffffff
    return f'{n % 10**digits:0{digits}d}'


def counters(board):
    board.unlock()
    board.add(3, 'bad', value='ABCD')
    board.page(MESSAGE, status=1)
    board.keys('B')
    board.add(3, 'six', value=SEED)
    board.page(CARD, count=3, digits=6)
    for counter in range(10):
        board.reveal()
        check(board.capture() == hotp_value(SEED, counter, 6), 'Six-digit HOTP mismatch')
    passed('Ten RFC 4226 codes verified against an independent implementation')
    for fault, error in [('ENTROPY', -7), ('SYNC', -3)]:
        before = board.bench()['writes']
        board.bench('FAIL NEXT ' + fault)
        board.keys('SS')
        s = board.ready()
        details = board.probe.transact('RAMUI', 'ram_ui')
        check(s['screen'] == 8 and not s['unlocked'] and details['error'] == error,
              f'Expected lock with {fault} error, got {details["error"]}')
        check(details['value_length'] == 0 and not select.select([board.hid], [], [], .1)[0],
              'Code exposed after failed commit')
        if fault == 'ENTROPY':
            check(board.bench()['writes'] == before, 'Random failure modified the account store')
            passed('Random source failure shows a distinct error, withholds the code and locks before any write')
        board.keys('B')
        board.unlock()
        board.keys('S')
        board.page(CARD, count=3)
        board.keys('L')
        board.page(CARD, index=2, digits=6)
    board.reveal()
    check(board.capture() == hotp_value(SEED, 10, 6), 'Failed commit consumed a code')
    passed('Failed RAM media sync withholds the code and locks, re-open resumes at the committed counter')
    board.keys('B')
    board.add(4, 'duplicate', value=SEED)
    board.page(MESSAGE, status=2)
    board.keys('B')
    seed8 = base64.b32encode(b'01234567890123456789').decode()
    board.add(4, 'eight', value=seed8)
    board.page(CARD, count=4, digits=8)
    for i in range(2):
        board.reveal()
        check(board.capture() == hotp_value(seed8, i, 8), 'Eight-digit HOTP mismatch')
    board.keys('SUS')
    board.page(DELETE)
    board.keys('S')
    board.page(CARD, count=4)
    board.keys('SUSDS')
    board.page(CARD, count=3)
    board.keys('BB')
    check(board.ready()['access'] == 0, 'Still unlocked after Back')
    passed('Invalid seed, duplicate seed, eight-digit HOTP, cancel deletion and confirmed deletion')


def command(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def wait_disk(board, sectors):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        board.identify()
        if int((board.disk / 'size').read_text()) == sectors:
            return
        time.sleep(.1)
    raise RuntimeError(f'Expected a {sectors}-sector USB disk')


def wait_for_scan(board):
    # Linux publishes capacity before its partition scan has finished.
    # Withdrawing the disk mid-READ(10) can reset the entire USB device.
    wait_disk(board, 4)
    quiet_since = time.monotonic()
    deadline = quiet_since + 15
    activity = None
    while time.monotonic() - quiet_since < 1.5:
        check(time.monotonic() < deadline, 'Host still probing test volume')
        sample = (board.disk / 'stat').read_text().split()
        if sample != activity or int(sample[8]):
            activity = sample
            quiet_since = time.monotonic()
        time.sleep(.1)
    wait_disk(board, 4)


@contextmanager
def transfer_drive(board, label, write=False):
    """Only mount an identified 64 KiB board RAM disk. Never eject its session."""
    wait_disk(board, 128)
    dev = '/dev/' + board.disk.name
    deadline = time.monotonic() + 12
    while True:
        info = json.loads(command('lsblk', '-Jbndo', 'NAME,FSTYPE,SIZE,LABEL,MOUNTPOINT,RO', dev))
        disk = only(info['blockdevices'])
        if disk['label'] == label and disk['fstype'] == 'vfat':
            break
        check(time.monotonic() < deadline, f'Expected {label}, got {disk["label"]}')
        time.sleep(.2)
    check(disk['size'] == 65536 and disk['ro'] == (label == 'FV BACKUP')
          and not disk['mountpoint'], 'Unexpected size, access or mount status')
    board.identify()
    check(Path('/sys/class/block', disk['name']).resolve() == board.disk.resolve(),
          'Removable drive identity changed')
    options = ('rw' if write else 'ro') + ',nosuid,nodev,noexec'
    command('udisksctl', 'mount', '--no-user-interaction', '--options', options, '--block-device', dev)
    try:
        mount = Path(command('findmnt', '-nr', '--raw', '-o', 'TARGET', '--source', dev)
                     .replace(r'\x20', ' '))
        check(mount.is_mount() and os.stat(mount).st_dev == os.stat(dev).st_rdev, 'Wrong mount')
        board.identify()
        yield mount
    finally:
        command('udisksctl', 'unmount', '--no-user-interaction', '--block-device', dev)


def write_transfer(folder, name, data):
    check(name in ('PAIR.FV', 'BACKUP.FV'), 'Unexpected transfer file')
    with (folder/name).open('xb') as f:
        check(f.write(data) == len(data), 'Short write')
        f.flush()
        os.fsync(f.fileno())
    check((folder/name).read_bytes() == data, 'Failed transfer readback')


def fingerprint(board):
    """Compare the two displayed 128-bit fingerprints pixel-for-pixel."""
    frame = board.frame()
    region = b''.join(frame[y*160+23:y*160+137] for y in [*range(26, 33), *range(36, 43)])
    check(region.count(0x1f) > 100, 'Missing displayed fingerprint')
    return region


def receive(board):
    board.page(MENU)
    board.keys('US')
    board.page(TRANSFER, phase=4)
    image = fingerprint(board)
    with transfer_drive(board, 'FV RECEIVE') as path:
        data = (path / 'PAIR.FV').read_bytes()
        check(len(data) == 40 and data[:8] == b'FVPAIR01' and any(data[8:]), 'Invalid pairing file')
    board.keys('S')
    board.page(TRANSFER, phase=4, status=6)
    check(fingerprint(board) == image, 'Waiting changed the receiver code')
    board.keys('B')
    board.page(MENU)
    wait_disk(board, 0)
    return data, image


def send(board, pairing, receiver_code, cancel=False):
    board.page(MENU)
    board.keys('UUS')
    board.page(TRANSFER, phase=1)
    with transfer_drive(board, 'FV SEND', write=True) as path:
        write_transfer(path, 'PAIR.FV', pairing)
    board.keys('S')
    board.page(TRANSFER, phase=2)
    wait_disk(board, 0)
    check(fingerprint(board) == receiver_code, 'Receiver code mismatch')
    check(board.ready()['cursor'] == 0, 'Send must default to cancel')
    if cancel:
        board.keys('S')
        board.page(MENU)
        return
    board.keys('DS')
    board.page(TRANSFER, phase=3)
    backup_code = fingerprint(board)
    with transfer_drive(board, 'FV BACKUP') as path:
        data = (path / 'BACKUP.FV').read_bytes()
        check(len(data) == 5209 and data[:8] == b'FVBACK01' and data[8:40] == pairing[8:],
              'Unexpected sealed backup')
        check(MANUAL.encode() not in data and base64.b32decode(SEED) not in data, 'Unsealed record')
    board.keys('B')
    board.page(MENU)
    wait_disk(board, 0)
    return data, backup_code


def import_file(board, data, code, *, first=False, damaged=False, count=0):
    board.page(MENU)
    board.keys('US')
    board.page(TRANSFER, phase=4)
    with transfer_drive(board, 'FV RECEIVE', write=True) as path:
        write_transfer(path, 'BACKUP.FV', data)
    board.keys('S')
    board.page(TRANSFER, phase=5)
    wait_disk(board, 0)
    check((fingerprint(board) == code) != damaged, 'Backup code check failed')
    check(board.ready()['cursor'] == 0, 'Import must default to cancel')
    before = board.bench()['writes']
    board.keys('DS')
    if first:
        board.page(FIRST_SAVE)
        check(board.ready()['cursor'] == 0, 'First import must warn and default to cancel')
        board.keys('DS')
    if damaged:
        board.page(MESSAGE, status=8)
    else:
        board.page(TRANSFER, phase=6, count=count)
    if damaged or not count:
        check(before == board.bench()['writes'], 'Failed or duplicate import wrote media')
    board.keys('B')
    board.page(MENU)


def transfers(board, generated=None):
    board.fixture('B')
    board.unlock()
    pair, receiver = receive(board)
    board.fixture('A')
    board.unlock()
    send(board, pair, receiver, cancel=True)
    data, code = send(board, pair, receiver)
    passed('USB pairing file, default cancellation, matching receiver code and read-only sealed backup')
    board.fixture('B')
    board.unlock()
    damaged = data[:-1] + bytes([data[-1] ^ 1])
    import_file(board, damaged, code, first=True, damaged=True)
    passed('Modified backup changes the displayed code and fails authentication without writes')
    import_file(board, data, code, first=True, count=2)
    import_file(board, data, code)
    board.lock()
    board.unlock()
    board.keys('S')
    board.page(CARD, count=2, digits=0)
    board.reveal()
    check(board.capture() == MANUAL, 'Wrong restored manual password')
    board.keys('R')
    board.page(CARD, count=2, digits=0)
    board.reveal()
    actual = board.capture()
    check(len(actual) == 24 and (generated is None or actual == generated), 'Wrong restored random password')
    board.lock()
    passed('Two passwords restored after re-lock, HOTP excluded, repeated import writes nothing')


def prf(board):
    from fido2.ctap import CtapError
    from fido2.ctap2 import Ctap2, ClientPin
    from fido2.ctap2.pin import PinProtocolV1, PinProtocolV2
    from fido2.hid import STATUS, open_device

    rp = 'fv-check.example'
    salts = b''.join(hashlib.sha256(b'WebAuthn PRF\0' + os.urandom(32)).digest() for _ in range(2))

    def check_auth(a):
        check(a.rp_id_hash == hashlib.sha256(rp.encode()).digest() and a.is_user_verified()
              and a.is_user_present() and a.counter == 0 and not int(a.flags) & 0x18,
              'Unexpected RP, UV, presence, counter or backup state')

    def expect_denied(operation):
        try:
            operation()
        except CtapError as exc:
            if exc.code != CtapError.ERR.OPERATION_DENIED:
                raise
        else:
            raise RuntimeError('Private FIDO operation unexpectedly succeeded')

    def approval(action, allow=True):
        def decide(status):
            if status != STATUS.UPNEEDED:
                return
            s = board.state()
            check(s['fido_modal'] and s['screen'] == 11 and s['prompt'] == f'PRF {action} {rp}',
                  'Unexpected FIDO approval prompt')
            board.keys('S' if allow else 'B', s['input_id'])
        return decide

    board.fixture('A')
    with open_device(board.fido) as dev:
        check((dev.descriptor.vid, dev.descriptor.pid) == (0xcafe, 0x4026), 'Wrong FIDO device')
        ctap = Ctap2(dev)
        check({'hmac-secret', 'hmac-secret-mc'} <= set(ctap.info.extensions), 'PRF extensions missing')
        board.unlock()
        wait_disk(board, 0)
        check('FIDO_2_1' in Ctap2(dev).info.versions, 'Public discovery failed')
        expect_denied(lambda: ctap.client_pin(2, ClientPin.CMD.GET_KEY_AGREEMENT))
        board.page(MENU)
        board.lock()
        passed('Accounts permits public FIDO discovery, denies private requests and hides vault files')

        def exchange(protocol):
            key = ctap.client_pin(protocol.VERSION, ClientPin.CMD.GET_KEY_AGREEMENT)[ClientPin.RESULT.KEY_AGREEMENT]
            public, shared = protocol.encapsulate(key)
            encrypted = protocol.encrypt(shared, salts)
            return {1: public, 2: encrypted, 3: protocol.authenticate(shared, encrypted), 4: protocol.VERSION}, shared

        def assertion(protocol, cred, allow=True):
            challenge = os.urandom(32)
            extension, secret = exchange(protocol)
            result = ctap.get_assertion(rp, challenge,
                allow_list=[{'type': 'public-key', 'id': cred.credential_id}],
                options={'up': True, 'uv': True}, extensions={'hmac-secret': extension},
                on_keepalive=approval('SIGN IN', allow))
            check_auth(result.auth_data)
            cred.public_key.verify(bytes(result.auth_data) + challenge, result.signature)
            return protocol.decrypt(secret, result.auth_data.extensions['hmac-secret'])

        previous = None
        for resident in (False, True):
            board.unlock(2)
            protocol = PinProtocolV2()
            extension, secret = exchange(protocol)
            challenge = os.urandom(32)
            make = ctap.make_credential(challenge, {'id': rp}, {'id': os.urandom(16), 'name': 'RAM check'},
                [{'type': 'public-key', 'alg': -7}], options={'rk': resident, 'uv': True},
                extensions={'hmac-secret': True, 'hmac-secret-mc': extension}, on_keepalive=approval('REGISTER'))
            check_auth(make.auth_data)
            cred = make.auth_data.credential_data
            cred.public_key.verify(bytes(make.auth_data) + challenge, make.att_stmt['sig'])
            first = protocol.decrypt(secret, make.auth_data.extensions['hmac-secret-mc'])
            check(len(first) == 64 and first[:32] != first[32:] and first != previous, 'PRF separation failed')
            check(hmac.compare_digest(first, assertion(protocol, cred)), 'Registration PRF mismatch')
            board.lock()
            board.unlock(2)
            check(hmac.compare_digest(first, assertion(PinProtocolV1(), cred)), 'PRF changed after re-open')
            expect_denied(lambda: assertion(protocol, cred, allow=False))
            board.lock()
            previous = first
            passed(('Resident' if resident else 'Non-resident') +
                   ' PRF registration, signature, two salts, protocols 1 and 2, re-open and refusal')


def timeouts(board):
    board.fixture('A')
    board.unlock()
    board.keys('S')
    board.reveal()
    previous = board.ready()['input_id']
    started = time.monotonic()
    while time.monotonic() - started < 25:
        if board.probe.transact('RAMUI', 'ram_ui')['page'] == CARD:
            break
        time.sleep(.25)
    board.page(CARD, value_length=0)
    check(19 <= time.monotonic() - started < 23, 'Expected a 20-second display limit')
    check(not board.probe.transact(f'KEY {previous} SELECT', 'key')['accepted'], 'Stale input accepted')
    passed('20-second auto-hide, value wipe and stale approval rejection')
    board.keys('BUS')
    board.page(TRANSFER, phase=4)
    started = time.monotonic()
    wait_disk(board, 128)
    while time.monotonic() - started < 126 and board.ready()['unlocked']:
        time.sleep(.5)
    check(119 <= time.monotonic() - started < 124 and not board.ready()['unlocked'],
          'Expected transfer to lock after two minutes')
    wait_disk(board, 0)
    passed('Unattended receiver locks and removes the RAM drive after 120 seconds')


def modes(board):
    board.fixture('A')
    for mode in (1, 3, 2, 4):
        board.unlock(mode)
        if mode in (1, 3):
            wait_for_scan(board)
            check(int((board.disk / 'ro').read_text()) == (mode == 3), 'Wrong MSC write protection')
        else:
            wait_disk(board, 0)
        board.keys('B')
        check(board.ready()['access'] == 0, 'Back did not lock')
        wait_disk(board, 0)
    passed('Full and read-only media flags, hidden disk in both restricted modes and local lock')


def change_and_fill(board):
    """Change only the public RAM fixture's pattern, then exercise journal rollover."""
    board.fixture('A')
    board.unlock(1)
    wait_for_scan(board)
    board.keys('SDDS')
    check(board.ready()['screen'] == 2, 'Expected current test pattern prompt')
    board.keys(PATTERN + 'S')
    check(board.ready()['screen'] == 9, 'Expected method choice')
    replacement = 'RLDURLDU'
    board.keys('S' + replacement + 'S' + replacement + 'S')
    check(board.ready()['screen'] == 6, 'Expected credential change review')
    board.keys('DS')
    check(board.ready()['screen'] == 1, 'Expected locked home after change')
    wait_disk(board, 0)
    board.pattern = replacement
    board.unlock()
    board.keys('S')
    board.page(CARD, count=3)
    board.reveal()
    check(board.capture() == MANUAL, 'Manual password lost on credential change')
    board.keys('L')
    board.page(CARD, digits=6)
    board.reveal()
    check(board.capture() == hotp_value(SEED, 11, 6), 'HOTP counter lost on credential change')
    board.keys('B')
    passed('Changing the RAM vault unlock pattern preserves passwords and the HOTP counter')
    for index in range(3, 32):
        board.add(1, ALPHABET[index])
        board.page(CARD, index=index, count=index+1)
        board.keys('B')
    before = board.bench()['writes']
    board.add(1, 'overflow')
    board.page(MESSAGE, status=3)
    check(before == board.bench()['writes'], 'Overflow changed the catalog')
    board.lock()
    board.unlock()
    board.keys('S')
    board.page(CARD, count=32)
    board.reveal()
    check(board.capture() == MANUAL, 'Password lost after journal rollover')
    board.lock()
    passed('32 accounts survive re-lock and journal rollover, 33rd rejected without a write')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True, help='Linux physical USB port, e.g. 5-1')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--bootsel', action='store_true', help='Return an already locked RAM test board to BOOTSEL')
    action.add_argument('--health', action='store_true', help='Only run the hardware random source check while locked')
    args = parser.parse_args()
    board = Board(args.port)
    try:
        board.ready()
        info = board.bench()
        if args.bootsel:
            check(info['locked'] and board.ready()['access'] == 0, 'Lock and unmount test media first')
            wait_disk(board, 0)
            board.bench('BENCH BOOTSEL')
            print('Requested BOOTSEL on the test board')
            return
        check(info['locked'], 'Start with a locked RAM test board')
        wait_disk(board, 0)
        if args.health:
            result = Probe(board.transport, timeout=120).transact('FIXTURE HEALTH', 'health')
            print(json.dumps(result, indent=2), flush=True)
            check(board.ready()['access'] == 0 and board.bench()['locked'], 'Board unexpectedly unlocked')
            if not source_passed(result):
                raise SystemExit('Hardware random source reported a failure. See the counts above.')
            return
        print('Hardware secure-boot policy met', info['boot_policy_met'], flush=True)
        start = time.monotonic()
        board.fixture('NEW')
        check(not board.bench()['rng_failures'], 'TRNG health check failed during creation')
        passed('Independent RAM vaults with on-board entropy, enrollment and authentication')
        modes(board)
        generated = passwords(board)
        board.lock()
        counters(board)
        transfers(board, generated)
        prf(board)
        timeouts(board)
        change_and_fill(board)
        check(board.bench()['locked'], 'Board unexpectedly unlocked')
        print('Final memory statistics', board.probe.transact('SCREEN', 'screen')['ram'])
        passed(f'Board locked with no mounted volume after {time.monotonic()-start:.1f} seconds')
    finally:
        board.close()


if __name__ == '__main__':
    main()
