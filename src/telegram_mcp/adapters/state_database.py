"""Open a private, non-redirected SQLite file owned by the session process."""

import os
import sqlite3
from pathlib import Path

from telegram_mcp.adapters.private_paths import (
    PRIVATE_OPEN_FLAGS,
    prepare_private_directory,
    protect_private_path,
    reject_redirected_database_files,
)


def open_private_database(path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    prepare_private_directory(path.parent)
    reject_redirected_database_files(path)
    # Windows text mode can remove a trailing CTRL+Z merely by opening the file.
    flags = os.O_CREAT | os.O_RDWR | PRIVATE_OPEN_FLAGS
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    protect_private_path(path)
    return sqlite3.connect(path, timeout=1, check_same_thread=check_same_thread)
