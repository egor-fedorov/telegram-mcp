"""A draft write and the following verification can fail independently."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from telegram_mcp.adapters.config import Settings
from telegram_mcp.domain.models import ToolError
from tests.support.outbound import approve, outbound_fixture


@pytest.mark.parametrize("operation", ["create", "replace", "clear", "restore"])
async def test_read_back_failure_preserves_previous_snapshot_after_restart(
    tmp_path, monkeypatch, operation
):
    async with outbound_fixture(tmp_path) as env:
        telegram = env.telegram
        if operation != "create":
            await telegram.save_draft("1", "Original user draft")
        previous = await env.service.get_draft("1")
        current = previous
        if operation == "restore":
            current = await env.service.update_draft(
                "1", "Replacement", previous.revision, confirm=approve
            )
        save = AsyncMock(wraps=telegram.save_draft)
        read = telegram.draft

        async def fail_verification(chat_id):
            if save.await_count:
                raise ToolError("CONNECTION_ERROR", "private diagnostic")
            return await read(chat_id)

        with monkeypatch.context() as patch:
            patch.setattr(telegram, "save_draft", save)
            patch.setattr(telegram, "draft", fail_verification)
            with pytest.raises(ToolError, match="DRAFT_UNVERIFIED") as error:
                if operation == "create":
                    await env.service.create_draft("1", "New draft")
                elif operation == "restore":
                    await env.service.restore_draft("1", current.revision, apply=True)
                else:
                    text = "" if operation == "clear" else "New draft"
                    await env.service.update_draft("1", text, current.revision, confirm=approve)
        save.assert_awaited_once()
        assert not error.value.retryable and "get_draft" in error.value.detail
        assert "private diagnostic" not in str(error.value)

    async with outbound_fixture(tmp_path, telegram=telegram) as reopened:
        assert await reopened.store.previous_draft("101", "1") == previous
        assert await reopened.store.owned_draft("101", "1") == current
        observed = await reopened.service.get_draft("1")
        assert not observed.owned
        expected = {"clear": "", "restore": previous.text}.get(operation, "New draft")
        assert observed.text == expected


@pytest.mark.parametrize("before_save", [True, False])
async def test_snapshot_failure_distinguishes_dispatch_and_redacts_audit(
    tmp_path, monkeypatch, before_save
):
    settings = Settings(
        allow_drafts=True, allowed_chat_ids=["1"], allowed_write_chat_ids=["1"], outbound_audit=True
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        persist = env.store.save_draft

        async def fail_snapshot(account, draft, previous):
            if before_save or draft.owned:
                raise ToolError("OUTBOUND_STORAGE_UNAVAILABLE", "private path")
            await persist(account, draft, previous)

        monkeypatch.setattr(env.store, "save_draft", fail_snapshot)
        expected = "OUTBOUND_STORAGE_UNAVAILABLE" if before_save else "DRAFT_UNVERIFIED"
        with pytest.raises(ToolError, match=expected):
            await env.service.create_draft("1", "private text")
        assert bool(env.telegram.drafts) is not before_save
        assert not (await env.service.get_draft("1")).owned
        line = settings.audit_path.read_text()
        event = json.loads(line)
        assert event["stage"] == ("failed" if before_save else "unknown")
        assert event["code"] == expected and "private" not in line


async def test_cancellation_during_read_back_does_not_claim_ownership(tmp_path, monkeypatch):
    async with outbound_fixture(tmp_path) as env:
        read = env.telegram.draft

        async def cancel_after_save(chat_id):
            if env.telegram.drafts:
                raise asyncio.CancelledError
            return await read(chat_id)

        monkeypatch.setattr(env.telegram, "draft", cancel_after_save)
        with pytest.raises(asyncio.CancelledError):
            await env.service.create_draft("1", "Draft")
        assert not (await env.store.owned_draft("101", "1")).owned
