"""Operator tools use isolated local profiles and metadata-only output."""

import hashlib
import json
import os
import socket
import sqlite3
from argparse import Namespace
from contextlib import closing
from datetime import UTC, datetime

import pytest

from telegram_mcp.adapters.config import Settings, load_settings, save_settings
from telegram_mcp.adapters.configure import configure
from telegram_mcp.adapters.http_token import load_token, rotate_token
from telegram_mcp.adapters.observability import AuditLog
from telegram_mcp.adapters.operator_cli import doctor, run
from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.adapters.watches import WatchStore
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.watches import WatchState
from tests.support.fakes import FakeBackend
from tests.support.outbound import approve, outbound_fixture


async def test_configure_clear_and_confirm_preserves_toml(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text(
        "# private header\n"
        'api_hash = "secret-marker"\n'
        "allowed_folder_ids = [7] # jobs\n"
        'allowed_chat_ids = ["100"]\n[message_actions] # keep\nconfirmation = "always"\n'
    )
    backend = FakeBackend()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    for approve_change in ("n", "y"):
        answers = iter(["[]", "[]", "", "", "", "", approve_change])
        monkeypatch.setattr("builtins.input", lambda _, answers=answers: next(answers))
        await configure(load_settings(path), path, lambda _: backend)
        assert load_settings(path).allowed_folder_ids == ([7] if approve_change == "n" else [])
    text = path.read_text()
    assert "allowed_folder_ids = [] # jobs" in text
    assert "# private header" in text and "[message_actions] # keep" in text
    assert "secret-marker" not in capsys.readouterr().out


async def test_configure_offline_settings_and_stale_edit(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('timezone = "UTC" # operator\n')
    original = load_settings(path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    replies = iter(["Europe/Moscow", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    await configure(
        original, path, lambda _: pytest.fail("unexpected Telegram connection"), "storage"
    )
    assert 'timezone = "Europe/Moscow" # operator' in path.read_text()
    original.log_level = "INFO"
    with pytest.raises(ToolError, match="CONFIG_CHANGED"):
        save_settings(original, path)


def test_token_rotation_requires_stopped_owner_and_redacts_secrets(tmp_path, capsys):
    path = tmp_path / "test.token"
    settings = Settings(session_path=tmp_path / "a.session", http_token_path=path)
    assert doctor(settings, tmp_path / "profile.toml")["http_token"] == "missing"  # noqa: S105 - diagnostic label
    assert not list(tmp_path.iterdir())
    old = load_token(path, create=True)
    lease = SessionLease(path)
    lease.acquire()
    try:
        assert doctor(settings, tmp_path / "profile.toml")["http_lease"] == "held"
        with pytest.raises(ToolError, match="SESSION_IN_USE"):
            rotate_token(path, settings.http_port)
    finally:
        lease.close()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        settings.http_port = listener.getsockname()[1]
        with pytest.raises(ToolError, match="HTTP_IN_USE"):
            rotate_token(path, settings.http_port)
    args = Namespace(command="token", action="rotate", apply=False)
    run(settings, tmp_path / "profile.toml", args)
    assert old == load_token(path)
    args.apply = True
    run(settings, tmp_path / "profile.toml", args)
    new = load_token(path)
    assert old != new
    output = capsys.readouterr().out
    assert json.dumps(str(path)) in output
    assert old not in output and new not in output


def test_watch_maintenance_bound_to_local_session(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("telegram_mcp.adapters.watches.user_data_path", lambda _: tmp_path)
    settings = Settings(session_path=tmp_path / "a.session")
    key = os.urandom(32)
    with closing(sqlite3.connect(settings.session_path)) as db, db:
        db.execute("CREATE TABLE sessions (auth_key BLOB)")
        db.execute("INSERT INTO sessions VALUES (?)", (key,))
    state = WatchState(name="jobs", folder_ids=[7], started_at=datetime.now(UTC))
    with closing(WatchStore(settings.session_path)) as store:
        for binding in (hashlib.sha256(key).hexdigest(), "other"):
            store.save(state, binding)
    args = Namespace(command="watches", action="list", apply=False, name="jobs")
    run(settings, tmp_path, args)
    assert [x["name"] for x in json.loads(capsys.readouterr().out)["watches"]] == ["jobs"]
    for action, apply in (("inspect", False), ("delete", False), ("delete", True)):
        args.action, args.apply = action, apply
        run(settings, tmp_path, args)
        result = json.loads(capsys.readouterr().out)
        assert result["watch"]["name"] == "jobs" and result.get("deleted", False) is apply
    with closing(WatchStore(settings.session_path)) as store:
        assert store.get("jobs", "other") is not None
        assert store.get("jobs", hashlib.sha256(key).hexdigest()) is None
        store.save(state, hashlib.sha256(key).hexdigest())
    for apply in (False, True):
        args.action, args.apply = "prune-inactive", apply
        run(settings, tmp_path, args)
        result = json.loads(capsys.readouterr().out)
        assert result == {
            "bindings": 1,
            "watches": 1,
            "bytes": len(state.model_dump_json().encode()),
            "deleted": int(apply),
        }
        with closing(WatchStore(settings.session_path)) as store:
            assert store.get("jobs", hashlib.sha256(key).hexdigest()) == state
            assert (store.get("jobs", "other") is None) is apply


async def test_restore_respects_manual_edit_and_user_ownership(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        await env.telegram.save_draft("1", "original manual text")
        manual = await env.service.get_draft("1")
        changed = await env.service.update_draft(
            "1", "replacement", manual.revision, confirm=approve
        )
        preview = await env.service.restore_draft("1", None, apply=False)
        assert preview["previous"]["text"] == "original manual text"
        with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
            await env.service.restore_draft("1", "wrong", apply=True)
        restored = await env.service.restore_draft("1", changed.revision, apply=True)
        assert restored["restored"]["text"] == manual.text and not restored["restored"]["owned"]
        await env.telegram.save_draft("1", "user edited again")
        latest = await env.service.get_draft("1")
        with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
            await env.service.restore_draft("1", latest.revision, apply=True)
        assert (
            await env.service.get_draft("1")
        ).text == latest.text and not env.telegram.send_calls


async def test_audit_outcomes_replays_and_rotation(tmp_path, monkeypatch, caplog):
    settings = Settings(
        outbound_audit=True,
        allow_send_messages=True,
        allowed_chat_ids=["1"],
        allowed_write_chat_ids=["1"],
        require_send_message_confirmation=False,
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        for _ in range(2):
            receipt = await env.service.send_message("1", "private text", "private-key")
        with pytest.raises(ToolError):
            await env.service.send_message("2", "other private text", "other-private-key")
        data = settings.audit_path.read_text()
        events = [json.loads(line) for line in data.splitlines()]
        assert [e["stage"] for e in events] == ["sent", "replay", "failed"]
        assert (
            events[1]["operation_id"] == receipt.operation_id
            and events[-1]["code"] == "ACCESS_DENIED"
        )
        assert "private" not in data and len(env.telegram.send_calls) == 1
        assert set(AuditLog(settings.audit_path).paths()) <= set(settings.private_upload_paths())
        monkeypatch.setattr(AuditLog, "limit", 1)
        await env.service.send_message("1", "private text", "private-key")
        assert AuditLog(settings.audit_path).paths()[1].exists()

        def broken(*args):
            raise OSError("sensitive details")

        monkeypatch.setattr(AuditLog, "__call__", broken)
        assert (await env.service.send_message("1", "private text", "private-key")) == receipt
        assert "Could not write" in caplog.text and "sensitive details" not in caplog.text


async def test_access_log_keeps_only_the_route_method_and_status(caplog):
    from unittest.mock import AsyncMock

    from telegram_mcp.adapters.observability import AccessLog

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 401})
        await send({"type": "http.response.body", "body": b"secret-response"})

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/private-path",
        "query_string": b"q=private-query",
        "headers": [(b"authorization", b"Bearer credential")],
    }
    with caplog.at_level("INFO", logger="telegram_mcp.access"):
        await AccessLog(app)(scope, AsyncMock(), AsyncMock())
    assert caplog.messages == ["GET <other> 401"]


async def test_edit_one_action_setting_preserves_rule_and_comments(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    original = (
        '[message_actions] # policy\nconfirmation = "per_rule"\n'
        '[[message_actions.rules]] # existing grant\nchat_ids = ["1"]\n'
        'targets = ["own"]\nactions = ["edit"] # keep\n'
    )
    path.write_text(original)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    replies = iter(['{ confirmation = "always" }', "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    await configure(load_settings(path), path, lambda _: pytest.fail("network"), "message_actions")
    assert path.read_text() == original.replace('"per_rule"', '"always"')


async def test_legacy_draft_argument_is_hidden_but_still_rejected(tmp_path):
    from mcp.client import Client

    from telegram_mcp.adapters.mcp import create_server

    async with outbound_fixture(tmp_path) as env:
        async with Client(create_server(env.service, owns_service=False)) as client:
            for name in ("create_draft", "update_draft"):
                arguments = {"chat_ref": "1", "file_id": "old-client", "text": "draft"}
                if name == "update_draft":
                    arguments["expected_revision"] = "empty"
                result = await client.call_tool(name, arguments)
                assert result.is_error and result.content[0].type == "text"
                assert "DRAFT_ATTACHMENT_UNSUPPORTED" in result.content[0].text
        assert not env.telegram.drafts and not env.telegram.upload_calls


@pytest.mark.parametrize(
    "args, command",
    [
        (["--transport", "http", "serve"], "serve"),
        (["operations", "--chat-id=-123", "--limit", "4", "list"], "operations"),
        (["--qr", "login"], "login"),
    ],
)
def test_existing_cli_accepts_options_before_verbs(monkeypatch, args, command):
    from telegram_mcp.adapters.cli_arguments import parse_arguments

    monkeypatch.setattr("sys.argv", ["telegram-mcp", *args])
    assert parse_arguments().command == command
