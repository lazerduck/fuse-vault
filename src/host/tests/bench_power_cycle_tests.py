"""Power helper tests with synthetic sysfs and Framework tool responses."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_power_cycle as power


class PowerCycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.serial = "1234567890ABCDEF"
        self.vault = self.root / "devices/0000:c3:00.3/usb5/5-1"
        self.vault.mkdir(parents=True)
        for name, value in (("idVendor", "cafe"), ("idProduct", "4022"),
                            ("serial", self.serial), ("devpath", "1")):
            (self.vault / name).write_text(value)
        self.usb = self.root / "usb"
        self.usb.mkdir()
        (self.usb / "5-1").symlink_to(self.vault)
        self.block = self.root / "block"
        self.block.mkdir()
        disk = self.vault / "block/sda"
        (disk / "holders").mkdir(parents=True)
        self.mount = self.root / "test volume"
        self.mount.mkdir()
        dev = self.mount.stat().st_dev
        self.number = f"{os.major(dev)}:{os.minor(dev)}"
        (disk / "dev").write_text(self.number)
        (self.block / "sda").symlink_to(disk)
        self.mountinfo = self.root / "mountinfo"
        self.mountinfo.touch()
        self.start_patch(patch.multiple(power, USB_DEVICES=self.usb,
                                        BLOCK_DEVICES=self.block, MOUNTINFO=self.mountinfo))

    def start_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def test_selects_only_verified_direct_bay(self):
        self.assertEqual(power.find_vault(self.serial), self.vault)
        with self.assertRaises(RuntimeError):
            power.find_vault("0000000000000000")
        (self.vault / "devpath").write_text("2.1")
        with self.assertRaises(RuntimeError):
            power.find_vault(self.serial)

    def test_accepts_only_named_disposable_mount(self):
        uid = self.mount.stat().st_uid
        if uid == 0:
            self.skipTest("Disposable-volume mount owner must be an unprivileged user")
        power.check_mounts(self.vault, None, uid)
        path = str(self.mount).replace(" ", r"\040")
        entry = f"12 1 {self.number} / {path} rw - vfat /dev/sda1 rw\n"
        self.mountinfo.write_text(entry)
        with self.assertRaises(RuntimeError):
            power.check_mounts(self.vault, None, uid)
        power.check_mounts(self.vault, self.mount, uid)
        with self.assertRaises(RuntimeError):
            power.check_mounts(self.vault, self.mount, uid + 1)
        self.mountinfo.write_text(entry + entry)
        with self.assertRaises(RuntimeError):
            power.check_mounts(self.vault, self.mount, uid)

    def test_requires_exact_right_pair_and_ignores_other_controllers(self):
        status = self.start_patch(patch.object(power, "run_tool"))
        for ports in ["1", "0", ""]:
            status.return_value = f"Right / Ports 01\n  Ports Enabled:  {ports}\nLeft / Ports 23\n  Ports Enabled:  0, 1\n"
            with self.assertRaises(RuntimeError):
                power.require_right_enabled()
        status.return_value = "Right / Ports 01\n  Ports Enabled:  0, 1\nLeft / Ports 23\n"
        power.require_right_enabled()

    def test_coordinator_reports_helper_stderr(self):
        self.start_patch(patch.object(power.os, "geteuid", return_value=1000))
        self.start_patch(patch.object(power, "trusted_program"))
        run = self.start_patch(patch.object(power.subprocess, "run"))
        run.return_value = power.subprocess.CompletedProcess([], 1, stderr="sudo: a password is required\n")
        for check_only, stage in [(True, "preflight"), (False, "cycle")]:
            with self.subTest(stage=stage):
                with self.assertRaisesRegex(RuntimeError, f"{stage} failed: sudo: a password is required"):
                    power.cycle_right_bays(self.serial, check_only=check_only)
                self.assertIs(run.call_args.kwargs["stdout"], sys.stderr)

    def test_framework_tool_reports_controller_diagnostic(self):
        run = self.start_patch(patch.object(power.subprocess, "run"))
        run.return_value = power.subprocess.CompletedProcess([], 1, "", "controller refused\n")
        with self.assertRaisesRegex(RuntimeError, "Framework tool --pd-info failed: controller refused"):
            power.run_tool("--pd-info")

    def test_restore_after_interruption_or_failure_to_disconnect(self):
        self.start_patch(patch.object(power.signal, "signal"))
        sleep = self.start_patch(patch.object(power.time, "sleep"))
        tool = self.start_patch(patch.object(power, "run_tool"))
        status = self.start_patch(patch.object(power, "require_right_enabled"))
        for stopped, connected, error in [(True, False, InterruptedError), (False, True, RuntimeError)]:
            with self.subTest(stopped=stopped, connected=connected):
                sleep.side_effect = InterruptedError() if stopped else None
                device = Mock()
                device.exists.return_value = connected
                with self.assertRaises(error):
                    power.run_cycle(device)
                self.assertEqual([args.args for args in tool.call_args_list],
                                 [("--pd-disable", "0"), ("--pd-enable", "0")])
                status.assert_called_once()
                status.reset_mock()
                tool.reset_mock()


if __name__ == "__main__":
    unittest.main()
