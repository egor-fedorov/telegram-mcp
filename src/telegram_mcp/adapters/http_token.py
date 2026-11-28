"""A persistent secret for the loopback server, never a Telegram credential."""

import os
import re
import secrets
import sys
from pathlib import Path

from telegram_mcp.adapters.private_paths import protect_windows_path
from telegram_mcp.domain.models import ToolError


def protect_token(path: Path) -> None:
    if sys.platform == "win32":
        try:
            _protect_windows_token(path)
        except Exception:
            raise OSError("Cannot restrict the token file to the current user") from None
    else:
        path.chmod(0o600)


def _protect_windows_token(path: Path) -> None:
    protect_windows_path(path)


def load_token(path: Path, *, create: bool = False) -> str:
    try:
        if path.is_symlink() or path.is_junction():
            raise OSError("HTTP token path cannot be a symbolic link or junction")
        if create:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                fd = os.open(
                    path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600
                )
            except FileExistsError:
                protect_token(path)
            else:
                try:
                    with os.fdopen(fd, "w", encoding="ascii") as stream:
                        protect_token(path)
                        stream.write(secrets.token_urlsafe(32) + "\n")
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            value = stream.read(1024).strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is None:
            raise ValueError("Invalid token format")
        return value
    except (OSError, ValueError, UnicodeError):
        raise ToolError(
            "HTTP_TOKEN_ERROR",
            "Cannot read or create the local HTTP token. Start 'serve --transport http' "
            "with the same configuration and check its token-file permissions.",
        ) from None
