"""A persistent secret for the loopback server, never a Telegram credential."""

import os
import re
import secrets
import sys
from pathlib import Path

from telegram_mcp.adapters.private_paths import (
    PRIVATE_OPEN_FLAGS,
    create_private_parents,
    protect_windows_path,
)
from telegram_mcp.domain.models import ToolError


def protect_token(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise OSError("HTTP token path cannot be a symbolic link or junction")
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
        if (
            path.is_symlink()
            or path.is_junction()
            or path.parent.is_symlink()
            or path.parent.is_junction()
        ):
            raise OSError("HTTP token path cannot be a symbolic link or junction")
        if create:
            create_private_parents(path.parent)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | PRIVATE_OPEN_FLAGS, 0o600)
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
        fd = os.open(path, os.O_RDONLY | PRIVATE_OPEN_FLAGS)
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


def rotate_token(path: Path, port: int) -> None:
    """Exclude concurrent startup and protect the replacement before making it visible."""
    import socket
    import tempfile

    from telegram_mcp.adapters.session import SessionLease

    create_private_parents(path.parent)
    lease = SessionLease(path)
    lease.acquire(conflict_message="Stop the shared HTTP server before rotating its bearer token.")
    try:
        # Also detect a server started by a version that predates the token lease.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                raise ToolError(
                    "HTTP_IN_USE", "Stop the HTTP listener before token rotation."
                ) from None
            if path.is_symlink() or path.is_junction():
                raise ToolError("HTTP_TOKEN_ERROR", "Refusing to replace a redirected token path.")
            fd, name = tempfile.mkstemp(dir=path.parent, prefix=".mcp-token-")
            temporary = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="ascii") as stream:
                    protect_token(temporary)
                    stream.write(secrets.token_urlsafe(32) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    finally:
        lease.close()
