"""Portable exclusive ownership of a Telegram session shared by login and reads."""

import os
import stat
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

import portalocker

from telegram_mcp.adapters.private_paths import PRIVATE_OPEN_FLAGS, protect_private_path
from telegram_mcp.domain.models import ToolError


def _lock_error() -> ToolError:
    return ToolError(
        "SESSION_LOCK_ERROR",
        "Cannot lock the Telegram session. Check the session directory permissions "
        "and use a local filesystem that supports file locking.",
    )


class SessionLease:
    def __init__(self, path: Path):
        self.path = path
        self._file: BinaryIO | None = None

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(
        self,
        *,
        conflict_message: str = (
            "Another process owns this session. Use 'connect' for a running shared server, "
            "or stop that process before running a direct command."
        ),
    ) -> None:
        if self.held:
            return
        if self.path.is_symlink() or self.path.is_junction():
            raise _lock_error()
        lock_file = Path(str(self.path.parent.resolve() / self.path.name) + ".lock")
        if lock_file.is_symlink() or lock_file.is_junction():
            raise _lock_error()
        try:
            fd = os.open(lock_file, os.O_CREAT | os.O_RDWR | PRIVATE_OPEN_FLAGS, 0o600)
        except OSError:
            raise _lock_error() from None
        stream = os.fdopen(fd, "r+b")
        locked = False
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size:
                raise OSError("Expected a dedicated empty lock file")
            portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
            locked = True
            protect_private_path(lock_file)
        except portalocker.exceptions.AlreadyLocked:
            stream.close()
            raise ToolError("SESSION_IN_USE", conflict_message) from None
        except (portalocker.exceptions.LockException, OSError):
            if locked:
                with suppress(portalocker.exceptions.LockException):
                    portalocker.unlock(stream)
            stream.close()
            raise _lock_error() from None
        except BaseException:
            if locked:
                with suppress(portalocker.exceptions.LockException):
                    portalocker.unlock(stream)
            stream.close()
            raise
        self._file = stream

    def close(self) -> None:
        stream, self._file = self._file, None
        if stream is not None:
            try:
                portalocker.unlock(stream)
            finally:
                stream.close()


def lease_state(path: Path) -> str:
    """Probe an existing ownership lock without creating a file or modifying its ACL."""
    lock = Path(str(path) + ".lock")
    try:
        if lock.is_symlink() or lock.is_junction():
            return "unavailable"
        fd = os.open(lock, os.O_RDWR | PRIVATE_OPEN_FLAGS)
        with os.fdopen(fd, "r+b") as stream:
            portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
            portalocker.unlock(stream)
    except FileNotFoundError:
        return "free"
    except portalocker.exceptions.AlreadyLocked:
        return "held"
    except (OSError, portalocker.exceptions.LockException):
        return "unavailable"
    return "free"
