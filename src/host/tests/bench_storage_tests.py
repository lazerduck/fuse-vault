"""Exercise bench storage selection and file operations without a USB device."""
import errno
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_storage as bench


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.usb = self.base / "usb"
        self.block = self.base / "block"
        self.by_id = self.base / "by-id"
        for path in (self.usb, self.block, self.by_id):
            path.mkdir()
        node = self.usb / "5-1"
        node.mkdir()
        for key, val in dict(idVendor="cafe", idProduct="4022", serial="ABCD", devnum="4").items():
            (node / key).write_text(val)
        self.disk = node / "block" / "sda"
        self.part = self.disk / "sda1"
        self.part.mkdir(parents=True)
        (self.disk / "size").write_text("20000")
        (self.disk / "ro").write_text("0")
        (self.disk / "dev").write_text("8:0")
        (self.part / "partition").write_text("1")
        self.mount = self.base / "volume with space"
        self.mount.mkdir()
        dev = self.mount.stat().st_dev
        (self.part / "dev").write_text(f"{os.major(dev)}:{os.minor(dev)}")
        for p in (self.disk, self.part):
            (self.block / p.name).symlink_to(p)
            (p / "holders").mkdir()
        self.mountinfo = self.base / "mountinfo"
        self.mount_line = "36 25 {} / {} rw - vfat /dev/sda1 rw\n".format(
            (self.part / "dev").read_text(), str(self.mount).replace(" ", "\\040"))
        self.mountinfo.write_text(self.mount_line)
        for attr, value in (("USB", self.usb), ("BLOCK", self.block), ("MOUNTINFO", self.mountinfo),
                            ("BY_ID", self.by_id)):
            patcher = patch.object(bench, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.storage = bench.VaultStorage("ABCD", self.mount)

    def test_file_round_trip_and_preserve_mismatch(self):
        starts, progress = [], []
        item = self.storage.write_file(1, progress.append, starts.append)
        self.assertEqual(starts, [item.name])
        self.assertEqual(progress, [bench.MIB])
        self.storage.verify_file(item)
        guard = self.mount / "user.txt"
        guard.write_text("user data")
        with self.assertRaises(ValueError):
            self.storage.remove_file(bench.TestFile("../user.txt", 0, ""))
        with (self.mount / item.name).open("r+b") as f:
            first = f.read(1)[0]
            f.seek(0)
            f.write(bytes([first ^ 1]))
        with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
            self.storage.remove_file(item)
        self.assertTrue((self.mount / item.name).exists())
        self.assertEqual(guard.read_text(), "user data")
        other = self.storage.write_file(1)
        self.storage.remove_file(other)
        self.assertFalse(self.storage.inspect_file(other.name)["present"])

    def test_insufficient_free_space_creates_no_file(self):
        with patch.object(bench.os, "fstatvfs") as query:
            query.return_value.f_bavail = 1
            query.return_value.f_frsize = 4096
            with self.assertRaises(OSError) as failure:
                self.storage.write_file(1)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertEqual(list(self.mount.iterdir()), [])

    def test_reproducible_source_matches_recovered_partial_file(self):
        seed = bytes(range(16))
        item = self.storage.write_file(2, seed=seed)
        self.assertEqual(item.sha256, bench.expected_prefix_sha256(seed, item.size))
        path = self.mount / item.name
        for size in (bench.MIB + 137, bench.MIB, bench.MIB - 1, 1, 0):
            with self.subTest(size=size):
                with path.open("r+b") as output:
                    output.truncate(size)
                digest = bench.expected_prefix_sha256(seed, size)
                self.assertEqual(self.storage.inspect_file(item.name)["sha256"], digest)
                if size:
                    self.assertNotEqual(bench.expected_prefix_sha256(bytes(16), size), digest)
                else:
                    self.assertEqual(digest, hashlib.sha256(b"").hexdigest())

    def test_bad_copy_seed_refused_before_file_creation(self):
        with self.assertRaises(ValueError):
            self.storage.write_file(1, seed=b"")
        self.assertEqual(list(self.mount.iterdir()), [])
        for size in (-1, 4096 * bench.MIB, 1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                bench.expected_prefix_sha256(bytes(16), size)

    def test_wrong_disk_mount_or_fallback_directory(self):
        self.assertEqual(self.storage.status()["mounts"], [str(self.mount)])
        with self.assertRaisesRegex(RuntimeError, "mounted filesystems"):
            self.storage.require_unmounted()
        with self.assertRaisesRegex(RuntimeError, "Expected one connected"):
            bench.VaultStorage("OTHER").status()
        (self.usb / "5-2").symlink_to(self.usb / "5-1")
        with self.assertRaisesRegex(RuntimeError, "found 2"):
            self.storage.status()
        (self.usb / "5-2").unlink()
        self.mountinfo.write_text(self.mount_line * 2)
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            self.storage.write_file(1)
        self.mountinfo.write_text(self.mount_line)
        with self.assertRaisesRegex(RuntimeError, "expected"):
            bench.VaultStorage("ABCD", self.base / "other").write_file(1)
        self.mountinfo.write_text("")
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            self.storage.write_file(1)
        self.assertEqual(list(self.mount.iterdir()), [])

    def test_multi_partition_and_layered_disks_refused_before_eject(self):
        self.mountinfo.write_text("")
        other = self.disk / "sda2"
        other.mkdir()
        (other / "partition").write_text("2")
        with patch.object(bench, "_output") as command:
            with self.assertRaisesRegex(RuntimeError, "Multiple partitions"):
                self.storage.eject()
            (other / "partition").unlink()
            (self.part / "holders" / "dm-1").touch()
            with self.assertRaisesRegex(RuntimeError, "Another block device"):
                self.storage.eject()
            command.assert_not_called()

    def test_ro_requires_device_and_mount_protection(self):
        self.mountinfo.write_text(self.mount_line.replace(" rw ", " ro "))
        with self.assertRaisesRegex(RuntimeError, "unexpected write protection"):
            self.storage.assert_write_protected()
        (self.disk / "ro").write_text("1")
        real_open = os.open

        def fake_open(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                raise OSError(errno.EROFS, "Read-only")
            return real_open(path, flags, *args, **kwargs)

        with patch.object(bench.os, "open", side_effect=fake_open):
            self.storage.assert_write_protected()

    def test_mount_and_eject_select_serial(self):
        self.mountinfo.write_text("")
        (self.by_id / "usb-Fuse_Vault_ABCD9-0:0-part1").symlink_to("/dev/sda1")
        with self.assertRaisesRegex(RuntimeError, "serial-bound"):
            self.storage._device_link(self.storage._nodes()[-1])
        link = self.by_id / "usb-Fuse_Vault_ABCD-0:0-part1"
        link.symlink_to("/dev/sda1")
        commands = []
        drive_serial = "DIFFERENT"

        def command(*args):
            commands.append(args)
            if args[0] == "lsblk":
                return "vfat"
            if args[:2] == ("udisksctl", "mount"):
                self.assertEqual(args[-1], str(link))
                self.mountinfo.write_text(self.mount_line)
                return ""
            if args[:2] == ("udisksctl", "unmount"):
                self.assertEqual(args[-1], str(link))
                self.mountinfo.write_text("")
                return ""
            if args[-1] == "Drive":
                return 'o "/org/freedesktop/UDisks2/drives/vault"'
            if args[-1] == "Serial":
                return f's "{drive_serial}"'
            if "Eject" in args:
                self.assertFalse(self.storage.status()["mounts"])
                (self.disk / "size").write_text("0")
                return ""
            self.fail(f"Unexpected command {args}")

        with patch.object(bench, "_output", side_effect=command):
            self.assertEqual(self.storage.mount(), self.mount)
            with self.assertRaisesRegex(RuntimeError, "drive serial"):
                self.storage.eject()
            self.assertFalse(any("Eject" in cmd for cmd in commands))
            drive_serial = "ABCD"
            self.storage.eject()
            self.assertEqual(sum("Eject" in cmd for cmd in commands), 1)


if __name__ == "__main__":
    unittest.main()
