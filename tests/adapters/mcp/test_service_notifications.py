"""Exercise access checks through MCP and the real Telegram reference/message adapters."""

import json
from unittest.mock import AsyncMock

import pytest
from mcp.client import Client
from telethon import types

from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.mcp import create_server
from telegram_mcp.adapters.telegram import TelegramBackend, TelegramRuntime
from telegram_mcp.bootstrap import build_service
from telegram_mcp.domain.models import Chat
from tests.support.fakes import BASE


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_mixed_message_batch_isolates_invalid_and_forbidden_items(tmp_path, mode) -> None:
    settings = Settings(session_path=tmp_path / "account.session", allow_all_chats=True)
    telegram = AsyncMock()
    telegram.is_connected = lambda: True
    telegram.get_messages.return_value = [
        types.Message(id=mid, peer_id=types.PeerUser(1), date=BASE, message=f"post {mid}")
        for mid in (3, 1)
    ]
    backend = TelegramBackend(
        settings,
        runtime=TelegramRuntime(settings, client=telegram),
        chat_cache={"1": Chat(id="1", title="Friend", type="private")},
    )
    refs = [
        "1:1",
        "https://[",
        {"chat_id": "1", "message_id": 3},
        {"chat_id": "1", "message_id": True},
        "777000:1",
        {"chat_id": "1", "message_id": 2**31},
        "1:" + "9" * 5000,
        "1:1",
    ]
    async with Client(create_server(build_service(backend, settings)), mode=mode) as client:
        result = await client.call_tool("get_messages", {"refs": refs})
        assert not result.is_error and result.structured_content is not None
        data = result.structured_content
        assert [m["message_ref"] for m in data["messages"]] == ["1:1", "1:3", "1:1"]
        assert [(i["input_index"], i["code"]) for i in data["issues"]] == [
            (1, "INVALID_REFERENCE"),
            (3, "INVALID_REFERENCE"),
            (4, "ACCESS_DENIED"),
            (5, "INVALID_REFERENCE"),
            (6, "INVALID_REFERENCE"),
        ]
        assert data["issues"][2]["message_ref"] == "777000:1"
        telegram.get_entity.assert_not_awaited()
        telegram.get_messages.assert_awaited_once_with(1, ids=[1, 3])


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("tool", ["get_messages", "get_context"])
@pytest.mark.parametrize(
    "reference",
    [
        "77700\u0660:1",
        {"chat_id": "77700\u0660", "message_id": 1},
        "77700\uff10:1",
        {"chat_id": "77700\uff10", "message_id": 1},
    ],
    ids=["arabic-string", "arabic-object", "fullwidth-string", "fullwidth-object"],
)
async def test_unicode_chat_id_cannot_bypass_service_notification_policy(
    tmp_path, mode, tool, reference
) -> None:
    settings = Settings(session_path=tmp_path / "account.session", allow_all_chats=True)
    telegram = AsyncMock()
    telegram.is_connected = lambda: True
    telegram.get_entity.return_value = types.User(id=777000, first_name="Telegram")
    telegram.get_messages.return_value = [
        types.Message(
            id=1,
            peer_id=types.PeerUser(777000),
            date=BASE,
            message="SYNTHETIC_SECURITY_SENTINEL",
        )
    ]
    backend = TelegramBackend(settings, runtime=TelegramRuntime(settings, client=telegram))
    async with Client(create_server(build_service(backend, settings)), mode=mode) as client:
        # The canonical ID remains denied; Unicode aliases must fail before any entity/message RPC.
        canonical = await client.call_tool("get_messages", {"refs": ["777000:1"]})
        assert canonical.structured_content is not None
        assert canonical.structured_content["messages"] == []
        assert canonical.structured_content["issues"][0]["code"] == "ACCESS_DENIED"

        arguments = (
            {"refs": [reference]}
            if tool == "get_messages"
            else {"ref": reference, "before": 0, "after": 0, "reply_depth": 0}
        )
        result = await client.call_tool(tool, arguments)
        serialized = result.model_dump_json()
        assert "SYNTHETIC_SECURITY_SENTINEL" not in serialized
        if tool == "get_messages":
            assert not result.is_error and result.structured_content is not None
            data = result.structured_content
            assert data["messages"] == []
            assert data["issues"][0]["code"] == "INVALID_REFERENCE"
            assert data["issues"][0]["input_index"] == 0
        else:
            assert result.is_error
            text = "".join(block.text for block in result.content if block.type == "text")
            assert json.loads(text[text.index("{") :])["code"] == "INVALID_REFERENCE"
        telegram.get_entity.assert_not_awaited()
        telegram.get_messages.assert_not_awaited()


@pytest.mark.parametrize(
    ("ref", "expected_code"),
    [
        ("777000", "ACCESS_DENIED"),
        ("77700\u0660", "INVALID_REFERENCE"),
        ("77700\uff10", "INVALID_REFERENCE"),
    ],
)
async def test_chat_ref_tools_reject_service_chat_and_unicode_aliases_before_entity_rpc(
    tmp_path, ref: str, expected_code: str
) -> None:
    settings = Settings(
        session_path=tmp_path / "account.session",
        allow_all_chats=True,
        allow_send_messages=True,
        allow_all_write_chats=True,
    )
    telegram = AsyncMock()
    telegram.is_connected = lambda: True
    telegram.get_entity.return_value = types.User(id=777000, first_name="Telegram")
    telegram.get_me.return_value = types.User(id=101, first_name="Owner")
    backend = TelegramBackend(settings, runtime=TelegramRuntime(settings, client=telegram))
    calls = (
        ("get_chat", {"chat_ref": ref}),
        ("get_history", {"chat_ref": ref}),
        ("get_changes", {"chat_ref": ref}),
        ("create_watch", {"name": "service-check", "chat_refs": [ref]}),
        ("resolve_recipient", {"chat_ref": ref}),
        ("send_message", {"chat_ref": ref, "text": "Hello", "idempotency_key": "k-1"}),
    )
    async with Client(create_server(build_service(backend, settings))) as client:
        for tool_name, arguments in calls:
            result = await client.call_tool(tool_name, arguments)
            assert result.is_error, f"{tool_name}({ref!r}) must fail"
            text = "".join(block.text for block in result.content if block.type == "text")
            assert json.loads(text[text.index("{") :])["code"] == expected_code
    telegram.get_entity.assert_not_awaited()
    telegram.get_messages.assert_not_awaited()
