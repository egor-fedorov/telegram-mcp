"""Cross-process locks are the same on Windows, Linux, and macOS."""

import stat
import subprocess
import sys
from pathlib import Path

import portalocker
import pytest

from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.domain.models import ToolError
from tests.support.windows_acl import assert_windows_token_acl

WORKER = """
import os, sys
from pathlib import Path
from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.domain.models import ToolError
lease = SessionLease(Path(sys.argv[1]))
try:
    lease.acquire()
except ToolError as exc:
    assert exc.code == 'SESSION_IN_USE'
    sys.exit(7)
if sys.argv[2] == 'crash':
    os._exit(0)
lease.close()
"""


def test_lease_is_exclusive_across_processes_and_reusable_after_close(tmp_path: Path) -> None:
    path = tmp_path / "account.session"
    lease = SessionLease(path)
    lease.acquire()
    lease.acquire()
    try:
        result = subprocess.run(
            [sys.executable, "-c", WORKER, str(path), "close"], capture_output=True, timeout=10
        )
        assert result.returncode == 7, result.stderr.decode()
        with pytest.raises(ToolError, match="SESSION_IN_USE"):
            SessionLease(path).acquire()
    finally:
        lease.close()
        lease.close()
    result = subprocess.run(
        [sys.executable, "-c", WORKER, str(path), "close"], capture_output=True, timeout=10
    )
    assert result.returncode == 0, result.stderr.decode()
    assert Path(str(path) + ".lock").exists()


def test_process_exit_releases_lease_without_removing_lock_file(tmp_path: Path) -> None:
    path = tmp_path / "account.session"
    result = subprocess.run(
        [sys.executable, "-c", WORKER, str(path), "crash"], capture_output=True, timeout=10
    )
    assert result.returncode == 0, result.stderr.decode()
    lease = SessionLease(path)
    lease.acquire()
    lease.close()
    assert Path(str(path) + ".lock").exists()


def test_unavailable_file_lock_is_not_reported_as_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handles = []

    def fail_lock(stream, _flags):
        handles.append(stream)
        raise portalocker.exceptions.LockException("synthetic-private-path")

    monkeypatch.setattr(portalocker, "lock", fail_lock)
    lease = SessionLease(tmp_path / "account.session")
    with pytest.raises(ToolError, match="SESSION_LOCK_ERROR") as caught:
        lease.acquire()
    assert "synthetic-private-path" not in str(caught.value)
    assert not lease.held and handles[0].closed


def test_lease_protects_lock_file_and_rejects_symlinks(tmp_path: Path) -> None:
    session = tmp_path / "account.session"
    lease = SessionLease(session)
    lease.acquire()
    lock_file = Path(str(session) + ".lock")
    try:
        if sys.platform == "win32":
            assert_windows_token_acl(lock_file)
        else:
            assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600
    finally:
        lease.close()
    if sys.platform == "win32":
        return
    target = tmp_path / "outside.txt"
    target.write_text("keep", encoding="utf-8")
    lock_file.unlink()
    lock_file.symlink_to(target)
    with pytest.raises(ToolError, match="SESSION_LOCK_ERROR"):
        SessionLease(session).acquire()
    link_session = tmp_path / "link.session"
    link_session.symlink_to(target)
    with pytest.raises(ToolError, match="SESSION_LOCK_ERROR"):
        SessionLease(link_session).acquire()


def test_lease_never_restricts_an_unrelated_lock_file(tmp_path, monkeypatch):
    lock = tmp_path / "existing.token.lock"
    lock.write_bytes(b"belongs to another program")
    monkeypatch.setattr(
        "telegram_mcp.adapters.session.protect_private_path",
        lambda _: pytest.fail("unexpected permission change"),
    )
    with pytest.raises(ToolError, match="SESSION_LOCK_ERROR"):
        SessionLease(tmp_path / "existing.token").acquire()
    assert lock.read_bytes() == b"belongs to another program"
