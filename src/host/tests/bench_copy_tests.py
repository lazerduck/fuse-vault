"""Spawned-worker regression checks with synthetic transfers, without USB access."""
import errno
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_copy
from bench_storage import MIB, TestFile


class SyntheticStorage:
    def __init__(self, serial, expected_mount):
        self.serial = serial
        assert expected_mount == "/test"

    def write_file(self, mib, on_progress, on_started, *, seed):
        assert seed == (bytes(range(16)) if self.serial == "seeded" else None)
        on_started("test.bin")
        if self.serial == "fail":
            raise OSError(errno.EIO, "simulated media removal")
        if self.serial == "stall":
            time.sleep(30)
        for i in range(1, mib + 1):
            on_progress(i * MIB)
        return TestFile("test.bin", mib * MIB, "synthetic")


def synthetic_writer(sender, serial, mount, mib, seed):
    if serial == "crash":
        sender.close()
        return
    with patch.object(bench_copy, "VaultStorage", SyntheticStorage):
        bench_copy._write_copy(sender, serial, mount, mib, seed)


class CopyTests(unittest.TestCase):
    def setUp(self):
        for mock in [patch.object(bench_copy, "_write_copy", synthetic_writer),
                     patch.object(bench_copy.os, "geteuid", return_value=1000)]:
            mock.start()
            self.addCleanup(mock.stop)

    def test_normal_copy_completes_even_if_parent_waits(self):
        with bench_copy.CopyWorker("normal", "/test", 4095) as worker:
            self.assertEqual(worker.wait_started(), "test.bin")
            self.assertGreater(worker.wait_progress(), 0)
            # With thousands of syncs the child must still finish without the
            # parent having to drain notifications throughout the FIDO operation.
            worker.process.join(3)
            self.assertFalse(worker.process.is_alive())
            self.assertFalse(worker.running())
            self.assertEqual(worker.bytes_synced, 4095 * MIB)
            self.assertEqual(worker.finish(), TestFile("test.bin", 4095 * MIB, "synthetic"))

    def test_io_error_preserves_errno(self):
        with bench_copy.CopyWorker("fail", "/test", 4) as worker:
            self.assertEqual(worker.wait_started(), "test.bin")
            with self.assertRaises(bench_copy.CopyError) as caught:
                worker.finish()
            self.assertEqual(caught.exception.errno, errno.EIO)

    def test_seed_reaches_spawned_writer(self):
        with bench_copy.CopyWorker("seeded", "/test", 2, seed=bytes(range(16))) as worker:
            self.assertEqual(worker.finish().size, 2 * MIB)

    def test_timeout_cleans_up_stalled_writer(self):
        with bench_copy.CopyWorker("stall", "/test", 4) as worker:
            self.assertEqual(worker.wait_started(), "test.bin")
            self.assertTrue(worker.running())
            with self.assertRaises(TimeoutError):
                worker.wait_progress(timeout=0.05)
        self.assertTrue(worker.receiver.closed)

    def test_dead_worker_does_not_hang(self):
        with bench_copy.CopyWorker("crash", "/test", 4) as worker:
            with self.assertRaisesRegex(bench_copy.CopyError, "without a result"):
                worker.wait_started(3)


if __name__ == "__main__":
    unittest.main()
