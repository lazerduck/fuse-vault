"""Host-side safety and independent test vectors for the RAM-only bench."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import account_bench as bench
import board_check


class BenchTests(unittest.TestCase):
    def test_health_results_are_independent_of_sd_and_protocol_success(self):
        report = dict(ok=True, sd_ok=True, initializations=4, matched_pairs=256, sectors_per_read=8,
                      rng_groups=256, rng_blocks=4096, rng_failures=0, rng_status_or=0, timeouts=0,
                      autocorrelation=0, continuous=0, von_neumann=0)
        self.assertTrue(board_check.source_passed(report) and board_check.card_passed(report))
        for key in ('rng_groups', 'rng_blocks', 'rng_failures', 'rng_status_or', 'timeouts',
                    'autocorrelation', 'continuous', 'von_neumann'):
            failed = dict(report, **{key: 1})
            self.assertTrue(board_check.card_passed(failed))
            self.assertFalse(board_check.source_passed(failed))
        for key in ('sd_ok', 'initializations', 'matched_pairs', 'sectors_per_read'):
            failed = dict(report, **{key: 0})
            self.assertTrue(board_check.source_passed(failed))
            self.assertFalse(board_check.card_passed(failed))

    def test_only_ram_firmware(self):
        board = bench.Board.__new__(bench.Board)
        with tempfile.TemporaryDirectory() as folder:
            board.root = Path(folder)
            for vid, pid, title in (('cafe', '4022', 'Fuse Vault SECURITY DEBUG'),
                                    ('cafe', '4025', 'Fuse Vault'),
                                    ('cafe', '4026', 'Fuse Vault'),
                                    ('1234', '4026', 'Fuse Vault RAM TEST'),
                                    ('cafe', '4026', 'Fuse Vault RAM TEST')):
                for name, value in zip(('idVendor', 'idProduct', 'product'), (vid, pid, title)):
                    (board.root / name).write_text(value)
                if vid == 'cafe' and title.endswith('RAM TEST'):
                    board.identify()
                else:
                    with self.assertRaises(RuntimeError):
                        board.identify()

    def test_reject_wrong_or_mounted_drive_before_mount(self):
        for size, ro, mount in ((7327460352, False, None), (65536, True, None),
                                (65536, False, '/media/already-mounted')):
            info = dict(name='test', fstype='vfat', size=size, label='FV SEND',
                        mountpoint=mount, ro=ro)
            with patch.object(bench, 'wait_disk'), patch.object(bench, 'command') as command:
                command.return_value = bench.json.dumps(dict(blockdevices=[info]))
                board = Mock(disk=Path('/sys/class/block/test'))
                with self.assertRaisesRegex(RuntimeError, 'size, access or mount'):
                    with bench.transfer_drive(board, 'FV SEND', write=True):
                        self.fail('unsafe mount')
                self.assertEqual(command.call_count, 1)
                self.assertEqual(command.call_args.args[0], 'lsblk')

    def test_transfer_cannot_replace_files(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bench.write_transfer(folder, 'PAIR.FV', bytes(40))
            with self.assertRaises(FileExistsError):
                bench.write_transfer(folder, 'PAIR.FV', b'different')
            with self.assertRaises(RuntimeError):
                bench.write_transfer(folder, '../BACKUP.FV', b'')
            self.assertEqual((folder / 'PAIR.FV').read_bytes(), bytes(40))

    def test_rfc4226(self):
        codes = ['755224', '287082', '359152', '969429', '338314',
                 '254676', '287922', '162583', '399871', '520489']
        self.assertEqual([bench.hotp_value(bench.SEED, i, 6) for i in range(10)], codes)
        self.assertEqual(bench.hotp_value(bench.SEED, 0, 8), '84755224')

    def test_legal_key_reports(self):
        self.assertEqual(bench.key_char(2, 52, True), '@')
        self.assertEqual(bench.key_char(2, 31, False), '@')
        self.assertEqual(bench.key_char(2, 4, True), 'A')
        for mod, key, uk in ((1, 4, True), (0, 40, True), (0, 43, False),
                             (2, 52, False), (2, 31, True)):
            with self.assertRaises(RuntimeError):
                bench.key_char(mod, key, uk)

    def test_no_keystrokes_on_unknown_input(self):
        for invalid, seed in [('ABC', False), ('value\n', False), ('9', True)]:
            with self.assertRaises(ValueError):
                bench.editor_input(invalid, seed)


if __name__ == '__main__':
    unittest.main()
