import stat
import sys
from pathlib import Path

import pytest

from telegram_mcp.adapters import http_token
from telegram_mcp.adapters.http_token import load_token, rotate_token
from telegram_mcp.domain.models import ToolError
from tests.support.windows_acl import assert_windows_token_acl


def test_http_token_persists_and_has_private_permissions(tmp_path: Path) -> None:
    path = tmp_path / "private" / "token"
    first = load_token(path, create=True)
    assert len(first) == 43
    assert load_token(path, create=True) == load_token(path) == first
    if sys.platform == "win32":
        assert_windows_token_acl(path)
    else:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
        assert load_token(path, create=True) == first
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows security APIs")
def test_windows_acl_can_be_applied_before_writing_the_token(tmp_path: Path) -> None:
    path = tmp_path / "token"
    with path.open("w", encoding="ascii") as stream:
        # Exercise the raw API so a binding/API mismatch is visible in Windows CI.
        http_token._protect_windows_token(path)
        assert_windows_token_acl(path)
        stream.write("a" * 43)
    assert load_token(path) == "a" * 43


@pytest.mark.parametrize("contents", [None, "", "synthetic-secret", "a" * 1025, "non-ascii: é"])
def test_invalid_or_missing_token_is_redacted(tmp_path: Path, contents: str | None) -> None:
    path = tmp_path / "token"
    if contents is not None:
        path.write_text(contents)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR") as caught:
        load_token(path)
    assert contents is None or not contents or contents not in str(caught.value)
    assert "serve --transport http" in str(caught.value)


def test_token_permission_failure_removes_empty_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(_path: Path) -> None:
        raise PermissionError("synthetic-private-path")

    monkeypatch.setattr(http_token, "protect_token", denied)
    path = tmp_path / "token"
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR") as caught:
        load_token(path, create=True)
    assert not path.exists()
    assert "synthetic-private-path" not in str(caught.value)


@pytest.mark.parametrize("data", [b"unrelated", b"a" * 43 + b"\n" * 1024, b"\xff", b""])
def test_http_owner_and_rotation_preserve_non_token_files(tmp_path, data):
    path = tmp_path / "existing"
    path.write_bytes(data)
    original = path.stat()
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        load_token(path, create=True)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        rotate_token(path, 0)
    assert path.read_bytes() == data
    assert path.stat().st_mode == original.st_mode
    assert not list(tmp_path.glob(".mcp-token-*"))


def test_http_owner_rejects_a_hard_link_to_a_valid_token(tmp_path):
    path = tmp_path / "token"
    initial = load_token(path, create=True)
    alias = tmp_path / "alias"
    try:
        alias.hardlink_to(path)
    except OSError:
        pytest.skip("Hard links unavailable")
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        rotate_token(alias, 0)
    assert alias.samefile(path) and alias.read_text().strip() == initial


def test_rotate_token_does_not_replace_a_changed_target(tmp_path, monkeypatch):
    path = tmp_path / "token"
    rotate_token(path, 0)
    assert len(load_token(path)) == 43
    original = http_token.protect_token

    def replace_before_commit(temporary: Path) -> None:
        original(temporary)
        path.write_text("changed")

    monkeypatch.setattr(http_token, "protect_token", replace_before_commit)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        rotate_token(path, 0)
    assert path.read_text() == "changed"
    assert not list(tmp_path.glob(".mcp-token-*"))


def test_http_token_rejects_symlink_path(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX symlink test")
    real = tmp_path / "real.token"
    real.write_text("a" * 43 + "\n", encoding="ascii")
    link = tmp_path / "mcp.token"
    link.symlink_to(real)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        load_token(link, create=True)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        load_token(link)


def test_http_token_creates_private_parents_and_rejects_symlink_parent(tmp_path: Path) -> None:
    nested = tmp_path / "outer" / "inner" / "mcp.token"
    token = load_token(nested, create=True)
    assert len(token) == 43
    if sys.platform == "win32":
        assert_windows_token_acl(nested.parent, directory=True)
        assert_windows_token_acl(nested.parent.parent, directory=True)
    else:
        assert stat.S_IMODE(nested.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(nested.parent.parent.stat().st_mode) == 0o700
    if sys.platform == "win32":
        return
    target_dir = tmp_path / "real_dir"
    target_dir.mkdir()
    (target_dir / "mcp.token").write_text("a" * 43 + "\n", encoding="ascii")
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(target_dir, target_is_directory=True)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        load_token(link_dir / "mcp.token", create=True)
    with pytest.raises(ToolError, match="HTTP_TOKEN_ERROR"):
        load_token(link_dir / "mcp.token")
