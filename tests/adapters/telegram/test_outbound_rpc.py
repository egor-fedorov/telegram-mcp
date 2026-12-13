"""Public TL requests, exact random-id receipts, and no implicit mutation retries."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from telethon import TelegramClient, errors, functions, types

from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.telegram.callbacks import CallbackGateway
from telegram_mcp.adapters.telegram.drafts import DraftGateway, normalize_draft
from telegram_mcp.adapters.telegram.runtime import TelegramRuntime
from telegram_mcp.adapters.telegram.safe_client import SafeTelegramClient
from telegram_mcp.adapters.telegram.sending import SendGateway, send_receipt
from telegram_mcp.domain.models import Chat, MessageRef, ToolError
from telegram_mcp.domain.outbound import OutboundOperation, RegisteredFile, SendReceipt, SendRequest
from tests.support.fakes import BASE, FakeClock
from tests.support.outbound import outbound_fixture


def operation():
    return OutboundOperation(
        operation_id="one",
        account_id="101",
        idempotency_key="one",
        kind="message",
        request_hash="hash",
        chat_id="1",
        random_id=42,
        receipt=SendReceipt(operation_id="one", status="pending", chat_id="1"),
    )


def test_exact_random_id_receipt_does_not_use_text_or_time_matching():
    op = operation()
    raw = types.Message(id=7, peer_id=types.PeerUser(1), date=BASE, message="body", out=True)
    updates = types.Updates(
        updates=[types.UpdateMessageID(7, 42), types.UpdateNewMessage(raw, 1, 1)],
        users=[],
        chats=[],
        date=BASE,
        seq=0,
    )
    receipt = send_receipt(updates, op)
    assert receipt.message_ref is not None
    assert receipt.message_ref.key == "1:7" and receipt.sent_at == BASE
    updates.updates[0] = types.UpdateMessageID(7, 43)
    with pytest.raises(ToolError, match="SEND_UNCERTAIN"):
        send_receipt(updates, op)


async def test_send_request_has_stable_random_id_plain_text_and_no_paid_send():
    client = AsyncMock()
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    client.return_value = types.UpdateShortSentMessage(id=7, pts=1, pts_count=1, date=BASE)
    gateway = SendGateway(TelegramRuntime(Settings(), client=client))
    request = SendRequest(chat_ref="1", text="**Literal** <text>")
    receipt = await gateway.send(operation(), request, None)
    assert receipt.status == "sent"
    rpc = client.call_args.args[0]
    assert isinstance(rpc, functions.messages.SendMessageRequest)
    assert rpc.random_id == 42 and rpc.message == request.text and rpc.entities is None
    assert rpc.no_webpage and rpc.clear_draft is False and not rpc.allow_paid_floodskip
    assert rpc.allow_paid_stars == 0 and rpc.schedule_date is None


async def test_file_send_upload_keeps_file_and_caption():
    client = AsyncMock()
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    client.upload_file.return_value = types.InputFile(
        id=123, parts=1, name="cv.pdf", md5_checksum=""
    )
    document = types.Document(
        id=123,
        access_hash=456,
        file_reference=b"private",
        date=BASE,
        mime_type="application/pdf",
        size=2,
        dc_id=2,
        attributes=[],
    )
    client.side_effect = [
        types.MessageMediaDocument(document=document),
        types.UpdateShortSentMessage(id=7, pts=1, pts_count=1, date=BASE),
    ]
    gateway = SendGateway(TelegramRuntime(Settings(), client=client))
    file = RegisteredFile(
        file_id="file",
        name="cv.pdf",
        mime_type="application/pdf",
        size=2,
        sha256="0" * 64,
        created_at=BASE,
    )
    op = operation()
    op.kind = "file"
    op.payload = {"file": file.model_dump(mode="json")}
    request = SendRequest(chat_ref="1", text="My CV", file_id=file.file_id)
    assert (await gateway.send(op, request, b"CV")).status == "sent"
    rpc = client.call_args.args[0]
    assert isinstance(rpc, functions.messages.SendMediaRequest)
    assert rpc.message == "My CV" and isinstance(rpc.media, types.InputMediaDocument)
    assert rpc.media.id.id == 123 and rpc.random_id == op.random_id and not rpc.clear_draft


async def test_file_upload_uses_extended_timeout_and_reuses_uploaded_media(monkeypatch):
    wait_for = AsyncMock(wraps=asyncio.wait_for)
    monkeypatch.setattr("telegram_mcp.adapters.telegram.runtime.asyncio.wait_for", wait_for)
    client = AsyncMock()
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    client.upload_file.return_value = types.InputFile(
        id=123, parts=1, name="cv.pdf", md5_checksum=""
    )
    document = types.Document(
        id=123,
        access_hash=456,
        file_reference=b"private",
        date=BASE,
        mime_type="application/pdf",
        size=2,
        dc_id=2,
        attributes=[],
    )
    client.side_effect = [
        types.MessageMediaDocument(document=document),
        types.UpdateShortSentMessage(id=7, pts=1, pts_count=1, date=BASE),
    ]
    gateway = SendGateway(TelegramRuntime(Settings(), client=client))
    file = RegisteredFile(
        file_id="file",
        name="cv.pdf",
        mime_type="application/pdf",
        size=2,
        sha256="0" * 64,
        created_at=BASE,
    )
    uploaded = await gateway.upload_file("1", file, b"CV")
    op = operation()
    op.kind = "file"
    op.payload = {"file": file.model_dump(mode="json")}
    request = SendRequest(chat_ref="1", text="My CV", file_id=file.file_id)
    assert (await gateway.send(op, request, b"CV", uploaded)).status == "sent"
    assert client.upload_file.await_count == 1
    assert [call.args[1] for call in wait_for.await_args_list] == [20, 120, 20, 20, 20]


def test_draft_auth_filter_ignores_draft_date_metadata_and_blocks_real_notices():
    for text in ("Send the login link later", "Security code review notes", "Ссылка для входа"):
        draft = normalize_draft("1", types.DraftMessage(message=text, date=BASE))
        assert draft.exists and draft.text == text
    with pytest.raises(ToolError, match="AUTH_NOTIFICATION_FILTERED"):
        normalize_draft("1", types.DraftMessage(message="Your login code is 123456", date=BASE))
    with pytest.raises(ToolError, match="AUTH_NOTIFICATION_FILTERED"):
        normalize_draft(
            "1",
            types.DraftMessage(
                message="Sign in",
                date=BASE,
                entities=[
                    types.MessageEntityTextUrl(0, 7, "https://example.test/?login_token=abcdefghi")
                ],
            ),
        )


async def test_native_text_draft_never_uploads_media():
    client = AsyncMock(return_value=True)
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    gateway = DraftGateway(TelegramRuntime(Settings(), client=client))
    await gateway.save("1", "My draft")
    rpc = client.call_args.args[0]
    assert isinstance(rpc, functions.messages.SaveDraftRequest)
    assert rpc.message == "My draft" and rpc.no_webpage and rpc.media is None
    assert client.await_count == 1
    client.upload_file.assert_not_awaited()


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (False, "DRAFT_REJECTED"),
        (None, "DRAFT_UNVERIFIED"),
        (TimeoutError(), "DRAFT_UNVERIFIED"),
        (errors.ServerError(None, "INTERNAL", 500), "DRAFT_UNVERIFIED"),
        (errors.FloodWaitError(None, capture=15), "RATE_LIMITED"),
    ],
)
async def test_draft_requires_positive_acknowledgement_without_replaying(reply, code):
    client = AsyncMock(side_effect=[reply])
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    gateway = DraftGateway(TelegramRuntime(Settings(), client=client))
    with pytest.raises(ToolError, match=code) as caught:
        await gateway.save("1", "Private draft")
    client.assert_awaited_once()
    assert "Private draft" not in str(caught.value)
    if code == "DRAFT_UNVERIFIED":
        assert not caught.value.retryable and "get_draft" in caught.value.detail


async def test_draft_resolution_timeout_precedes_dispatch():
    client = AsyncMock()
    client.is_connected = Mock(return_value=True)
    client.get_input_entity.side_effect = TimeoutError
    gateway = DraftGateway(TelegramRuntime(Settings(), client=client))
    with pytest.raises(ToolError, match="CONNECTION_ERROR"):
        await gateway.save("1", "Draft")
    client.assert_not_awaited()


@pytest.mark.parametrize(
    "fields",
    [
        {"entities": [types.MessageEntityBold(0, 2)]},
        {"reply_to": types.InputReplyToMessage(reply_to_msg_id=12)},
    ],
)
async def test_manual_draft_structure_cannot_be_discarded(tmp_path, fields):
    draft = normalize_draft("1", types.DraftMessage(message="My draft", date=BASE, **fields))
    assert draft.exists and draft.text == "My draft" and not draft.supported
    async with outbound_fixture(tmp_path) as env:
        env.telegram.drafts["1"] = draft
        confirm = AsyncMock()
        with pytest.raises(ToolError, match="DRAFT_UNSUPPORTED"):
            await env.service.update_draft("1", "Replacement", draft.revision, confirm=confirm)
        confirm.assert_not_awaited()
        assert env.telegram.drafts["1"] == draft


def test_native_media_draft_is_readable_but_not_replaceable():
    media = types.InputMediaDocument(types.InputDocument(123, 456, b"private"))
    raw = types.DraftMessage(message="My CV", date=BASE, media=media)
    draft = normalize_draft("1", raw)
    assert draft.has_media and draft.media_identity == "document:123" and not draft.supported
    raw.media = types.InputMediaDocument(types.InputDocument(124, 456, b"private"))
    assert normalize_draft("1", raw).revision != draft.revision


@pytest.mark.parametrize("mutation", [False, True])
async def test_only_explicit_read_requests_retry_server_errors(monkeypatch, mutation):
    call = AsyncMock(side_effect=[errors.ServerError(None, "INTERNAL", 500), object()])
    sleep = AsyncMock()
    monkeypatch.setattr(TelegramClient, "__call__", call)
    monkeypatch.setattr("telegram_mcp.adapters.telegram.safe_client.asyncio.sleep", sleep)
    client = object.__new__(SafeTelegramClient)
    rpc = (
        functions.messages.SendMessageRequest(types.InputPeerSelf(), "Hello", random_id=42)
        if mutation
        else functions.updates.GetStateRequest()
    )
    if mutation:
        with pytest.raises(errors.ServerError):
            await client(rpc)
        assert call.await_count == 1 and sleep.await_count == 0
    else:
        await client(rpc)
        assert call.await_count == 2 and sleep.await_count == 1


async def test_slow_mode_is_scoped_and_callback_timeouts_are_uncertain():
    clock = FakeClock()
    runtime = TelegramRuntime(Settings(), clock=clock)

    async def slow():
        raise errors.SlowModeWaitError(None, capture=30)

    with pytest.raises(ToolError, match="RATE_LIMITED") as failure:
        await runtime.write_call(slow(), scope="send:1")
    assert failure.value.scope == "send:1"
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        runtime.require_write_ready("send:1")
    runtime.require_write_ready("send:2")

    async def bot_timeout():
        raise errors.BotResponseTimeoutError(None)

    with pytest.raises(ToolError, match="CALLBACK_UNCERTAIN"):
        await runtime.write_call(bot_timeout(), scope="callback:2")


@pytest.mark.parametrize(
    "kind",
    [
        types.InlineButtonTypeCallback(data=b"x", requires_password=True),
        types.InlineButtonTypeUrl(url="https://example.test"),
        types.InlineButtonTypeBuy(),
    ],
)
def test_callback_rejects_password_url_and_payment_buttons(kind):
    from telegram_mcp.adapters.telegram.buttons import button_id

    button = types.KeyboardInlineButton("Action", kind)
    raw = types.Message(
        id=1,
        peer_id=types.PeerUser(2),
        date=BASE,
        message="text",
        reply_markup=types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([button])]),
    )
    with pytest.raises(ToolError, match="BUTTON_UNSUPPORTED"):
        CallbackGateway._payload(raw, button_id(button, 0, 0))


@pytest.mark.parametrize("bot_times_out", [False, True])
async def test_callback_observation_is_bounded_to_same_peer_and_handler_is_removed(
    monkeypatch, bot_times_out
):
    client = AsyncMock()
    client.is_connected = Mock(return_value=True)
    client.add_event_handler = Mock()
    client.remove_event_handler = Mock()
    client.get_input_entity.return_value = types.InputPeerUser(2, 42)
    button = types.KeyboardInlineButton("Details", types.InlineButtonTypeCallback(data=b"private"))
    raw = types.Message(
        id=7,
        peer_id=types.PeerUser(2),
        date=BASE,
        message="Vacancy",
        reply_markup=types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([button])]),
    )
    client.get_messages.return_value = raw
    chats = Mock()
    chats.resolve_chat = AsyncMock(return_value=Chat(id="2", title="Bot", type="bot"))
    gateway = CallbackGateway(TelegramRuntime(Settings(), client=client), chats)
    ref = MessageRef(chat_id="2", message_id=7)
    message = await gateway.message(ref)
    assert message.reply_markup is not None and message.revision

    async def invoke(rpc):
        assert isinstance(rpc, functions.messages.GetBotCallbackAnswerRequest)
        assert rpc.msg_id == 7 and rpc.data == b"private"
        if bot_times_out:
            raise errors.BotResponseTimeoutError(rpc)
        observe = client.add_event_handler.call_args.args[0]
        for mid in range(1, 30):
            candidate = types.Message(
                id=mid,
                peer_id=types.PeerUser(3 if mid == 1 else 2),
                date=BASE,
                message="Your login code: 123456" if mid == 2 else "Reply",
            )
            await observe(types.UpdateNewMessage(candidate, 1, 1))
        return types.messages.BotCallbackAnswer(cache_time=0, message="Done")

    client.side_effect = invoke
    monkeypatch.setattr("telegram_mcp.adapters.telegram.callbacks.asyncio.sleep", AsyncMock())
    if bot_times_out:
        with pytest.raises(ToolError, match="CALLBACK_UNCERTAIN"):
            await gateway.invoke(
                operation(), ref, message.reply_markup.rows[0][0].button_id, message.revision
            )
    else:
        result = await gateway.invoke(
            operation(), ref, message.reply_markup.rows[0][0].button_id, message.revision
        )
        assert result.status == "completed" and not result.observation_complete
        assert [ref.key for ref in result.observed_message_refs] == [
            f"2:{mid}" for mid in range(3, 23)
        ]
    client.assert_awaited_once()
    client.remove_event_handler.assert_called_once_with(client.add_event_handler.call_args.args[0])


async def test_draft_gateway_get_many_batches_by_20_and_excludes_forums():
    from types import SimpleNamespace

    from telethon import utils

    forum_channel = types.Channel(
        id=99,
        title="Forum",
        photo=types.ChatPhotoEmpty(),
        date=BASE,
        access_hash=9,
        megagroup=True,
        forum=True,
    )
    forum_id = str(utils.get_peer_id(forum_channel))
    chat_ids = [str(index) for index in range(1, 24)] + [forum_id, "24"]

    client = AsyncMock()
    client.is_connected = Mock(return_value=True)

    async def input_entity(cid: int):
        if cid == int(forum_id):
            return types.InputPeerChannel(99, 9)
        return types.InputPeerUser(cid, cid * 10)

    client.get_input_entity.side_effect = input_entity
    batch_sizes: list[int] = []

    def respond(request):
        assert isinstance(request, functions.messages.GetPeerDialogsRequest)
        batch_sizes.append(len(request.peers))
        dialogs = []
        chats = []
        for item in request.peers:
            peer = item.peer
            if isinstance(peer, types.InputPeerChannel):
                chats.append(forum_channel)
                dialogs.append(
                    types.Dialog(
                        peer=types.PeerChannel(99),
                        top_message=1,
                        read_inbox_max_id=0,
                        read_outbox_max_id=0,
                        unread_count=0,
                        unread_mentions_count=0,
                        unread_reactions_count=0,
                        unread_poll_votes_count=0,
                        notify_settings=types.PeerNotifySettings(),
                        draft=types.DraftMessage(message="Forum draft", date=BASE),
                    )
                )
            else:
                text = "Your login code: 123456" if peer.user_id == 24 else f"Draft {peer.user_id}"
                dialogs.append(
                    types.Dialog(
                        peer=types.PeerUser(peer.user_id),
                        top_message=1,
                        read_inbox_max_id=0,
                        read_outbox_max_id=0,
                        unread_count=0,
                        unread_mentions_count=0,
                        unread_reactions_count=0,
                        unread_poll_votes_count=0,
                        notify_settings=types.PeerNotifySettings(),
                        draft=types.DraftMessage(message=text, date=BASE),
                    )
                )
        return SimpleNamespace(dialogs=dialogs, chats=chats, users=[])

    client.side_effect = respond
    gateway = DraftGateway(TelegramRuntime(Settings(), client=client))
    results = await gateway.get_many(chat_ids)
    assert batch_sizes == [20, 5]
    forum_outcome = results[forum_id]
    assert isinstance(forum_outcome, ToolError) and forum_outcome.code == "WRITE_UNSUPPORTED"
    auth_outcome = results["24"]
    assert isinstance(auth_outcome, ToolError) and auth_outcome.code == "AUTH_NOTIFICATION_FILTERED"
    for index in range(1, 24):
        item = results[str(index)]
        assert not isinstance(item, ToolError) and item.text == f"Draft {index}"
