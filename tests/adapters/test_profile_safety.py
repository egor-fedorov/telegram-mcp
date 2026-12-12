"""Local profile selection, non-destructive previews and storage boundaries."""

import json
import stat
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from telegram_mcp.adapters.cli import CliDependencies, main
from telegram_mcp.adapters.cli_arguments import parse_arguments
from telegram_mcp.adapters.config import load_settings
from telegram_mcp.adapters.private_paths import prepare_private_directory
from telegram_mcp.domain.models import ToolError

if sys.platform == "win32":
    import ntsecuritycon
    import win32security


@pytest.fixture(autouse=True)
def isolate_profiles(monkeypatch, tmp_path):
    for key in (
        "TELEGRAM_MCP_CONFIG",
        "TELEGRAM_SESSION_PATH",
        "TELEGRAM_API_ID",
        "TELEGRAM_API_HASH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("telegram_mcp.adapters.config.user_config_path", lambda _: tmp_path)
    monkeypatch.setattr("telegram_mcp.adapters.config.user_data_path", lambda _: tmp_path / "state")


@pytest.mark.parametrize("selection", ["option", "environment"])
@pytest.mark.parametrize(
    "command",
    [
        "connect",
        "serve",
        "doctor",
        "config check",
        "status",
        "token rotate --apply",
        "watches list",
    ],
)
def test_missing_explicit_profile_never_uses_defaults(
    tmp_path, monkeypatch, capsys, selection, command
):
    missing = tmp_path / "missing.toml"
    (tmp_path / "config.toml").write_text("http_port = 8877\n")
    args = ["telegram-mcp", *command.split()]
    if selection == "option":
        args.extend(["--config", str(missing)])
    else:
        monkeypatch.setenv("TELEGRAM_MCP_CONFIG", str(missing))
    monkeypatch.setattr(sys, "argv", args)
    backend, connect = Mock(), AsyncMock()
    with pytest.raises(SystemExit) as exc:
        main(CliDependencies(backend, Mock(), AsyncMock(), Mock(), connect))
    assert exc.value.code == 1
    result = capsys.readouterr()
    assert result.out == "" and "INVALID_CONFIGURATION" in result.err and str(missing) in result.err
    backend.assert_not_called()
    connect.assert_not_called()
    assert not missing.exists() and not (tmp_path / "state").exists()


@pytest.mark.parametrize("before", [True, False])
def test_cli_selection_overrides_environment_before_or_after_command(tmp_path, monkeypatch, before):
    path = tmp_path / "selected.toml"
    path.write_text("http_port = 8878\n")
    monkeypatch.setenv("TELEGRAM_MCP_CONFIG", str(tmp_path / "missing.toml"))
    args = ["--config", str(path)]
    args.insert(len(args) if before else 0, "connect")
    monkeypatch.setattr(sys, "argv", ["telegram-mcp", *args])
    connect = AsyncMock()
    main(CliDependencies(Mock(), Mock(), AsyncMock(), Mock(), connect))
    assert connect.await_args is not None
    assert connect.await_args.args[0].http_port == 8878


def test_implicit_missing_profile_keeps_defaults(tmp_path):
    settings = load_settings()
    assert settings.source_path == tmp_path / "config.toml"
    assert not settings.source_path.exists() and not settings.allow_all_chats


def test_valid_profile_overrides_blank_secondary_selector_in_upload_policy(tmp_path, monkeypatch):
    profile = tmp_path / "selected.toml"
    profile.touch()
    monkeypatch.setenv("TELEGRAM_MCP_CONFIG", " ")
    assert profile in load_settings(profile).private_upload_paths()


@pytest.mark.parametrize("variable", ["TELEGRAM_MCP_CONFIG", "TELEGRAM_SESSION_PATH"])
def test_blank_environment_path_is_rejected(monkeypatch, variable):
    monkeypatch.setenv(variable, " ")
    with pytest.raises(ToolError, match=variable):
        load_settings()


@pytest.mark.parametrize(
    "args",
    [
        ["--conf", "profile.toml", "connect"],
        ["connect", "--config="],
        ["--config=a.toml", "connect", "--config", "b.toml"],
        ["checkpoints", "prune", "--include-prot", "--all"],
        ["--ap", "operations", "prune-payloads"],
    ],
)
def test_cli_rejects_ambiguous_arguments(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["telegram-mcp", *args])
    with pytest.raises(SystemExit) as exc:
        parse_arguments()
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "command",
    [
        "token rotate",
        "watches delete jobs",
        "checkpoints prune --chat-id=1",
        "files remove --file-id=id",
        "operations prune-payloads",
        "drafts restore --chat-id=1 --expected-revision=revision",
    ],
)
def test_apply_requires_the_full_option(monkeypatch, command):
    args = ["telegram-mcp", *command.split()]
    for short in ("--a", "--ap", "--app", "--appl"):
        monkeypatch.setattr(sys, "argv", [*args, short])
        with pytest.raises(SystemExit) as exc:
            parse_arguments()
        assert exc.value.code == 2
    monkeypatch.setattr(sys, "argv", [*args, "--apply"])
    assert parse_arguments().apply


