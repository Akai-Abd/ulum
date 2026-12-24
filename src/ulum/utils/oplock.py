"""Cross-process advisory operation lock using fcntl.flock."""
from __future__ import annotations

import errno
import fcntl
import os
import stat
import time
from pathlib import Path

from ulum.db.database import get_data_dir


class OperationLockError(RuntimeError):
    """Raised when the cross-process operation lock cannot be acquired."""


def get_default_lock_path() -> Path:
    return get_data_dir() / "ulum.lock"


class OperationLock:
    """Exclusive cross-process advisory lock backed by fcntl.flock."""

    def __init__(
        self,
        lock_path: Path | str | None = None,
        timeout: float = 0.0,
        poll_interval: float = 0.05,
    ) -> None:
        self.lock_path = Path(lock_path) if lock_path is not None else get_default_lock_path()
        self.timeout = max(0.0, float(timeout))
        self.poll_interval = max(0.01, float(poll_interval))
        self._fd: int | None = None

    def acquire(self) -> "OperationLock":
        if self._fd is not None:
            raise OperationLockError(f"Operation lock already held: {self.lock_path}")

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC

        try:
            fd = os.open(str(self.lock_path), flags, 0o600)
        except OSError as exc:
            raise OperationLockError(
                f"Failed to open operation lock file '{self.lock_path}': {exc}"
            ) from exc

        deadline = time.monotonic() + self.timeout
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OperationLockError(
                    f"Operation lock path is not a regular file: {self.lock_path}"
                )
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._fd = fd
                    return self
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise OperationLockError(
                            f"Another ULUM operation is currently running (lock busy: {self.lock_path})."
                        ) from exc
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN):
                        if time.monotonic() >= deadline:
                            raise OperationLockError(
                                f"Another ULUM operation is currently running (lock busy: {self.lock_path})."
                            ) from exc
                    else:
                        raise OperationLockError(
                            f"Failed to acquire operation lock '{self.lock_path}': {exc}"
                        ) from exc
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(self.poll_interval, remaining))
        except BaseException:
            os.close(fd)
            raise

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> "OperationLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
