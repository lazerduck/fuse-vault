"""Linux/UDisks file operations for a single, serial-selected Fuse Vault."""
import errno
import hashlib
import os
import re
import shlex
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


USB = Path("/sys/bus/usb/devices")
BLOCK = Path("/sys/class/block")
BY_ID = Path("/dev/disk/by-id")
MOUNTINFO = Path("/proc/self/mountinfo")
MIB = 1024 * 1024
TEST_NAME = re.compile(r"fvbench-[0-9a-f]{32}\.bin")


def _check_copy_seed(seed):
    if not isinstance(seed, bytes) or len(seed) != 16:
        raise ValueError("A reproducible test payload needs a 16-byte seed")


def _copy_chunk(seed, index, count=MIB):
    # Versioned public fixture format. Each MiB can be regenerated independently.
    source = b"Fuse Vault bench copy v1\0" + seed + index.to_bytes(4, "big")
    return hashlib.shake_256(source).digest(count)


def expected_prefix_sha256(seed, size):
    """Regenerate the original test data up to the recovered byte count."""
    _check_copy_seed(seed)
    if type(size) is not int or not 0 <= size <= 4095 * MIB:
        raise ValueError("Invalid prefix length for the test file")
    digest = hashlib.sha256()
    for offset in range(0, size, MIB):
        digest.update(_copy_chunk(seed, offset // MIB, min(MIB, size - offset)))
    return digest.hexdigest()


@dataclass(frozen=True)
class TestFile:
    name: str
    size: int
    sha256: str


def _read(path):
    return path.read_text().strip()


class CommandRejected(RuntimeError):
    """The host command ran and returned a nonzero exit code."""


def _output(*args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=45,
                                env={**os.environ, "LC_ALL": "C"})
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{args[0]} timed out; check vault and mount state") from error
    if result.returncode:
        raise CommandRejected(f"{args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def _mounts(nodes):
    numbers = {_read(node / "dev") for node in nodes}
    found = []
    for line in MOUNTINFO.read_text().splitlines():
        left, right = line.split(" - ", 1)
        _, _, number, root, target, options, *_ = left.split()
        if number in numbers:
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), target)
            found.append((number, root, Path(target), options.split(","), right.split()[0]))
    return found


class VaultStorage:
    def __init__(self, serial, expected_mount=None):
        if not serial:
            raise ValueError("A board serial number is required")
        self.serial = serial
        self.expected_mount = Path(expected_mount).resolve() if expected_mount else None

    def _usb(self):
        matches = []
        for node in USB.glob("*-*"):
            try:
                if (_read(node / "idVendor") == "cafe" and
                        _read(node / "idProduct") in {"4022", "4023", "4024"} and
                        _read(node / "serial") == self.serial):
                    matches.append(node)
            except FileNotFoundError:
                continue
        if len(matches) != 1:
            raise RuntimeError(f"Expected one connected Fuse Vault with serial {self.serial}, found {len(matches)}")
        return matches[0]

    def _nodes(self):
        usb = self._usb().resolve(strict=True)
        disks = [p for p in BLOCK.iterdir() if p.resolve().is_relative_to(usb)
                 and not (p / "partition").exists()]
        if len(disks) > 1:
            raise RuntimeError("Multiple USB disks belong to the selected vault")
        if not disks:
            return []
        disk = disks[0]
        nodes = [disk, *(p for p in disk.iterdir() if (p / "partition").exists())]
        if len(nodes) > 2:
            raise RuntimeError("Multiple partitions on the selected vault")
        if any(any((node / "holders").iterdir()) for node in nodes):
            raise RuntimeError("Another block device is using the selected vault")
        return nodes

    def status(self):
        usb = self._usb()
        nodes = self._nodes()
        disk = nodes[0] if nodes else None
        return {
            "serial": self.serial,
            "usb_path": usb.name,
            "usb_address": int(_read(usb / "devnum")),
            "disk": f"/dev/{disk.name}" if disk else None,
            "size_bytes": int(_read(disk / "size")) * 512 if disk else None,
            "read_only": bool(int(_read(disk / "ro"))) if disk else None,
            "mounts": [str(m[2]) for m in _mounts(nodes)],
        }

    def require_unmounted(self):
        mounts = _mounts(self._nodes())
        if mounts:
            raise RuntimeError("Vault has mounted filesystems: " + ", ".join(str(m[2]) for m in mounts))

    def _device_link(self, node):
        # sdX names can move to a different device between probes. Use the
        # serial-bearing udev link for actions that change a filesystem mount.
        serial_suffix = re.compile(r"_" + re.escape(self.serial) + r"(?:-\d+:\d+)?(?:-part\d+)?$")
        for link in BY_ID.glob("usb-*"):
            if (serial_suffix.search(link.name) and
                    link.resolve() == Path("/dev") / node.name and node in self._nodes()):
                return str(link)
        raise RuntimeError(f"No serial-bound udev link for vault device {node.name}")

    def wait_no_media(self, timeout=20):
        deadline = time.monotonic() + timeout
        while True:
            state = self.status()
            if state["disk"] and state["size_bytes"] == 0 and not state["mounts"]:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Linux did not report an empty, unmounted vault disk")
            time.sleep(.25)

    def _ready(self, read_only, timeout):
        deadline = time.monotonic() + timeout
        reason = "The selected vault did not expose a single FAT test volume"
        while True:
            nodes = self._nodes()
            if nodes and int(_read(nodes[0] / "size")):
                volume = nodes[-1]
                # Some older vaults have a FAT volume directly on the LUN.
                # Wait for partition discovery and udev before asking UDisks to mount it.
                if _output("lsblk", "--nodeps", "--noheadings", "--output", "FSTYPE",
                           "/dev/" + volume.name) == "vfat":
                    if bool(int(_read(nodes[0] / "ro"))) == read_only:
                        return volume
                    reason = "Kernel disk write-protection does not match the requested vault mode"
            if time.monotonic() >= deadline:
                raise RuntimeError(reason)
            time.sleep(.25)

    def _mounted(self, read_only=None):
        nodes = self._nodes()
        mounts = _mounts(nodes)
        if len(mounts) != 1:
            raise RuntimeError("Expected exactly one filesystem mounted on the selected vault")
        number, root, target, options, fs_type = mounts[0]
        if root != "/" or fs_type != "vfat" or number != _read(nodes[-1] / "dev"):
            raise RuntimeError("Expected the root of the vault FAT filesystem")
        if self.expected_mount and target != self.expected_mount:
            raise RuntimeError(f"Mounted vault at {target}, expected {self.expected_mount}")
        if read_only is not None:
            if bool(int(_read(nodes[0] / "ro"))) != read_only or ("ro" in options) != read_only:
                raise RuntimeError("Vault disk or mount has unexpected write protection")
        major, minor = map(int, number.split(":"))
        return target, os.makedev(major, minor)

    def mount(self, read_only=False, timeout=30):
        volume = self._ready(read_only, timeout)
        if not _mounts(self._nodes()):
            try:
                _output("udisksctl", "mount", "--no-user-interaction", "-b", self._device_link(volume))
            except RuntimeError:
                # The desktop may have mounted the same partition first.
                if not _mounts(self._nodes()):
                    raise
        return self._mounted(read_only)[0]

    def unmount(self):
        nodes = self._nodes()
        if _mounts(nodes):
            self._mounted()
            _output("udisksctl", "unmount", "--no-user-interaction", "-b", self._device_link(nodes[-1]))
        self.require_unmounted()

    def eject(self, *, during_prompt=False):
        self.unmount()
        nodes = self._nodes()
        if not nodes:
            raise RuntimeError("Selected vault has no disk to eject")
        props = _output("busctl", "--system", "get-property", "org.freedesktop.UDisks2",
                        "/org/freedesktop/UDisks2/block_devices/" + nodes[0].name,
                        "org.freedesktop.UDisks2.Block", "Drive")
        fields = shlex.split(props)
        if len(fields) != 2 or fields[0] != "o" or not fields[1].startswith("/org/freedesktop/UDisks2/drives/"):
            raise RuntimeError("Cannot identify the UDisks drive for vault eject")
        drive_serial = shlex.split(_output("busctl", "--system", "get-property",
                                          "org.freedesktop.UDisks2", fields[1],
                                          "org.freedesktop.UDisks2.Drive", "Serial"))
        if drive_serial != ["s", self.serial]:
            raise RuntimeError("UDisks drive serial does not match the selected vault")
        self.require_unmounted()
        result = 'acknowledged'
        try:
            _output("busctl", "--system", "--allow-interactive-authorization=no", "call",
                    "org.freedesktop.UDisks2", fields[1], "org.freedesktop.UDisks2.Drive",
                    "Eject", "a{sv}", "1", "auth.no_user_interaction", "b", "true")
        except CommandRejected as exc:
            # SCSI can report NOT READY while the FIDO worker owns the device,
            # even though this particular eject has scheduled a vault lock.
            if not during_prompt:
                raise
            result = str(exc)
        self.wait_no_media()
        return result

    @contextmanager
    def _directory(self, read_only=None):
        target, number = self._mounted(read_only)
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            # Pin the mount while copying. An unplug cannot redirect later writes
            # to the underlying host directory when the desktop removes a mount.
            if os.fstat(fd).st_dev != number:
                raise RuntimeError("Vault mount changed before opening it")
            yield fd
        finally:
            os.close(fd)

    def write_file(self, mib=4, on_progress=None, on_started=None, *, seed=None):
        if not isinstance(mib, int) or not 1 <= mib <= 4095:
            raise ValueError("Test file size must be between 1 and 4095 MiB")
        if seed is not None:
            _check_copy_seed(seed)
        name = "fvbench-" + uuid.uuid4().hex + ".bin"
        digest = hashlib.sha256()
        with self._directory(read_only=False) as directory:
            space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize < mib * MIB:
                raise OSError(errno.ENOSPC, f"Insufficient free space for the {mib} MiB test file")
            file_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              mode=0o600, dir_fd=directory)
            with os.fdopen(file_fd, "wb") as fh:
                if on_started:
                    on_started(name)
                for index in range(mib):
                    data = os.urandom(MIB) if seed is None else _copy_chunk(seed, index)
                    fh.write(data)
                    digest.update(data)
                    if on_progress:
                        fh.flush()
                        os.fsync(fh.fileno())
                        on_progress((index + 1) * MIB)
                fh.flush()
                os.fsync(fh.fileno())
            os.fsync(directory)
        return TestFile(name, mib * MIB, digest.hexdigest())

    @staticmethod
    def _inspect(directory, name, max_bytes=None):
        if not TEST_NAME.fullmatch(name):
            raise ValueError("Invalid bench filename")
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return {"name": name, "present": False}
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("Unexpected bench file type")
            if max_bytes is not None and info.st_size > max_bytes:
                raise RuntimeError(f"Unexpected size for {name}: {info.st_size} exceeds {max_bytes}")
            digest = hashlib.sha256()
            size = 0
            while chunk := fh.read(MIB):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise RuntimeError(f"Unexpected size for {name}: exceeds {max_bytes}")
                digest.update(chunk)
        return {"name": name, "present": True, "size": size, "sha256": digest.hexdigest()}

    def inspect_file(self, name, max_bytes=None):
        with self._directory() as directory:
            return self._inspect(directory, name, max_bytes)

    @staticmethod
    def _verify(actual, expected):
        if not actual["present"] or (actual["size"], actual["sha256"]) != (expected.size, expected.sha256):
            raise RuntimeError(f"Size or SHA-256 mismatch for {expected.name}: {actual}")

    def verify_file(self, expected):
        self._verify(self.inspect_file(expected.name, expected.size), expected)

    def remove_file(self, expected):
        with self._directory(read_only=False) as directory:
            self._verify(self._inspect(directory, expected.name, expected.size), expected)
            os.unlink(expected.name, dir_fd=directory)
            os.fsync(directory)

    def assert_write_protected(self):
        with self._directory(read_only=True) as directory:
            name = "fvbench-" + uuid.uuid4().hex + ".bin"
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             mode=0o600, dir_fd=directory)
            except OSError as error:
                if error.errno == errno.EROFS:
                    return
                raise
            os.close(fd)
            os.unlink(name, dir_fd=directory)
            raise RuntimeError("An exclusive file create succeeded in read-only files mode")
