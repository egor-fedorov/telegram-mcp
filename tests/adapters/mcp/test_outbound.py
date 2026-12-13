"""MCP-native confirmation, capability reporting, and non-blocking human waits."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from mcp.client import Client
from mcp.server.mcpserver.context import Context
from mcp_types import ClientCapabilities, ElicitResult

from telegram_mcp.adapters.mcp import create_server
from telegram_mcp.adapters.mcp.confirmation import ConfirmationRounds, FormRequired
from telegram_mcp.adapters.tool_gate import ToolCallGate
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.outbound import CallbackReceipt, OutboundOperation, SendReceipt
from tests.support.outbound import outbound_fixture


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("cause", ["RATE_LIMITED", "AUTH_NOTIFICATION_FILTERED"])
async def test_unverified_draft_returns_safe_recovery_advice(tmp_path, monkeypatch, mode, cause):
    async with outbound_fixture(tmp_path) as env:
        original_read = env.telegram.draft
        save = AsyncMock(wraps=env.telegram.save_draft)

        async def read(chat_id):
            if save.await_count:
                delay = 15 if cause == "RATE_LIMITED" else None
                raise ToolError(cause, "private diagnostic", delay)
            return await original_read(chat_id)

        monkeypatch.setattr(env.telegram, "save_draft", save)
        monkeypatch.setattr(env.telegram, "draft", read)
        async with Client(create_server(env.service, owns_service=False), mode=mode) as client:
            result = await client.call_tool("create_draft", {"chat_ref": "1", "text": "private"})
        save.assert_awaited_once()
        assert result.is_error and "private" not in str(result.content)
        assert result.content[0].type == "text"
        issue = json.loads(result.content[0].text.split(": ", 1)[-1])
        assert issue["code"] == "DRAFT_UNVERIFIED" and "get_draft" in issue["message"]
        waits = await env.store.cooldowns("101", env.clock.utc_now())
        if cause == "RATE_LIMITED":
            assert issue["retry_after_seconds"] == 15 and "account" in waits
        else:
            assert "retry_after_seconds" not in issue and not waits


async def test_blank_file_id_returns_tool_error_without_creating_an_operation(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        async with Client(create_server(env.service, owns_service=False)) as client:
            result = await client.call_tool(
                "send_file",
                {"chat_ref": "1", "file_id": "", "caption": "File", "idempotency_key": "key"},
            )
        assert result.is_error and "INVALID_ARGUMENT" in str(result.content)
        assert await env.store.operation("101", "key") is None
        assert not env.telegram.send_calls


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("schema_mode", ["compact", "full"])
async def test_one_off_form_remains_bound_when_username_and_title_change(
    tmp_path, mode, schema_mode
):
    async with outbound_fixture(tmp_path) as env:
        env.settings.allowed_chat_ids = env.settings.allowed_write_chat_ids = []
        env.settings.allow_one_off_sends = True
        env.settings.require_send_message_confirmation = False
        env.backend.chats[0].username = "recruiter"
        forms = []

        async def confirm(context, params):
            forms.append(params.message)
            env.backend.chats[0].username = "renamed"
            env.backend.chats[0].title = "Renamed person"
            return ElicitResult(action="accept", content={"approve": True})

        server = create_server(env.service, owns_service=False, schema_mode=schema_mode)
        async with Client(server, mode=mode, elicitation_callback=confirm) as client:
            status = (await client.call_tool("get_status", {})).structured_content
            assert status["allow_one_off_sends"] is True
            assert status["require_send_message_confirmation"] is False
            assert status["confirmation_required"] is True
            result = await client.call_tool(
                "send_message",
                {
                    "chat_ref": "@recruiter",
                    "text": "Exact text",
                    "idempotency_key": "one-off",
                },
            )
        assert not result.is_error and result.structured_content["status"] == "sent"
        assert len(forms) == 1 and "One-time permission" in forms[0]
        assert "'Recipient' (1)" in forms[0] and "Username: 'recruiter'" in forms[0]
        assert len(env.telegram.send_calls) == 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("schema_mode", ["compact", "full"])
@pytest.mark.parametrize("kind", ["message", "file", "callback"])
@pytest.mark.parametrize("state", ["pending", "success", "failed", "unknown"])
async def test_get_send_status_returns_persisted_receipt_without_dispatch(
    tmp_path, mode, schema_mode, kind, state
):
    status = ("completed" if kind == "callback" else "sent") if state == "success" else state
    receipt = (
        CallbackReceipt.model_validate(
            {"operation_id": "stored", "status": status, "message": "Callback response"}
        )
        if kind == "callback"
        else SendReceipt.model_validate(
            {"operation_id": "stored", "status": status, "chat_id": "1"}
        )
    )
    async with outbound_fixture(tmp_path) as env:
        await env.store.create_operation(
            OutboundOperation(
                operation_id="stored",
                account_id="101",
                idempotency_key="stored-key",
                kind=kind,
                request_hash="hash",
                chat_id="2" if kind == "callback" else "1",
                random_id=42,
                receipt=receipt,
            )
        )
        server = create_server(env.service, owns_service=False, schema_mode=schema_mode)
        async with Client(server, mode=mode) as client:
            result = await client.call_tool("get_send_status", {"operation_id": "stored"})
        assert not result.is_error, result
        assert result.structured_content["result"]["status"] == status
        assert result.structured_content["result"]["operation_id"] == "stored"
        assert result.content[0].type == "text"
        assert json.loads(result.content[0].text) == result.structured_content
        assert not env.telegram.send_calls and env.telegram.callback_calls == 0


@pytest.mark.parametrize("changed", ["description", "expired", "unsolicited", "reused"])
async def test_confirmation_rounds_reject_invalid_or_reused_approval(monkeypatch, changed):
    context = SimpleNamespace(
        client_capabilities=ClientCapabilities.model_validate({"elicitation": {"form": {}}}),
        protocol_version="2026-07-28",
        request_state=None,
        input_responses=None,
    )
    rounds = ConfirmationRounds()
    ask = rounds.confirmation(cast(Context[None, Any], context), ToolCallGate())
    assert ask is not None
    monkeypatch.setattr("telegram_mcp.adapters.mcp.confirmation.time.monotonic", lambda: 1000)
    with pytest.raises(FormRequired) as challenge:
        await ask("Send exact text; operation one")
    context.request_state = challenge.value.result.request_state
    context.input_responses = {"approve": ElicitResult(action="accept", content={"approve": True})}
    if changed == "expired":
        monkeypatch.setattr("telegram_mcp.adapters.mcp.confirmation.time.monotonic", lambda: 1121)
    elif changed == "unsolicited":
        context.request_state = None
    elif changed == "reused":
        assert await ask("Send exact text; operation one")
    with pytest.raises(ToolError, match=r"CONFIRMATION_(EXPIRED|INVALID)"):
        await ask(
            "Send different text" if changed == "description" else "Send exact text; operation one"
        )


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_confirmed_send_has_typed_receipt_and_bound_form(tmp_path, mode):
    forms = []

    async def confirm(context, params):
        forms.append(params)
        return ElicitResult(action="accept", content={"approve": True})

    async with outbound_fixture(tmp_path) as env:
        server = create_server(env.service, owns_service=False, schema_mode="full")
        async with Client(server, mode=mode, elicitation_callback=confirm) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert len(tools) == 36
            assert tools["send_message"].annotations is not None
            assert not tools["send_message"].annotations.read_only_hint
            assert tools["send_message"].annotations.idempotent_hint
            assert "ctx" not in tools["send_message"].input_schema["properties"]
            status = await client.call_tool("get_status", {})
            assert status.structured_content["confirmation_supported"] is True
            result = await client.call_tool(
                "send_message", {"chat_ref": "1", "text": "Approved text", "idempotency_key": "one"}
            )
            assert not result.is_error, result
            assert result.structured_content["status"] == "sent"
            assert result.structured_content["message_ref"] == "1:10"
            assert (
                len(forms) == 1
                and "Approved text" in forms[0].message
                and "(1)" in forms[0].message
            )
            again = await client.call_tool(
                "send_message", {"chat_ref": "1", "text": "Approved text", "idempotency_key": "one"}
            )
            assert again.structured_content == result.structured_content and len(forms) == 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("answer", ["unsupported", "decline", "cancel", "false"])
async def test_client_must_explicitly_approve(tmp_path, mode, answer):
    async def confirm(context, params):
        return ElicitResult(
            action="accept" if answer == "false" else answer,
            content={"approve": False} if answer == "false" else None,
        )

    async with outbound_fixture(tmp_path) as env:
        server = create_server(env.service, owns_service=False)
        async with Client(
            server, mode=mode, elicitation_callback=None if answer == "unsupported" else confirm
        ) as client:
            result = await client.call_tool(
                "send_message", {"chat_ref": "1", "text": "No send", "idempotency_key": "key"}
            )
            assert not result.is_error
            assert result.structured_content["status"] == "failed"
            assert result.structured_content["error"]["code"].startswith("CONFIRMATION_")
            assert not env.telegram.send_calls


async def test_confirmation_releases_tool_capacity_for_reads(tmp_path):
    status = None

    async def confirm(context, params):
        nonlocal status
        status = await context.session.call_tool("get_status", {})
        return ElicitResult(action="accept", content={"approve": not status.is_error})

    async with outbound_fixture(tmp_path) as env:
        gate = ToolCallGate(capacity=1, timeout_seconds=1)
        server = create_server(env.service, owns_service=False, gate=gate)
        async with Client(server, mode="legacy", elicitation_callback=confirm) as client:
            result = await client.call_tool(
                "send_message", {"chat_ref": "1", "text": "One", "idempotency_key": "key"}
            )
        assert status is not None, result
        assert not status.is_error, status.model_dump_json()
        assert status.structured_content["authorized"] is True
        assert result.structured_content["status"] == "sent", result
