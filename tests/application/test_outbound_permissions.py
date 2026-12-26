"""Local recipient and confirmation policies never expand retrieval permissions."""

import pytest

from telegram_mcp.adapters.config import Settings
from telegram_mcp.domain.models import Chat, MessageButton, ReplyMarkup, ToolError
from telegram_mcp.domain.outbound import Draft
from tests.support.fakes import msg
from tests.support.outbound import approve, outbound_fixture


@pytest.mark.parametrize("mode", ["allowlist", "one_off", "all_chats"])
@pytest.mark.parametrize("kind", ["private", "bot", "group", "channel", "saved"])
async def test_recipient_modes_and_types(tmp_path, mode, kind):
    settings = Settings(
        allow_send_messages=True,
        allow_one_off_sends=mode == "one_off",
        allow_all_write_chats=mode == "all_chats",
        allowed_write_chat_ids=["1"] if mode == "allowlist" else [],
        allowed_chat_ids=["1"] if mode == "allowlist" else [],
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        env.backend.chats[0] = Chat(id="1", title="Recipient", type=kind, username="recruiter")
        if mode == "one_off" and kind not in ("private", "bot"):
            with pytest.raises(ToolError, match="WRITE_ACCESS_DENIED"):
                await env.service.send_message("@recruiter", "Hello", "key", confirm=approve)
            assert not env.telegram.send_calls
            return
        result = await env.service.send_message("@recruiter", "Hello", "key", confirm=approve)
        assert result.status == "sent" and result.chat_id == "1"
        operation = await env.store.operation("101", "key")
        assert operation.recipient.grant == mode
        assert settings.allowed_write_chat_ids == (["1"] if mode == "allowlist" else [])
        if mode != "allowlist":
            assert "catalog" not in env.backend.backend_calls
            with pytest.raises(ToolError, match="ACCESS_DENIED"):
                await env.service.get_history(chat_ref="1")


@pytest.mark.parametrize("mode", ["one_off", "all_chats"])
@pytest.mark.parametrize("blocked", ["service", "forum"])
async def test_broad_grants_do_not_override_exclusions(tmp_path, mode, blocked):
    settings = Settings(
        allow_send_messages=True,
        allow_one_off_sends=mode == "one_off",
        allow_all_write_chats=mode == "all_chats",
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        chat = Chat(
            id="777000" if blocked == "service" else "1",
            title="Unavailable",
            type="private" if blocked == "service" else "group",
            is_forum=blocked == "forum",
        )
        env.backend.chats = [chat]
        with pytest.raises(ToolError, match=r"ACCESS_DENIED|WRITE_UNSUPPORTED"):
            await env.service.send_message(chat.id, "Hello", "key", confirm=approve)
        assert not env.telegram.send_calls


@pytest.mark.parametrize("mode", ["one_off", "all_chats"])
async def test_broad_grants_still_require_the_action_flag(tmp_path, mode):
    settings = Settings(
        allow_one_off_sends=mode == "one_off", allow_all_write_chats=mode == "all_chats"
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        with pytest.raises(ToolError, match="WRITES_DISABLED"):
            await env.service.send_message("1", "Hello", "key", confirm=approve)
        assert not env.service.writes_enabled and not env.telegram.send_calls


async def test_one_off_send_forces_confirmation_despite_optional_forms(tmp_path):
    settings = Settings(
        allow_send_messages=True,
        allow_one_off_sends=True,
        require_send_message_confirmation=False,
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        result = await env.service.send_message("1", "Hello", "key")
        assert result.error.code == "CONFIRMATION_UNSUPPORTED"
        assert not env.telegram.send_calls
        assert (await env.service.get_status())["confirmation_required"] is True


@pytest.mark.slow
async def test_repeated_declined_operations_remain_durable(tmp_path):
    for index in range(8):
        settings = Settings(allow_send_messages=True, allow_one_off_sends=True)
        async with outbound_fixture(tmp_path / str(index), settings=settings) as env:
            result = await env.service.send_message("1", "Synthetic text", "declined")
            assert result.error.code == "CONFIRMATION_UNSUPPORTED"
            stored = await env.store.operation("101", "declined")
            assert stored.receipt == result and not stored.dispatched
            assert not env.telegram.send_calls


@pytest.mark.parametrize("mode", ["one_off", "all_chats"])
async def test_reply_requires_read_access_before_fetching_message(tmp_path, mode):
    settings = Settings(
        allow_send_messages=True,
        allow_one_off_sends=mode == "one_off",
        allow_all_write_chats=mode == "all_chats",
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        result = await env.service.send_message(
            "1", "Reply", "key", reply_to="1:7", confirm=approve
        )
        assert result.error.code == "ACCESS_DENIED" and not env.telegram.send_calls
        assert "message" not in env.backend.backend_calls


@pytest.mark.parametrize("action", ["draft", "callback"])
async def test_global_writes_do_not_grant_reads_for_stateful_actions(tmp_path, action):
    settings = Settings(allow_all_write_chats=True, allow_drafts=True, allow_bot_callbacks=True)
    async with outbound_fixture(tmp_path, settings=settings) as env:
        with pytest.raises(ToolError, match="ACCESS_DENIED"):
            if action == "draft":
                await env.service.create_draft("1", "Draft")
            else:
                await env.service.invoke_button("2:7", "button", "rev", "key", approve)
        assert not env.telegram.drafts and not env.telegram.callback_calls


def button(env):
    env.telegram.button_message = msg("2", 7).model_copy(
        update={
            "revision": "one",
            "reply_markup": ReplyMarkup(
                type="inline",
                rows=[[MessageButton(button_id="opaque", type="callback", text="Details")]],
            ),
        }
    )


@pytest.mark.parametrize("disabled", ["message", "file", "callback", "draft"])
async def test_confirmation_switches_are_independent(tmp_path, disabled):
    async with outbound_fixture(tmp_path) as env:
        flag = {
            "message": "require_send_message_confirmation",
            "file": "require_send_file_confirmation",
            "callback": "require_bot_callback_confirmation",
            "draft": "require_draft_overwrite_confirmation",
        }[disabled]
        setattr(env.settings, flag, False)
        env.settings.allow_all_write_chats = True
        env.settings.allowed_write_chat_ids = []
        path = tmp_path / "cv.txt"
        path.write_text("Synthetic CV")
        file = await env.service.register_file(path=str(path))
        button(env)
        env.telegram.drafts["1"] = Draft(chat_id="1", text="User", revision="old", exists=True)
        results = {
            "message": await env.service.send_message("1", "Hello", "message"),
            "file": await env.service.send_file("1", file.file_id, "CV", "file"),
            "callback": await env.service.invoke_button("2:7", "opaque", "one", "callback"),
        }
        for kind, result in results.items():
            expected = (
                ("completed" if kind == "callback" else "sent") if kind == disabled else "failed"
            )
            assert result.status == expected
            operation = await env.store.operation("101", kind)
            if kind == disabled:
                assert not operation.confirmed and operation.confirmation_source == "config"
            else:
                assert result.error.code == "CONFIRMATION_UNSUPPORTED"
        if disabled == "draft":
            result = await env.service.update_draft("1", "New", "old")
            assert result.text == "New" and result.owned
            with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
                await env.service.update_draft("1", "Stale", "old")
        else:
            with pytest.raises(ToolError, match="CONFIRMATION_UNSUPPORTED"):
                await env.service.update_draft("1", "New", "old")


async def test_global_draft_listing_is_bounded_by_read_access(tmp_path):
    settings = Settings(allow_drafts=True, allow_all_write_chats=True, allowed_chat_ids=["1", "2"])
    async with outbound_fixture(tmp_path, settings=settings) as env:
        env.backend.chats.append(Chat(id="3", title="Denied", type="private"))
        first = await env.service.list_drafts(limit=1)
        second = await env.service.list_drafts(limit=1, cursor=first.next_cursor)
        assert [d.chat_id for d in first.drafts + second.drafts] == ["1", "2"]
        assert second.next_cursor is None and not first.issues and not second.issues


async def test_callback_without_form_keeps_revision_and_uncertainty_guards(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.settings.require_bot_callback_confirmation = False
        button(env)
        with pytest.raises(ToolError, match="MESSAGE_CONFLICT"):
            await env.service.invoke_button("2:7", "opaque", "stale", "stale")
        env.telegram.callback_error = ToolError("CONNECTION_ERROR", "Lost response")
        result = await env.service.invoke_button("2:7", "opaque", "one", "key")
        assert result.status == "unknown"
        assert await env.service.invoke_button("2:7", "opaque", "one", "key") == result
        assert env.telegram.callback_calls == 1


async def test_allowlisted_recipient_retains_read_requirement(tmp_path):
    settings = Settings(
        allow_send_messages=True, allow_one_off_sends=True, allowed_write_chat_ids=["1"]
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        with pytest.raises(ToolError, match="ACCESS_DENIED"):
            await env.service.send_message("1", "Hello", "key", confirm=approve)


@pytest.mark.parametrize(
    "global_writes,one_off,expected",
    [(False, False, False), (False, True, True), (True, True, False)],
)
async def test_status_reports_effective_confirmation_summary(
    tmp_path, global_writes, one_off, expected
):
    settings = Settings(
        allow_send_messages=True,
        allow_send_files=True,
        allow_drafts=True,
        allow_bot_callbacks=True,
        allow_all_write_chats=global_writes,
        allow_one_off_sends=one_off,
        require_send_message_confirmation=False,
        require_send_file_confirmation=False,
        require_bot_callback_confirmation=False,
        require_draft_overwrite_confirmation=False,
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        status = await env.service.get_status()
        assert status["confirmation_required"] is expected
        assert status["mode"] == "read_write"


@pytest.mark.parametrize("kind", ["file", "callback", "draft"])
async def test_no_form_policy_does_not_enable_disabled_actions(tmp_path, kind):
    async with outbound_fixture(tmp_path) as env:
        env.settings.allow_all_write_chats = True
        env.settings.allowed_write_chat_ids = []
        env.settings.require_send_file_confirmation = False
        env.settings.require_bot_callback_confirmation = False
        env.settings.require_draft_overwrite_confirmation = False
        env.settings.allow_send_files = env.settings.allow_bot_callbacks = (
            env.settings.allow_drafts
        ) = False
        with pytest.raises(ToolError, match="WRITES_DISABLED"):
            if kind == "file":
                await env.service.send_file("1", "file", "CV", "key")
            elif kind == "callback":
                await env.service.invoke_button("2:7", "opaque", "one", "key")
            else:
                await env.service.create_draft("1", "Draft")
        assert (
            not env.telegram.send_calls
            and not env.telegram.callback_calls
            and not env.telegram.drafts
        )


async def test_get_chat_checks_send_permission_with_single_resolve_and_surfaces_transient_errors(
    tmp_path, monkeypatch
):
    async with outbound_fixture(tmp_path) as env:
        details = await env.service.get_chat("1")
        assert details["server_can_send"] is True
        assert env.backend.resolve_calls == [("1", True)]

        env.backend.resolve_calls.clear()
        env.backend.chats[0].is_forum = True
        forum = await env.service.get_chat("1")
        assert forum["server_can_send"] is False
        assert env.backend.resolve_calls == [("1", True)]

        env.backend.chats[0].is_forum = False
        env.backend.resolve_calls.clear()

        async def transient_require_read(_chat_id: str) -> None:
            raise ToolError("CATALOG_LOADING", "Catalog still loading.", 2)

        assert env.service._outbound is not None
        monkeypatch.setattr(env.service._outbound, "require_read", transient_require_read)
        with pytest.raises(ToolError, match="CATALOG_LOADING") as caught:
            await env.service.get_chat("1")
        assert caught.value.retry_after == 2
        assert env.backend.resolve_calls == [("1", True)]


async def test_list_drafts_uses_opaque_cursors_and_batches_requests(tmp_path, monkeypatch):
    settings = Settings(allow_drafts=True, allow_all_write_chats=True, allowed_chat_ids=["1", "2"])
    async with outbound_fixture(tmp_path, settings=settings) as env:
        batch_calls: list[list[str]] = []
        owned_batch_calls: list[list[str]] = []
        original_get_drafts = env.telegram.get_drafts
        original_owned_drafts = env.store.owned_drafts

        async def counting_get_drafts(chat_ids):
            batch_calls.append(list(chat_ids))
            return await original_get_drafts(chat_ids)

        async def counting_owned_drafts(account, chat_ids):
            owned_batch_calls.append(list(chat_ids))
            return await original_owned_drafts(account, chat_ids)

        monkeypatch.setattr(env.telegram, "get_drafts", counting_get_drafts)
        monkeypatch.setattr(env.store, "owned_drafts", counting_owned_drafts)

        first = await env.service.list_drafts(limit=1)
        assert first.next_cursor is not None and first.next_cursor not in {"1", "2"}
        second = await env.service.list_drafts(limit=1, cursor=first.next_cursor)
        assert [d.chat_id for d in first.drafts + second.drafts] == ["1", "2"]
        assert second.next_cursor is None
        assert batch_calls == [["1"], ["2"]]
        assert owned_batch_calls == [["1"], ["2"]]

        env.settings.allowed_chat_ids = ["1"]
        with pytest.raises(ToolError, match="CURSOR_MISMATCH"):
            await env.service.list_drafts(limit=1, cursor=first.next_cursor)


@pytest.mark.parametrize("stage", ["before", "dispatched", "answered"])
async def test_callback_interruption_boundaries(tmp_path, monkeypatch, stage):
    import asyncio

    from telegram_mcp.domain.outbound import CallbackReceipt

    async def interrupt(operation, ref, button_id, revision, progress):
        if stage != "before":
            await progress(None)
        if stage == "answered":
            await progress(
                CallbackReceipt(
                    operation_id=operation.operation_id, status="completed", message="Received"
                )
            )
            saved = await env.store.operation(operation.account_id, "button")
            assert saved and saved.receipt.status == "completed" and not saved.payload
        raise asyncio.CancelledError

    async with outbound_fixture(tmp_path) as env:
        button(env)
        monkeypatch.setattr(env.telegram, "callback", interrupt)
        with pytest.raises(asyncio.CancelledError):
            await env.service.invoke_button("2:7", "opaque", "one", "button", approve)
    async with outbound_fixture(tmp_path) as restarted:
        button(restarted)
        result = await restarted.service.invoke_button("2:7", "opaque", "one", "button", approve)
        assert (
            result.status
            == {"before": "failed", "dispatched": "unknown", "answered": "completed"}[stage]
        )
        if stage == "answered":
            assert result.message == "Received"
        assert restarted.telegram.callback_calls == 0


@pytest.mark.parametrize("code", ["OUTBOUND_INCOMPATIBLE", "OUTBOUND_STORAGE_UNAVAILABLE"])
async def test_journal_status_independent_of_connectivity(tmp_path, monkeypatch, code):
    async def broken():
        raise ToolError(code, str(tmp_path))

    async with outbound_fixture(tmp_path) as env:
        monkeypatch.setattr(env.store, "journal_health", broken)
        status = await env.service.get_status()
        assert status["authorized"] and status["connected"]
        assert status["journal"] == {
            "state": "unavailable",
            "error": code,
            "cooldowns_fresh": False,
        }


@pytest.mark.parametrize("size", [0, 1000, 10000])
async def test_status_compact_lists_are_opt_in(tmp_path, monkeypatch, size):
    ids = list(map(str, range(1, size + 1)))
    async with outbound_fixture(tmp_path) as env:
        env.settings.allowed_chat_ids = env.settings.allowed_write_chat_ids = ids
        env.settings.allowed_folder_ids = list(range(size))
        monkeypatch.setattr("telegram_mcp.adapters.outbound_store.MAX_OPERATIONS", 0)
        full = await env.service.get_status()
        small = await env.service.get_status(compact=True)
        for key in ("allowed_chat_ids", "allowed_write_chat_ids", "allowed_folder_ids"):
            assert len(full[key]) == size and small[key] == full[key][:10]
            assert small[key + "_count"] == size and small[key + "_truncated"] == (size > 10)
        assert small["journal"]["state"] == "full" and small["journal"]["cooldowns_fresh"]