@pytest.mark.parametrize(
    "key", ["archive_directory", "http_token_path", "session_path", "allowed_upload_directories"]
)
@pytest.mark.parametrize("value", ["", "  "])
def test_blank_path_is_rejected_before_path_conversion(tmp_path, key, value):
    config = tmp_path / "profile.toml"
    raw = [value] if key == "allowed_upload_directories" else value
    config.write_text(f"{key} = {json.dumps(raw)}\n")
    with pytest.raises(ToolError, match=key):
        load_settings(config)


def test_unexpandable_upload_path_has_indexed_error(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('allowed_upload_directories = ["files", "~missing-user/files"]')
    original = Path.expanduser

    def expand(directory):
        if directory.parts[0] == "~missing-user":
            raise RuntimeError("sensitive path")
        return original(directory)

    monkeypatch.setattr(Path, "expanduser", expand)
    with pytest.raises(ToolError, match=r"allowed_upload_directories\.1") as exc:
        load_settings(path)
    assert "sensitive path" not in str(exc.value)


@pytest.mark.parametrize(
    "target",
    [
        "profile.toml",
        "profile.toml.lock",
        "account.session",
        "account.session.lock",
        "account.session-journal",
        "account.outbound.sqlite3",
        "account.outbound.sqlite3-wal",
        "account.outbound-audit.jsonl",
        "account.outbound-audit.jsonl.2",
        "state/watches/other/watches.sqlite3",
        "state/checkpoints/other/checkpoints.sqlite3",
    ],
)
def test_profile_rejects_conflicting_token_before_writing(tmp_path, target):
    path = tmp_path / "profile.toml"
    token = tmp_path / "subdir" / ".." / target
    text = (
        f"session_path = {json.dumps(str(tmp_path / 'account'))}\n"
        f"http_token_path = {json.dumps(str(token))}\n"
    )
    path.write_text(text)
    with pytest.raises(ToolError, match="http_token_path"):
        load_settings(path)
    assert path.read_text() == text and list(tmp_path.iterdir()) == [path]


def test_token_lock_cannot_alias_profile(tmp_path):
    path = tmp_path / "profile.lock"
    path.write_text(f"http_token_path = {json.dumps(str(tmp_path / 'profile'))}\n")
    with pytest.raises(ToolError, match="http_token_path"):
        load_settings(path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_existing_directory_keeps_its_mode_and_shared_writes_fail(tmp_path):
    directory = tmp_path / "existing"
    directory.mkdir()
    directory.chmod(0o750)
    prepare_private_directory(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o750
    directory.chmod(0o770)
    with pytest.raises(PermissionError):
        prepare_private_directory(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o770


@pytest.mark.skipif(sys.platform != "win32", reason="Native ACL check")
def test_windows_owner_rights_require_a_trusted_owner(tmp_path, monkeypatch):
    path = tmp_path / "python-private"
    path.mkdir(mode=0o700)
    prepare_private_directory(path)

    # Simulate the same directory under a different owner without taking ownership.
    flags = win32security.DACL_SECURITY_INFORMATION | win32security.OWNER_SECURITY_INFORMATION
    descriptor = win32security.GetFileSecurity(str(path), flags)
    other_owner = win32security.ConvertStringSidToSid("S-1-5-21-1-2-3-1001")
    descriptor.SetSecurityDescriptorOwner(other_owner, 0)
    monkeypatch.setattr(win32security, "GetFileSecurity", Mock(return_value=descriptor))
    with pytest.raises(OSError):
        prepare_private_directory(path)


@pytest.mark.skipif(sys.platform != "win32", reason="Native ACL check")
def test_existing_windows_directory_keeps_its_acl(tmp_path):
    path = tmp_path / "private"
    prepare_private_directory(path)
    flag = win32security.DACL_SECURITY_INFORMATION
    descriptor = win32security.GetFileSecurity(str(path), flag)
    acl = descriptor.GetSecurityDescriptorDacl()
    everyone = win32security.ConvertStringSidToSid("S-1-1-0")
    for permission in (ntsecuritycon.FILE_GENERIC_READ, ntsecuritycon.FILE_WRITE_DATA):
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, permission, everyone)
        descriptor.SetSecurityDescriptorDacl(1, acl, 0)
        win32security.SetFileSecurity(str(path), flag, descriptor)
        if permission == ntsecuritycon.FILE_GENERIC_READ:
            prepare_private_directory(path)
        else:
            with pytest.raises(OSError):
                prepare_private_directory(path)
        actual = win32security.GetFileSecurity(str(path), flag).GetSecurityDescriptorDacl()
        assert actual.GetAceCount() == acl.GetAceCount()
