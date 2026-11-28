"""Maintenance is local, explicit, and excluded while the account server runs."""

import asyncio
import json
from unittest.mock import Mock

import pytest

from telegram_mcp.adapters.cli import CliDependencies, main
from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.outbound_store import OutboundStore
from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.domain.outbound import Draft, OutboundOperation, SendReceipt
from tests.support.fakes import BASE


def invoke(monkeypatch, path, args):
    settings = Settings(session_path=path / "account.session")
    monkeypatch.setattr("telegram_mcp.adapters.cli.load_settings", lambda _: settings)
    monkeypatch.setattr("sys.argv", ["telegram-mcp", *args])
    unused = Mock(side_effect=AssertionError("Maintenance must not contact Telegram"))
    main(CliDependencies(unused, unused, unused, unused, unused))


@pytest.mark.parametrize("file_id", ["a" * 43, "-" + "a" * 42])
def test_files_cleanup_previews_then_removes_without_a_telegram_account(
    tmp_path, monkeypatch, capsys, file_id
):
    monkeypatch.setattr(
        "telegram_mcp.adapters.outbound_store.secrets.token_urlsafe", lambda _: file_id
    )
    store = OutboundStore(tmp_path / "account.session")
    file = asyncio.run(store.register("101", "cv.pdf", "application/pdf", b"CV", BASE))
    assert file.file_id == file_id
    invoke(monkeypatch, tmp_path, ["files", "remove", f"--file-id={file.file_id}"])
    preview = json.loads(capsys.readouterr().out)
    assert preview["applied"] is False and preview["found"] is True
    assert preview["file"]["name"] == "cv.pdf"
    invoke(monkeypatch, tmp_path, ["files", "list"])
    assert json.loads(capsys.readouterr().out)["files"][0]["file_id"] == file.file_id
    invoke(monkeypatch, tmp_path, ["files", "remove", f"--file-id={file.file_id}", "--apply"])
    applied = json.loads(capsys.readouterr().out)
    assert applied["applied"] is True and applied["found"] is True
    invoke(monkeypatch, tmp_path, ["files", "list"])
    assert json.loads(capsys.readouterr().out)["files"] == []


@pytest.mark.parametrize("extra", [[], ["--apply"]])
def test_files_remove_rejects_unknown_file_id(tmp_path, monkeypatch, capsys, extra):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, tmp_path, ["files", "remove", "--file-id=missing", *extra])
    assert error.value.code == 1
    assert "FILE_UNAVAILABLE" in capsys.readouterr().err


def test_operations_preview_filters_and_drafts_list_run_offline(tmp_path, monkeypatch, capsys):
    store = OutboundStore(tmp_path / "account.session")

    async def seed() -> None:
        try:
            for op_id, chat_id, kind, status, dispatched, payload in (
                ("op-1", "1", "message", "sent", True, {"text": "sent body"}),
                ("op-2", "1", "file", "pending", True, {"text": "interrupted"}),
                ("op-3", "2", "message", "pending", False, {"text": "queued"}),
            ):
                await store.create_operation(
                    OutboundOperation(
                        operation_id=op_id,
                        account_id="101",
                        idempotency_key=op_id,
                        kind=kind,
                        request_hash=f"hash-{op_id}",
                        payload=payload,
                        chat_id=chat_id,
                        random_id=1,
                        dispatched=dispatched,
                        receipt=SendReceipt(operation_id=op_id, status=status, chat_id=chat_id),
                    )
                )
            await store.save_draft(
                "101",
                Draft(chat_id="1", text="Agent draft", revision="a1", exists=True, owned=True),
                Draft(chat_id="1", text="User original", revision="u1", exists=True, owned=False),
            )
            await store.save_draft(
                "101",
                Draft(chat_id="2", text="Other", revision="a2", exists=True, owned=True),
                Draft(chat_id="2", text="Other user", revision="u2", exists=True, owned=False),
            )
        finally:
            await store.close()

    asyncio.run(seed())

    invoke(monkeypatch, tmp_path, ["operations", "prune-payloads"])
    preview = json.loads(capsys.readouterr().out)
    assert preview == {
        "applied": False,
        "selected_count": 1,
        "pruned": 0,
        "deduplication_records_preserved": True,
    }
    invoke(monkeypatch, tmp_path, ["operations", "prune-payloads", "--apply"])
    pruned = json.loads(capsys.readouterr().out)
    assert pruned == {
        "applied": True,
        "selected_count": 1,
        "pruned": 1,
        "deduplication_records_preserved": True,
    }

    invoke(monkeypatch, tmp_path, ["operations", "list", "--status", "unknown"])
    unknowns = json.loads(capsys.readouterr().out)["operations"]
    assert unknowns == [
        {"operation_id": "op-2", "kind": "file", "status": "unknown", "chat_id": "1"}
    ]

    invoke(
        monkeypatch,
        tmp_path,
        ["operations", "list", "--chat-id=1", "--kind", "message", "--limit", "1"],
    )
    filtered = json.loads(capsys.readouterr().out)["operations"]
    assert filtered == [
        {"operation_id": "op-1", "kind": "message", "status": "sent", "chat_id": "1"}
    ]

    invoke(monkeypatch, tmp_path, ["drafts", "list"])
    all_drafts = json.loads(capsys.readouterr().out)["drafts"]
    assert [entry["chat_id"] for entry in all_drafts] == ["1", "2"]
    assert all_drafts[0]["previous"]["text"] == "User original"

    invoke(monkeypatch, tmp_path, ["drafts", "list", "--chat-id=1"])
    one_draft = json.loads(capsys.readouterr().out)["drafts"]
    assert len(one_draft) == 1 and one_draft[0]["previous"]["text"] == "User original"

    with pytest.raises(SystemExit) as invalid_chat:
        invoke(monkeypatch, tmp_path, ["operations", "list", "--chat-id=١٢٣"])
    assert invalid_chat.value.code == 1
    assert "INVALID_ARGUMENT" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["files", "remove"],
        ["files", "list", "--apply"],
        ["files", "list", "--chat-id=1"],
        ["operations", "remove"],
        ["operations", "list", "--file-id", "file"],
        ["operations", "list", "--limit", "0"],
        ["operations", "prune-payloads", "--chat-id=1"],
        ["files", "list", "--all"],
        ["drafts", "remove"],
        ["drafts", "list", "--apply"],
        ["drafts", "list", "--kind", "message"],
        ["status", "--kind", "message"],
    ],
)
def test_invalid_maintenance_selectors_are_rejected(tmp_path, monkeypatch, args):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, tmp_path, args)
    assert error.value.code == 2


def test_maintenance_refuses_an_active_server(tmp_path, monkeypatch, capsys):
    lease = SessionLease(tmp_path / "account.session")
    lease.acquire()
    try:
        with pytest.raises(SystemExit) as error:
            invoke(monkeypatch, tmp_path, ["operations", "prune-payloads", "--apply"])
        assert error.value.code == 1 and "SESSION_IN_USE" in capsys.readouterr().err
    finally:
        lease.close()
