#!/usr/bin/python3 -I
"""Five-second Framework right-side USB cycle for the identified bench vault."""

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time


INSTALL_DIR = Path("/usr/local/libexec/fuse-vault-bench")
HELPER = INSTALL_DIR / "bench_power_cycle"
FRAMEWORK_TOOL = INSTALL_DIR / "framework_tool"
TOOL_SHA256 = "a58872c6a2c54e79cd3e95bc4a05c8a752437620a79cd19829d138f44c1f482d"
USB_DEVICES = Path("/sys/bus/usb/devices")
BLOCK_DEVICES = Path("/sys/class/block")
MOUNTINFO = Path("/proc/self/mountinfo")
DMI = Path("/sys/class/dmi/id")
TYPEC = Path("/sys/class/typec")


def trusted_program(path):
    # Check before sudo is invoked. Only root can replace the program or any
    # enclosing directory in the installed path.
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f"Untrusted helper directory: {parent}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError(f"Expected a root-owned, write-protected executable: {path}")
    if not info.st_mode & stat.S_IXUSR:
        raise RuntimeError(f"Missing execute permission: {path}")


def cycle_right_bays(serial, test_mount=None, *, check_only=False):
    """Use the existing sudo ticket so a test never pauses for a password mid-copy."""
    if os.geteuid() == 0:
        raise RuntimeError("Run the bench coordinator as your desktop user.")
    trusted_program(HELPER)
    command = ["/usr/bin/sudo", "-n", "--", str(HELPER), serial]
    if check_only:
        command.append("--check")
    if test_mount is not None:
        command.extend(["--test-mount", str(test_mount)])
    result = subprocess.run(command, stdout=sys.stderr, stderr=subprocess.PIPE, text=True)
    if result.returncode:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"Power fixture {'preflight' if check_only else 'cycle'} failed: {detail}")
    if result.stderr:
        sys.stderr.write(result.stderr)


def read_value(path):
    return path.read_text().strip()


def find_vault(serial):
    if not re.fullmatch(r"[0-9A-Fa-f]{16}", serial):
        raise ValueError("Supply the vault's 16-character board serial.")
    matches = []
    for device in USB_DEVICES.iterdir():
        if not (device / "idVendor").is_file() or read_value(device / "idVendor") != "cafe":
            continue
        if read_value(device / "idProduct") not in ("4022", "4023", "4024"):
            continue
        if read_value(device / "serial").upper() == serial.upper():
            matches.append(device.resolve(strict=True))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one connected vault matching {serial}.")
    device = matches[0]
    # The earlier physical test mapped this direct port to the right-hand pair.
    # Do not infer the physical side from a bus number or a device name.
    if device.parent.parent.name != "0000:c3:00.3" or read_value(device / "devpath") != "1":
        raise RuntimeError("The selected vault is outside the verified right-hand test bay.")
    return device


def check_mounts(device, test_mount, caller_uid):
    nodes = [node for node in BLOCK_DEVICES.iterdir() if device in node.resolve().parents]
    disks = [node for node in nodes if not (node / "partition").exists()]
    if len(disks) != 1 or any(any((node / "holders").iterdir()) for node in nodes):
        raise RuntimeError("Expected a single vault disk with no layered block devices.")
    numbers = {read_value(node / "dev") for node in nodes}
    mounts = []
    for line in MOUNTINFO.read_text().splitlines():
        fields, fs = line.split(" - ", 1)
        fields = fields.split()
        if fields[2] in numbers:
            # mountinfo uses octal escapes for spaces, tabs, newlines and backslashes.
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            mounts.append((target, fields[3], fs.split()[0]))
    if test_mount is None:
        if mounts:
            raise RuntimeError("Unmount the vault before a routine power cycle.")
        return
    if not test_mount.is_absolute() or test_mount.resolve(strict=True) != test_mount:
        raise ValueError("--test-mount requires the exact absolute mountpoint.")
    info = test_mount.stat()
    if caller_uid <= 0 or info.st_uid != caller_uid:
        raise RuntimeError("The explicit test mount must be owned by the desktop user running sudo.")
    mounted_device = f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"
    if mounted_device not in numbers or mounts != [(str(test_mount), "/", "vfat")]:
        raise RuntimeError("Expected just the selected vault's FAT filesystem mounted at --test-mount.")


def run_tool(*args):
    # The root process uses neither the caller's PATH nor their configuration.
    result = subprocess.run(
        [str(FRAMEWORK_TOOL), "--driver", "cros-ec", *args], cwd="/",
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LC_ALL": "C"},
        capture_output=True, text=True, timeout=12,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"Framework tool {' '.join(args)} failed: {detail}")
    return result.stdout


def require_right_enabled():
    output = run_tool("--pd-info")
    section = re.search(r"(?ms)^Right / Ports 01\s*\n(.*?)(?=^\S|\Z)", output)
    if not section or not re.search(r"(?m)^\s*Ports Enabled:\s*0, 1\s*$", section[1]):
        raise RuntimeError("Could not confirm that both right-hand ports are enabled.")


def check_charger():
    # UCSI ports 0/1 are the right-hand pair on the verified fixture.
    for name in ("port0", "port1"):
        role = read_value(TYPEC / name / "power_role")
        if (TYPEC / f"{name}-partner").exists() and "[sink]" in role:
            raise RuntimeError("Move the charger off the right-hand pair before cycling it.")


def interrupted(signum, frame):
    raise InterruptedError(f"Interrupted by signal {signum}")


def run_cycle(device):
    # Block termination signals in the restoration window. A timeout in the
    # disable call may mean the write reached the controller.
    signals = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        signal.signal(sig, interrupted)
    try:
        run_tool("--pd-disable", "0")
        time.sleep(5)
        if device.exists():
            raise RuntimeError("Vault remained enumerated during the off interval.")
    finally:
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        try:
            try:
                run_tool("--pd-enable", "0")
                require_right_enabled()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                run_tool("--pd-enable", "0")
                require_right_enabled()
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", help="USB serial of the target vault")
    parser.add_argument("--check", action="store_true", help="verify the fixture without switching power")
    parser.add_argument("--test-mount", type=Path,
                        help="allow interruption of this exact disposable, mounted FAT volume")
    args = parser.parse_args()
    if os.geteuid() != 0 or Path(__file__) != HELPER:
        raise RuntimeError(f"Run the root-owned installed helper using sudo -- {HELPER} SERIAL")
    trusted_program(HELPER)
    trusted_program(FRAMEWORK_TOOL)
    if hashlib.sha256(FRAMEWORK_TOOL.read_bytes()).hexdigest() != TOOL_SHA256:
        raise RuntimeError("Framework tool binary differs from the pinned upstream v0.6.7 release.")
    if (read_value(DMI / "sys_vendor") != "Framework" or
            read_value(DMI / "product_name") != "Laptop 13 (AMD Ryzen AI 300 Series)"):
        raise RuntimeError("This helper is for the Framework Laptop 13 AMD Ryzen AI 300.")
    # Serialize all callers on this host, including two concurrent bench runs.
    directory_fd = os.open(INSTALL_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require_right_enabled()
        check_charger()
        device = find_vault(args.serial)
        check_mounts(device, args.test_mount, int(os.environ.get("SUDO_UID", "-1")))
        if args.check:
            print("Power fixture preflight passed.")
            return
        run_cycle(device)
    finally:
        os.close(directory_fd)
    print("Vault disconnected during the five-second cycle. Both right-hand bays are enabled.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"Power cycle failed: {exc}")
