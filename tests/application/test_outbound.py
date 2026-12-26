"""Permissions, conflicts, immutable files and durable recovery before any live sends."""

import asyncio
from datetime import timedelta

import pytest

from telegram_mcp.adapters.config import Settings
from telegram_mcp.domain.models import Chat, MessageButton, ReplyMarkup, ToolError
from telegram_mcp.domain.outbound import Draft
from tests.support.fakes import msg
from tests.support.outbound import approve, outbound_fixture


async def test_send_replays_after_restart_and_rejects_changed_payload(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        first = await env.service.send_message("1", "Привет 😀", "request-1", confirm=approve)
        assert first.status == "sent" and len(env.telegram.send_calls) == 1
        assert (await env.store.operation("101", "request-1")).payload == {}
        telegram = env.telegram
    async with outbound_fixture(tmp_path, telegram=telegram) as env:
        assert await env.service.send_message("1", "Привет 😀", "request-1") == first
        assert len(telegram.send_calls) == 1
        with pytest.raises(ToolError, match="IDEMPOTENCY_CONFLICT"):
            await env.service.send_message("1", "Other text", "request-1", confirm=approve)


async def test_unknown_send_uses_same_random_id_and_confirmation_after_restart(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.send_error = ToolError("CONNECTION_ERROR", "Lost response")
        first = await env.service.send_message("1", "Hello", "key", confirm=approve)
        assert first.status == "unknown"
        assert (await env.service.get_send_status(first.operation_id)).status == "unknown"
        telegram = env.telegram
        random_id = telegram.send_calls[0][0]
    telegram.send_error = None
    async with outbound_fixture(tmp_path, telegram=telegram) as env:
        recovered = await env.service.send_message("1", "Hello", "key")
        assert recovered.status == "sent" and recovered.operation_id == first.operation_id
        assert [call[0] for call in telegram.send_calls] == [random_id, random_id]


async def test_duplicate_while_awaiting_approval_does_not_ask_or_send_twice(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    async def confirm(description):
        entered.set()
        await release.wait()
        return True

    async with outbound_fixture(tmp_path) as env:
        task = asyncio.create_task(env.service.send_message("1", "One", "key", confirm=confirm))
        await asyncio.wait_for(entered.wait(), timeout=10)
        duplicate = await env.service.send_message("1", "One", "key", confirm=approve)
        assert duplicate.status == "pending" and not env.telegram.send_calls
        release.set()
        result = await task
        assert result.operation_id == duplicate.operation_id and len(env.telegram.send_calls) == 1


@pytest.mark.parametrize(
    "confirmation,code", [(None, "CONFIRMATION_UNSUPPORTED"), (False, "CONFIRMATION_DECLINED")]
)
async def test_missing_or_declined_confirmation_never_dispatches(tmp_path, confirmation, code):
    async def decline(description):
        return False

    async with outbound_fixture(tmp_path) as env:
        receipt = await env.service.send_message(
            "1", "Hello", "key", confirm=decline if confirmation is False else None
        )
        assert receipt.status == "failed" and receipt.error.code == code
        assert env.telegram.send_calls == []


@pytest.mark.parametrize("changed", ["read", "write", "flag", "account"])
async def test_rechecks_permission_and_account_after_confirmation(tmp_path, changed):
    async with outbound_fixture(tmp_path) as env:

        async def change(description):
            if changed == "read":
                env.settings.allowed_chat_ids = []
            elif changed == "write":
                env.settings.allowed_write_chat_ids = []
            elif changed == "flag":
                env.settings.allow_send_messages = False
            else:
                env.telegram.account = "102"
            return True

        result = await env.service.send_message("1", "Hello", "key", confirm=change)
        assert result.status == "failed" and not env.telegram.send_calls


async def test_public_read_exception_does_not_grant_writes(tmp_path):
    settings = Settings(
        allow_send_messages=True, allow_public_channel_reads=True, allowed_write_chat_ids=["1"]
    )
    async with outbound_fixture(tmp_path, settings=settings) as env:
        env.backend.chats[0] = Chat(id="1", title="Public", type="channel", username="public")
        with pytest.raises(ToolError, match="ACCESS_DENIED"):
            await env.service.send_message("1", "Hello", "key", confirm=approve)
        assert env.telegram.send_calls == []


async def test_flood_wait_survives_restart_without_dispatching_early(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.send_error = ToolError("RATE_LIMITED", "Wait", 60)
        first = await env.service.send_message("1", "Hello", "key", confirm=approve)
        assert first.status == "pending" and first.retry_at
        telegram, clock = env.telegram, env.clock
    telegram.send_error = None
    async with outbound_fixture(tmp_path, telegram=telegram, clock=clock) as env:
        assert await env.service.send_message("1", "Hello", "key") == first
        assert len(telegram.send_calls) == 1
        clock.now += timedelta(seconds=61)
        assert (await env.service.send_message("1", "Hello", "key")).status == "sent"
        assert telegram.send_calls[0][0] == telegram.send_calls[1][0]


async def test_account_cooldown_blocks_new_keys_after_restart(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.send_error = ToolError("RATE_LIMITED", "Wait", 60)
        await env.service.send_message("1", "Hello", "first", confirm=approve)
        telegram, clock = env.telegram, env.clock
    telegram.send_error = None
    async with outbound_fixture(tmp_path, telegram=telegram, clock=clock) as env:
        result = await env.service.send_message("2", "Other recipient", "second", confirm=approve)
        assert result.status == "pending" and len(telegram.send_calls) == 1
        status = await env.service.get_status()
        assert status["cooldowns"][0]["scope"] == "account"
        clock.now += timedelta(seconds=61)
        assert (
            await env.service.send_message("2", "Other recipient", "second", confirm=approve)
        ).status == "sent"


async def test_cancel_after_remote_send_remains_unknown_and_reuses_random_id(tmp_path, monkeypatch):
    sent = asyncio.Event()
    async with outbound_fixture(tmp_path) as env:
        original = env.telegram.send

        async def lose_reply(*args):
            await original(*args)
            sent.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(env.telegram, "send", lose_reply)
        task = asyncio.create_task(env.service.send_message("1", "Hello", "key", confirm=approve))
        await asyncio.wait_for(sent.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        op = await env.store.operation("101", "key")
        assert op.receipt.status == "unknown" and op.dispatched
        assert op.payload["text"] == "Hello"
        monkeypatch.setattr(env.telegram, "send", original)
        recovered = await env.service.send_message("1", "Hello", "key")
        assert recovered.status == "sent" and recovered.operation_id == op.operation_id
        assert len(env.telegram.sent) == 1 and len(env.telegram.send_calls) == 2


async def test_cancel_during_confirmation_never_dispatches(tmp_path):
    entered = asyncio.Event()

    async def waiting(description):
        entered.set()
        await asyncio.Event().wait()
        return True

    async with outbound_fixture(tmp_path) as env:
        task = asyncio.create_task(env.service.send_message("1", "Hello", "key", confirm=waiting))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        operation = await env.store.operation("101", "key")
        assert not operation.dispatched and operation.receipt.status == "failed"
        assert not env.telegram.send_calls
    async with outbound_fixture(tmp_path) as reopened:
        stored = await reopened.store.operation("101", "key")
        assert stored.payload == {} and stored.receipt == operation.receipt
        assert await reopened.store.prune_payloads(apply=False) == 0
        assert await reopened.service.send_message("1", "Hello", "key") == stored.receipt
        assert not reopened.telegram.send_calls


@pytest.mark.parametrize("file_id", ["", "  \t"])
async def test_blank_file_id_rejected_before_preparing_send(tmp_path, file_id):
    async with outbound_fixture(tmp_path) as env:
        with pytest.raises(ToolError, match="INVALID_ARGUMENT"):
            await env.service.send_file("1", file_id, "Caption", "key", confirm=approve)
        assert not env.backend.backend_calls
        assert await env.store.operation("101", "key") is None
        assert not env.telegram.upload_calls and not env.telegram.send_calls


async def test_registered_file_keeps_original_bytes_and_receipt_after_removal(tmp_path):
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"Original CV")
    async with outbound_fixture(tmp_path) as env:
        file = await env.service.register_file(path=str(path))
        path.write_bytes(b"Changed local file")
        result = await env.service.send_file(
            "1", file.file_id, "Please find my CV", "cv-1", confirm=approve
        )
        assert result.status == "sent" and result.file.sha256 == file.sha256
        assert env.telegram.send_calls[0][2] == b"Original CV"
        assert env.telegram.send_calls[0][1].text == "Please find my CV"
        await env.store.remove_file(file.file_id)
        assert await env.service.send_file("1", file.file_id, "Please find my CV", "cv-1") == result
        assert len(env.telegram.send_calls) == 1


async def test_file_upload_failure_or_cancel_never_marks_operation_dispatched(tmp_path):
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"Original CV")
    async with outbound_fixture(tmp_path) as env:
        file = await env.service.register_file(path=str(path))
        env.telegram.upload_error = ToolError("CONNECTION_ERROR", "Upload dropped")
        failed = await env.service.send_file(
            "1", file.file_id, "CV", "upload-fail", confirm=approve
        )
        assert failed.status == "failed" and env.telegram.send_calls == []
        op_failed = await env.store.operation("101", "upload-fail")
        assert op_failed is not None and not op_failed.dispatched

        env.telegram.upload_error = ToolError("RATE_LIMITED", "Flood wait", 30)
        pending = await env.service.send_file(
            "1", file.file_id, "CV", "upload-wait", confirm=approve
        )
        assert pending.status == "pending" and pending.retry_at is not None
        op_wait = await env.store.operation("101", "upload-wait")
        assert op_wait is not None and not op_wait.dispatched and env.telegram.send_calls == []
        assert op_wait.payload["file_id"] == file.file_id
        env.clock.now += timedelta(seconds=31)

        entered = asyncio.Event()

        async def blocked_upload(chat_id, registered, data):
            entered.set()
            await asyncio.Event().wait()

        original_upload = env.telegram.upload_file
        env.telegram.upload_file = blocked_upload
        task = asyncio.create_task(
            env.service.send_file("1", file.file_id, "CV", "upload-cancel", confirm=approve)
        )
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        op_cancel = await env.store.operation("101", "upload-cancel")
        assert op_cancel is not None and not op_cancel.dispatched
        assert op_cancel.receipt.status == "failed" and env.telegram.send_calls == []
        assert op_cancel.payload == {}

        # Failure during SendMediaRequest stays unknown; retry upload errors never downgrade it.
        env.telegram.upload_file = original_upload
        env.telegram.upload_error = None
        env.telegram.send_error = ToolError("CONNECTION_ERROR", "Lost reply")
        uncertain = await env.service.send_file(
            "1", file.file_id, "CV", "send-uncertain", confirm=approve
        )
        assert uncertain.status == "unknown" and len(env.telegram.send_calls) == 1
        random_id = env.telegram.send_calls[0][0]

        env.telegram.upload_error = ToolError("CONNECTION_ERROR", "Retry upload failed")
        still_unknown = await env.service.send_file("1", file.file_id, "CV", "send-uncertain")
        assert still_unknown.status == "unknown" and len(env.telegram.send_calls) == 1

        env.telegram.upload_error = None
        env.telegram.send_error = None
        recovered = await env.service.send_file("1", file.file_id, "CV", "send-uncertain")
        assert recovered.status == "sent" and recovered.operation_id == uncertain.operation_id
        assert [call[0] for call in env.telegram.send_calls] == [random_id, random_id]


@pytest.mark.parametrize(
    "code", ["RATE_LIMITED", "CONNECTION_ERROR", "AUTH_REQUIRED", "ACCESS_DENIED"]
)
async def test_file_listing_distinguishes_unavailable_sources_from_failed_checks(tmp_path, code):
    async with outbound_fixture(tmp_path) as env:
        env.settings.allow_attachment_downloads = True
        now = env.clock.utc_now()
        local = await env.store.register("101", "local", "text/plain", b"local", now)
        await env.store.register(
            "101", "selected", "text/plain", b"source", now, "1:1:document", "doc:1"
        )
        env.backend.authorization_fault = ToolError(
            code, "Source check failed.", 30 if code == "RATE_LIMITED" else None
        )
        if code == "ACCESS_DENIED":
            assert (await env.service.list_files()).files == [local]
        else:
            with pytest.raises(ToolError, match=code) as failure:
                await env.service.list_files()
            assert failure.value.retry_after == env.backend.authorization_fault.retry_after


async def test_drafts_preserve_user_state_and_use_optimistic_revision(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        created = await env.service.create_draft("1", "First")
        assert created.owned
        with pytest.raises(ToolError, match="DRAFT_EXISTS"):
            await env.service.create_draft("1", "Overwrite")
        updated = await env.service.update_draft("1", "Second", created.revision)
        assert updated.owned and updated.revision != created.revision
        with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
            await env.service.update_draft("1", "Stale", created.revision)
        env.telegram.drafts["1"] = Draft(
            chat_id="1", text="User draft", revision="user", exists=True
        )
        with pytest.raises(ToolError, match="CONFIRMATION_UNSUPPORTED"):
            await env.service.update_draft("1", "Replacement", "user")
        replaced = await env.service.update_draft("1", "Replacement", "user", confirm=approve)
        assert replaced.owned and (await env.service.list_drafts()).drafts[0] == replaced


async def test_draft_changed_during_confirmation_is_not_overwritten(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.drafts["1"] = Draft(chat_id="1", text="Old", revision="old", exists=True)

        async def change(description):
            env.telegram.drafts["1"] = Draft(chat_id="1", text="New", revision="new", exists=True)
            return True

        with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
            await env.service.update_draft("1", "Agent", "old", confirm=change)
        assert (await env.service.get_draft("1")).text == "New"


async def test_text_draft_can_be_cleared(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        draft = await env.service.create_draft("1", "Hello")
        assert not draft.has_media and draft.file is None and draft.text == "Hello"
        empty = await env.service.update_draft("1", "", draft.revision)
        assert not empty.exists and not empty.has_media


async def test_draft_notice_refused_before_confirmation_or_snapshot(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        notice = "Your login code is 123456"
        with pytest.raises(ToolError, match="AUTH_NOTIFICATION_FILTERED"):
            await env.service.create_draft("1", notice)
        assert not env.telegram.drafts
        original = Draft(chat_id="1", text="User draft", revision="user", exists=True)
        env.telegram.drafts["1"] = original
        with pytest.raises(ToolError, match="AUTH_NOTIFICATION_FILTERED"):
            await env.service.update_draft("1", notice, original.revision)
        assert env.telegram.drafts["1"] == original
        assert await env.store.owned_draft("101", "1") is None


@pytest.mark.parametrize("apply", [False, True])
async def test_restore_filters_previous_draft_before_preview_or_save(tmp_path, apply):
    async with outbound_fixture(tmp_path) as env:
        current = await env.service.create_draft("1", "Security code review notes")
        previous = Draft(
            chat_id="1",
            text="Your login code is 123456",
            revision="previous",
            exists=True,
            supported=True,
        )
        await env.store.save_draft("101", current, previous)
        with pytest.raises(ToolError, match="AUTH_NOTIFICATION_FILTERED"):
            await env.service.restore_draft("1", current.revision if apply else None, apply=apply)
        assert await env.service.get_draft("1") == current
        assert await env.store.previous_draft("101", "1") == previous


async def test_draft_post_save_media_conflict_does_not_claim_ownership(tmp_path, monkeypatch):
    async with outbound_fixture(tmp_path) as env:
        original = env.telegram.save_draft

        async def concurrent_change(*args):
            await original(*args)
            env.telegram.drafts["1"].has_media = True
            env.telegram.drafts["1"].media_identity = "different-file"
            env.telegram.drafts["1"].revision = "user-change"

        monkeypatch.setattr(env.telegram, "save_draft", concurrent_change)
        with pytest.raises(ToolError, match="DRAFT_CONFLICT"):
            await env.service.create_draft("1", "My CV")
        assert not (await env.service.get_draft("1")).owned


@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize("file_id", ["registered-file", ""])
async def test_file_draft_is_refused_before_access_upload_confirmation_or_write(
    tmp_path, monkeypatch, update, file_id
):
    async with outbound_fixture(tmp_path) as env:
        existing = Draft(chat_id="1", text="User text", revision="user", exists=True)
        env.telegram.drafts["1"] = existing

        async def unexpected(*args, **kwargs):
            pytest.fail("File drafts must be rejected before any backend or file operation")

        for name in ("account_id", "draft", "save_draft"):
            monkeypatch.setattr(env.telegram, name, unexpected)
        monkeypatch.setattr(env.backend, "resolve_chat", unexpected)
        monkeypatch.setattr(env.store, "file", unexpected)
        with pytest.raises(ToolError, match="DRAFT_ATTACHMENT_UNSUPPORTED"):
            if update:
                await env.service.update_draft(
                    "1", "Changed", "user", file_id=file_id, confirm=unexpected
                )
            else:
                await env.service.create_draft("1", "Hello", file_id)
        assert env.telegram.drafts["1"] == existing


@pytest.mark.parametrize(
    "text,file,valid",
    [
        ("😀" * 2048, False, True),
        ("😀" * 2049, False, False),
        ("😀" * 512, True, True),
        ("😀" * 513, True, False),
    ],
)
def test_utf16_limits_do_not_truncate(text, file, valid):
    from telegram_mcp.domain.outbound import check_text

    if valid:
        check_text(text, file=file)
    else:
        with pytest.raises(ToolError, match="INVALID_ARGUMENT"):
            check_text(text, file=file)


async def test_callback_duplicate_and_unknown_are_never_reexecuted(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        message = msg("2", 7).model_copy(
            update={
                "revision": "one",
                "reply_markup": ReplyMarkup(
                    type="inline",
                    rows=[[MessageButton(button_id="opaque", type="callback", text="Details")]],
                ),
            }
        )
        env.telegram.button_message = message
        env.telegram.callback_error = ToolError("CONNECTION_ERROR", "Lost response")
        result = await env.service.invoke_button("2:7", "opaque", "one", "button-1", approve)
        assert result.status == "unknown" and env.telegram.callback_calls == 1
        env.telegram.button_message = message.model_copy(update={"revision": "two"})
        replay = await env.service.invoke_button("2:7", "opaque", "one", "button-1", approve)
        assert replay.operation_id == result.operation_id and env.telegram.callback_calls == 1
        with pytest.raises(ToolError, match="MESSAGE_CONFLICT"):
            await env.service.invoke_button("2:7", "opaque", "one", "new-key", approve)


@pytest.mark.parametrize("chat_type", ["private", "group", "channel", "saved"])
async def test_callback_requires_private_bot_dialog(tmp_path, chat_type):
    async with outbound_fixture(tmp_path) as env:
        env.backend.chats[1].type = chat_type
        with pytest.raises(ToolError, match="BUTTON_UNSUPPORTED"):
            await env.service.invoke_button("2:7", "opaque", "one", "key", approve)
        assert env.telegram.callback_calls == 0


@pytest.mark.parametrize("code", ["SERVER_BUSY", "CATALOG_LOADING"])
async def test_pre_dispatch_deferrable_errors_keep_key_pending_and_reusable(tmp_path, code):
    async with outbound_fixture(tmp_path) as env:
        calls = 0

        async def confirm(description):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ToolError(code, "Temporary load", 5)
            return True

        pending = await env.service.send_message("1", "Retry me", f"key-{code}", confirm=confirm)
        assert pending.status == "pending" and pending.retry_at is not None
        assert pending.error is not None and pending.error.code == code
        assert not env.telegram.send_calls
        stored = await env.store.operation("101", f"key-{code}")
        assert stored is not None and not stored.dispatched

        # Replaying before retry_at returns the pending receipt without re-running confirm.
        assert await env.service.send_message("1", "Retry me", f"key-{code}", confirm=confirm) == (
            pending
        )
        assert calls == 1

        env.clock.now += timedelta(seconds=6)
        sent = await env.service.send_message("1", "Retry me", f"key-{code}", confirm=confirm)
        assert sent.status == "sent" and sent.operation_id == pending.operation_id
        assert sent.error is None and sent.retry_at is None
        assert len(env.telegram.send_calls) == 1


async def test_permanent_failure_after_deferral_clears_stale_retry_at(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        calls = 0

        async def confirm(description):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ToolError("SERVER_BUSY", "Busy", 5)
            return False

        pending = await env.service.send_message("1", "Body", "clear-retry", confirm=confirm)
        assert pending.status == "pending" and pending.retry_at is not None
        env.clock.now += timedelta(seconds=6)
        failed = await env.service.send_message("1", "Body", "clear-retry", confirm=confirm)
        assert failed.status == "failed" and failed.retry_at is None
        assert failed.error is not None and failed.error.code == "CONFIRMATION_DECLINED"


async def test_callback_pre_dispatch_server_busy_stays_pending_and_retries(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.button_message = msg("2", 7).model_copy(
            update={
                "revision": "one",
                "reply_markup": ReplyMarkup(
                    type="inline",
                    rows=[[MessageButton(button_id="opaque", type="callback", text="Details")]],
                ),
            }
        )
        calls = 0

        async def confirm(description):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ToolError("SERVER_BUSY", "Busy", 5)
            return True

        pending = await env.service.invoke_button("2:7", "opaque", "one", "cb-busy", confirm)
        assert pending.status == "pending" and env.telegram.callback_calls == 0
        completed = await env.service.invoke_button("2:7", "opaque", "one", "cb-busy", confirm)
        assert completed.status == "completed" and completed.operation_id == pending.operation_id
        assert env.telegram.callback_calls == 1


async def test_get_status_deduplicates_cooldowns_and_reads_write_policy_once(tmp_path, monkeypatch):
    async with outbound_fixture(tmp_path) as env:
        now = env.clock.utc_now()
        await env.store.set_cooldown("101", "account", now + timedelta(seconds=45))
        await env.store.set_cooldown("101", "draft:1", now + timedelta(seconds=10))

        async def runtime_status() -> dict[str, object]:
            return {
                "authorized": True,
                "connected": True,
                "cooldowns": [
                    {"scope": "account", "retry_after_seconds": 30},
                    {"scope": "send:1", "retry_after_seconds": 15},
                ],
            }

        monkeypatch.setattr(env.backend, "status", runtime_status)
        policy_reads = 0
        original_policy = env.service._write_policy

        def counting_policy():
            nonlocal policy_reads
            policy_reads += 1
            return original_policy()

        monkeypatch.setattr(env.service, "_write_policy", counting_policy)
        status = await env.service.get_status()
        assert status["cooldowns"] == [
            {"scope": "account", "retry_after_seconds": 45},
            {"scope": "draft:1", "retry_after_seconds": 10},
            {"scope": "send:1", "retry_after_seconds": 15},
        ]
        assert policy_reads == 1


async def test_draft_previous_preserves_user_draft_across_server_updates_and_cooldown(tmp_path):
    async with outbound_fixture(tmp_path) as env:
        env.telegram.drafts["1"] = Draft(
            chat_id="1", text="Original user note", revision="user-1", exists=True
        )
        first = await env.service.update_draft("1", "Server v1", "user-1", confirm=approve)
        second = await env.service.update_draft("1", "Server v2", first.revision)
        assert second.owned and second.text == "Server v2"
        saved_previous = await env.store.previous_draft("101", "1")
        assert saved_previous is not None and saved_previous.text == "Original user note"

        await env.store.set_cooldown("101", "draft:1", env.clock.utc_now() + timedelta(seconds=30))
        with pytest.raises(ToolError, match="RATE_LIMITED"):
            await env.service.update_draft("1", "Server v3", second.revision)
        still_owned = await env.store.owned_draft("101", "1")
        still_previous = await env.store.previous_draft("101", "1")
        assert still_owned is not None and still_owned.text == "Server v2"
        assert still_previous is not None and still_previous.text == "Original user note"


async def test_file_listing_batches_provenance_checks_by_chat_and_enforces_deadline(
    tmp_path, monkeypatch
):
    from telegram_mcp.application import files as files_module
    from telegram_mcp.application.attachment_ports import AttachmentSource
    from telegram_mcp.domain.models import MessageRef

    async with outbound_fixture(tmp_path) as env:
        env.settings.allow_attachment_downloads = True
        now = env.clock.utc_now()
        local = await env.store.register("101", "local.txt", "text/plain", b"local", now)
        f1 = await env.store.register(
            "101", "a.txt", "text/plain", b"a", now, "1:10:document", "doc:10"
        )
        f2 = await env.store.register(
            "101", "b.txt", "text/plain", b"b", now, "1:11:document", "doc:11"
        )
        f3 = await env.store.register(
            "101", "c.txt", "text/plain", b"c", now, "2:20:document", "doc:20"
        )
        await env.store.register(
            "101", "stale.txt", "text/plain", b"s", now, "2:21:document", "doc:old"
        )
        batch_calls: list[tuple[str, list[tuple[MessageRef, str]]]] = []

        async def fake_prepare_batch(chat_id, items):
            batch_calls.append((chat_id, list(items)))
            return {
                f"{ref.key}:{kind}": AttachmentSource(
                    f"{ref.key}:{kind}",
                    ref,
                    kind,
                    f"doc:{ref.message_id}",
                    "file.txt",
                    "text/plain",
                    1,
                )
                for ref, kind in items
            }

        monkeypatch.setattr(env.backend, "prepare_attachments", fake_prepare_batch)
        env.backend.backend_calls.clear()
        listed = await env.service.list_files()
        assert [item.file_id for item in listed.files] == [
            f.file_id for f in sorted([local, f1, f2, f3], key=lambda item: item.file_id)
        ]
        assert env.backend.backend_calls.count("authorization") == 1
        assert "prepare_attachment" not in env.backend.backend_calls
        assert len(batch_calls) == 2

        env.settings.allow_attachment_downloads = False
        env.backend.backend_calls.clear()
        batch_calls.clear()
        assert (await env.service.list_files()).files == [local]
        assert batch_calls == []
        assert env.backend.backend_calls == []

        env.settings.allow_attachment_downloads = True

        async def slow_prepare(_chat_id, _items):
            await asyncio.Event().wait()

        monkeypatch.setattr(files_module, "LIST_FILES_TIMEOUT_SECONDS", 0.01)
        monkeypatch.setattr(env.backend, "prepare_attachments", slow_prepare)
        with pytest.raises(ToolError, match="CONNECTION_ERROR"):
            await env.service.list_files()


async def test_draft_locks_are_reclaimed_after_write(tmp_path):
    import gc

    async with outbound_fixture(tmp_path) as env:
        await env.service.create_draft("1", "Temporary lock check")
        gc.collect()
        assert len(env.service._drafts._locks) == 0


@pytest.mark.parametrize("per_entry", [False, True])
@pytest.mark.parametrize(
    "code", ["ATTACHMENT_PROTECTED", "AUTH_NOTIFICATION_FILTERED", "CONNECTION_ERROR"]
)
async def test_file_listing_omits_revoked_metadata_and_propagates_outages(
    tmp_path, monkeypatch, per_entry, code
):
    async with outbound_fixture(tmp_path) as env:
        env.settings.allow_attachment_downloads = True
        await env.store.register(
            "101", "file.txt", "text/plain", b"data", env.clock.utc_now(), "1:10:document", "id"
        )

        async def batch(chat, items):
            error = ToolError(code, "Unavailable")
            if per_entry:
                return {"1:10:document": error}
            raise error

        monkeypatch.setattr(env.backend, "prepare_attachments", batch)
        if code == "CONNECTION_ERROR":
            with pytest.raises(ToolError, match=code):
                await env.service.list_files()
        else:
            assert not (await env.service.list_files()).files
        assert not env.telegram.send_calls
