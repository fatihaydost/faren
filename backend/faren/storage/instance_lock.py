"""Single-instance POSIX file lock for FarenAI's data directory (M2a m3, M2b m5)."""

from __future__ import annotations

import errno
import fcntl
import os
import stat
from pathlib import Path

INSTANCE_LOCK_FILENAME: str = ".faren.lock"


class InstanceLockError(RuntimeError):
    """Raised when the FarenAI data directory lock is held by another instance or unsafe."""


class DataDirInstanceLock:
    """Non-blocking exclusive ``flock`` guarding a FarenAI data directory from concurrent runs."""

    def __init__(self, lock_path: Path) -> None:
        if not isinstance(lock_path, Path):
            raise TypeError(f"lock_path must be a Path, got {type(lock_path).__name__}")
        self._lock_path = lock_path
        self._fd: int | None = None

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def acquired(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        """Acquire exclusive non-blocking ``flock`` on ``lock_path`` (fail-closed on symlinks)."""
        if self._fd is not None:
            return

        parent = self._lock_path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise InstanceLockError(
                f"Failed to prepare data directory {parent} for instance lock: {exc}"
            ) from exc

        flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        try:
            fd = os.open(self._lock_path, flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise InstanceLockError(
                    f"Refusing to use symlinked instance lock path: {self._lock_path}"
                ) from exc
            raise InstanceLockError(
                f"Failed to open instance lock file {self._lock_path}: {exc}"
            ) from exc

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise InstanceLockError(
                    f"Refusing to use non-regular instance lock file: {self._lock_path}"
                )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InstanceLockError(
                    f"Another FarenAI instance is already using data directory {parent} "
                    f"(lock held on {self._lock_path})"
                ) from exc
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise InstanceLockError(
                        f"Another FarenAI instance is already using data directory {parent} "
                        f"(lock held on {self._lock_path})"
                    ) from exc
                raise InstanceLockError(
                    f"Failed to acquire instance lock on {self._lock_path}: {exc}"
                ) from exc

            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            except OSError:
                pass
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

        self._fd = fd

    def release(self) -> None:
        """Release the ``flock`` and close its descriptor without unlinking the lock inode."""
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass


__all__ = [
    "INSTANCE_LOCK_FILENAME",
    "DataDirInstanceLock",
    "InstanceLockError",
]
