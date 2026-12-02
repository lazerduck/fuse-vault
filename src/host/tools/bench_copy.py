"""Run a vault file write alongside another bench operation."""
from multiprocessing import get_context
import os
import time

from bench_storage import MIB, VaultStorage


class CopyError(RuntimeError):
    def __init__(self, message, errno=None):
        super().__init__(message)
        self.errno = errno


def _write_copy(sender, serial, mount, mib, seed):
    with sender:
        try:
            storage = VaultStorage(serial, expected_mount=mount)
            # Leave room in the pipe for completion even when the parent spends
            # the whole transfer in a passkey request or a power cycle.
            interval = max(1, (mib + 63) // 64)

            def progress(count):
                chunks = count // MIB
                if chunks == 1 or chunks == mib or chunks % interval == 0:
                    sender.send(("synced", count))

            result = storage.write_file(mib, on_progress=progress, seed=seed,
                                        on_started=lambda name: sender.send(("opened", name)))
            sender.send(("done", result))
        except Exception as exc:
            sender.send(("error", (str(exc)[:512], getattr(exc, "errno", None))))


class CopyWorker:
    """One writer with its own mount identity checks and no inherited device handles."""

    def __init__(self, serial, mount, mib, *, seed=None):
        if mount is None:
            raise ValueError("The copy needs an explicit mounted vault")
        self.args = (serial, mount, mib, seed)
        self.name = None
        self.bytes_synced = 0
        self.result = None
        self.error = None
        self.process = None

    def __enter__(self):
        if os.geteuid() == 0:
            raise RuntimeError("Run file-transfer tests as the desktop user")
        if self.process is not None:
            raise RuntimeError("Create a new CopyWorker for each file")
        ctx = get_context("spawn")
        self.receiver, sender = ctx.Pipe(duplex=False)
        self.process = ctx.Process(target=_write_copy, args=(sender, *self.args),
                                   name="vault-test-copy", daemon=True)
        try:
            self.process.start()
        except BaseException:
            self.receiver.close()
            raise
        finally:
            sender.close()
        return self

    def _receive(self):
        try:
            kind, value = self.receiver.recv()
        except EOFError:
            self.error = CopyError("File writer exited without a result")
            return
        if kind == "opened":
            self.name = value
        elif kind == "synced":
            self.bytes_synced = value
        elif kind == "done":
            self.result = value
        elif kind == "error":
            self.error = CopyError(*value)
        else:
            self.error = CopyError(f"Unknown file-writer event: {kind}")

    def running(self):
        while self.error is None and self.result is None and self.receiver.poll():
            self._receive()
        return self.error is None and self.result is None

    def _wait(self, field, timeout):
        deadline = time.monotonic() + timeout
        while not getattr(self, field):
            if self.error:
                raise self.error
            if self.result:
                raise CopyError(f"File writer finished without reporting {field}")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.receiver.poll(remaining):
                raise TimeoutError(f"Timed out waiting for file writer to report {field}")
            self._receive()
        return getattr(self, field)

    def wait_started(self, timeout=30):
        return self._wait("name", timeout)

    def wait_progress(self, timeout=60):
        return self._wait("bytes_synced", timeout)

    def finish(self, timeout=120):
        return self._wait("result", timeout)

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.process.join(timeout=0.2)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=2)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(timeout=2)
            if self.process.is_alive():
                raise RuntimeError("Vault writer is still blocked in the OS; inspect the test mount")
            self.process.close()
        finally:
            self.receiver.close()
