"""Native text drafts with conservative handling of unsupported Telegram content."""

import hashlib
from typing import Any

from telethon import functions, types

from telegram_mcp.adapters.telegram.mapping import is_supported_forum, peer_id, utc
from telegram_mcp.adapters.telegram.metadata import normalize_entities
from telegram_mcp.adapters.telegram.runtime import TelegramRuntime
from telegram_mcp.domain.auth_notifications import authentication_notice_in
from telegram_mcp.domain.models import ToolError, message_auth_fragments
from telegram_mcp.domain.outbound import Draft, unverified_draft

DRAFT_BATCH_SIZE = 20


def normalize_draft(chat: str, raw: Any) -> Draft:
    if raw is None or isinstance(raw, types.DraftMessageEmpty):
        return Draft(chat_id=chat, revision=hashlib.sha256(b"empty").hexdigest())
    fragments = message_auth_fragments(
        text=getattr(raw, "message", None) or "",
        entities=normalize_entities(getattr(raw, "entities", None)),
    )
    if authentication_notice_in(fragments):
        raise ToolError(
            "AUTH_NOTIFICATION_FILTERED", "This draft contains an authentication notice."
        )
    # Hash every field, including reply targets and media references, not just visible text.
    revision = hashlib.sha256(bytes(raw)).hexdigest()
    supported = isinstance(raw, types.DraftMessage) and not any(
        getattr(raw, field, None)
        for field in ("media", "rich_message", "suggested_post", "effect", "entities", "reply_to")
    )
    return Draft(
        chat_id=chat,
        text=getattr(raw, "message", ""),
        has_media=getattr(raw, "media", None) is not None,
        media_identity=media_identity(getattr(raw, "media", None)),
        revision=revision,
        updated_at=utc(raw.date) if raw.date else None,
        exists=True,
        supported=supported,
    )


def media_identity(media: Any) -> str | None:
    if isinstance(media, types.InputMediaDocument):
        return f"document:{media.id.id}"
    if isinstance(media, types.InputMediaPhoto):
        return f"photo:{media.id.id}"
    return None


class DraftGateway:
    def __init__(self, runtime: TelegramRuntime):
        self.runtime = runtime

    async def get(self, chat: str) -> Draft:
        client = await self.runtime.ensure()
        peer = await self.runtime.call(client.get_input_entity(int(chat)))
        response = await self.runtime.call(
            client(
                functions.messages.GetPeerDialogsRequest(
                    peers=[types.InputDialogPeer(peer)],
                )
            )
        )
        raw = next(
            (
                dialog.draft
                for dialog in response.dialogs
                if isinstance(dialog, types.Dialog) and peer_id(dialog.peer) == chat
            ),
            None,
        )
        return normalize_draft(chat, raw)

    async def get_many(self, chat_ids: list[str]) -> dict[str, Draft | ToolError]:
        if not chat_ids:
            return {}
        client = await self.runtime.ensure()
        results: dict[str, Draft | ToolError] = {}
        resolved: list[tuple[str, Any]] = []
        for chat in dict.fromkeys(chat_ids):
            try:
                peer = await self.runtime.call(client.get_input_entity(int(chat)))
            except ToolError as exc:
                if exc.code in ("INVALID_REFERENCE", "ACCESS_DENIED"):
                    results[chat] = exc
                    continue
                raise
            resolved.append((chat, peer))
        for start in range(0, len(resolved), DRAFT_BATCH_SIZE):
            batch = resolved[start : start + DRAFT_BATCH_SIZE]
            response = await self.runtime.call(
                client(
                    functions.messages.GetPeerDialogsRequest(
                        peers=[types.InputDialogPeer(peer) for _, peer in batch],
                    )
                )
            )
            forums = {
                peer_id(entity)
                for entity in getattr(response, "chats", ())
                if is_supported_forum(entity)
            }
            drafts_by_chat = {
                peer_id(dialog.peer): dialog.draft
                for dialog in response.dialogs
                if isinstance(dialog, types.Dialog)
            }
            for chat, _ in batch:
                if chat in forums:
                    results[chat] = ToolError(
                        "WRITE_UNSUPPORTED", "Forum topic writes and drafts are not supported."
                    )
                    continue
                try:
                    results[chat] = normalize_draft(chat, drafts_by_chat.get(chat))
                except ToolError as exc:
                    results[chat] = exc
        return results

    async def save(self, chat: str, text: str) -> None:
        client = await self.runtime.ensure()
        peer = await self.runtime.call(client.get_input_entity(int(chat)))
        request = functions.messages.SaveDraftRequest(peer=peer, message=text, no_webpage=True)
        try:
            accepted = await self.runtime.write_call(client(request), scope=f"draft:{chat}")
        except ToolError as exc:
            if exc.code in ("CONNECTION_ERROR", "TELEGRAM_UNAVAILABLE"):
                raise unverified_draft("Telegram did not confirm the draft save.") from None
            raise
        if accepted is False:
            raise ToolError("DRAFT_REJECTED", "Telegram rejected the draft save.")
        if accepted is not True:
            raise unverified_draft("Telegram returned an unexpected draft save response.")
