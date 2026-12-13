"""Optimistic native draft updates without holding locks during user confirmation."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from weakref import WeakValueDictionary

from telegram_mcp.application.common import fingerprint
from telegram_mcp.application.outbound_access import OutboundContext, require_confirmation
from telegram_mcp.application.outbound_ports import Confirm
from telegram_mcp.application.ports import CursorPort
from telegram_mcp.domain.auth_notifications import authentication_notice
from telegram_mcp.domain.models import Issue, ToolError
from telegram_mcp.domain.outbound import Draft, DraftList, check_text, unverified_draft
from telegram_mcp.domain.policy import SERVICE_NOTIFICATIONS_ID
from telegram_mcp.domain.references import is_canonical_chat_id


def _check_draft_text(text: str) -> None:
    check_text(text)
    if authentication_notice(text):
        raise ToolError(
            "AUTH_NOTIFICATION_FILTERED", "This draft contains an authentication notice."
        )


@dataclass(frozen=True)
class DraftCursor:
    offset: int


class DraftService:
    def __init__(self, context: OutboundContext, cursors: CursorPort):
        self.context = context
        self.cursors = cursors
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def _chat_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    async def get(self, chat_ref: str) -> Draft:
        chat = await self.context.recipient(chat_ref, "allow_drafts")
        account = await self.context.backend.account_id()
        return await self._get(account, chat.id)

    async def _get(self, account: str, chat: str) -> Draft:
        current = await self.context.backend.draft(chat)
        owned = await self.context.store.owned_draft(account, chat)
        return self._apply_ownership(current, owned)

    @staticmethod
    def _apply_ownership(current: Draft, owned: Draft | None) -> Draft:
        current.owned = owned is not None and owned.owned and current.revision == owned.revision
        if current.owned and owned is not None:
            current.file = owned.file
        return current

    async def list(self, limit: int = 30, cursor: str | None = None) -> DraftList:
        self.context.enabled("allow_drafts")
        if not 1 <= limit <= 100:
            raise ToolError("INVALID_ARGUMENT", "limit must be between 1 and 100.")
        policy = self.context.policies()
        if policy.allow_all_write_chats:
            access = await self.context.access.load()
            ids = sorted(access.allowed)
        else:
            access = await self.context.access.load(explicit=True)
            ids = sorted(set(policy.allowed_write_chat_ids))
        account = await self.context.backend.account_id()
        fp = fingerprint([account, ids])
        offset = 0
        if cursor is not None:
            state = self.cursors.get(cursor, "drafts", fp)
            if not isinstance(state, DraftCursor):
                raise ToolError("INVALID_CURSOR", "Wrong cursor type.")
            offset = state.offset
        page_ids = ids[offset : offset + limit]
        next_offset = offset + limit
        next_cursor = (
            self.cursors.put("drafts", fp, DraftCursor(next_offset))
            if next_offset < len(ids)
            else None
        )
        catalog_chats = {chat.id: chat for chat in access.chats}
        issues_by_id: dict[str, Issue] = {}
        eligible: list[str] = []
        for chat_id in page_ids:
            if not is_canonical_chat_id(chat_id) or chat_id == SERVICE_NOTIFICATIONS_ID:
                issues_by_id[chat_id] = ToolError(
                    "ACCESS_DENIED", "Telegram service notifications are inaccessible."
                ).issue(chat_id=chat_id)
                continue
            try:
                access.require_access(chat_id)
            except ToolError as exc:
                issues_by_id[chat_id] = exc.issue(chat_id=chat_id)
                continue
            chat = catalog_chats.get(chat_id)
            if chat is not None and chat.is_forum:
                issues_by_id[chat_id] = ToolError(
                    "WRITE_UNSUPPORTED", "Forum topic writes and drafts are not supported."
                ).issue(chat_id=chat_id)
                continue
            eligible.append(chat_id)
        fetched: dict[str, Draft | ToolError] = {}
        owned_map: dict[str, Draft] = {}
        if eligible:
            fetched = await self.context.backend.get_drafts(eligible)
            owned_map = await self.context.store.owned_drafts(account, eligible)
        result = DraftList(drafts=[], next_cursor=next_cursor)
        for chat_id in page_ids:
            if chat_id in issues_by_id:
                result.issues.append(issues_by_id[chat_id])
                continue
            outcome = fetched.get(chat_id)
            if isinstance(outcome, ToolError):
                result.issues.append(outcome.issue(chat_id=chat_id))
            elif outcome is not None:
                result.drafts.append(self._apply_ownership(outcome, owned_map.get(chat_id)))
        return result

    async def write(
        self,
        chat_ref: str,
        text: str,
        file_id: str | None,
        revision: str | None,
        confirm: Confirm | None,
    ) -> Draft:
        self.context.enabled("allow_drafts")
        if file_id is not None:
            raise ToolError(
                "DRAFT_ATTACHMENT_UNSUPPORTED",
                "Native file drafts are not supported. Keep the registered file_id for "
                "a separately confirmed send_file call, or create a text-only draft.",
            )
        if text or revision is None:
            _check_draft_text(text)
        chat = await self.context.recipient(chat_ref, "allow_drafts")
        account = await self.context.backend.account_id()
        current = await self._get(account, chat.id)
        await self.context.check_cooldown(account, f"draft:{chat.id}")
        self._check(current, revision)
        overwrite = revision is not None and current.exists and not current.owned
        approved = False
        if overwrite and self.context.policies().require_draft_overwrite_confirmation:
            await require_confirmation(
                confirm,
                f"Replace your Telegram draft in {chat.title} ({chat.id})?\n"
                f"Account: {account}; current revision: {current.revision}\n"
                f"New text:\n{text}",
            )
            approved = True
        lock = self._chat_lock(chat.id)
        async with lock:
            await self.context.recipient(chat.id, "allow_drafts")
            if await self.context.backend.account_id() != account:
                raise ToolError("ACCOUNT_CHANGED", "Account changed while preparing the draft.")
            latest = await self._get(account, chat.id)
            if latest.revision != current.revision:
                raise ToolError(
                    "DRAFT_CONFLICT", "The draft changed; read it again before replacing it."
                )
            if (
                overwrite
                and not approved
                and self.context.policies().require_draft_overwrite_confirmation
            ):
                raise ToolError(
                    "CONFIRMATION_REQUIRED", "Confirmation policy changed before saving."
                )
            await self.context.check_cooldown(account, f"draft:{chat.id}")
            previous = await self._previous_snapshot(account, latest)
            return await self._save(account, latest, previous, text, owned=True)

    async def restore(
        self, chat_id: str, expected_revision: str | None, *, apply: bool
    ) -> dict[str, object]:
        if not is_canonical_chat_id(chat_id):
            raise ToolError("INVALID_ARGUMENT", "Use a canonical numeric chat ID.")
        chat = await self.context.recipient(chat_id, "allow_drafts")
        account = await self.context.backend.account_id()
        async with self._chat_lock(chat.id):
            current = await self._get(account, chat.id)
            previous = await self.context.store.previous_draft(account, chat.id)
            if previous is None or previous.chat_id != chat.id:
                raise ToolError(
                    "DRAFT_UNAVAILABLE", "No saved previous draft for this account and chat."
                )
            if (
                not previous.supported
                or previous.has_media
                or previous.media_identity is not None
                or previous.file
                or (previous.exists and "supported" not in previous.model_fields_set)
            ):
                raise ToolError(
                    "DRAFT_UNSUPPORTED", "Only a previous plain-text draft can be restored."
                )
            if previous.text:
                _check_draft_text(previous.text)
            result = {
                "applied": False,
                "current": current.model_dump(mode="json"),
                "previous": previous.model_dump(mode="json"),
            }
            if not apply:
                return result
            if not expected_revision or not current.owned:
                raise ToolError(
                    "DRAFT_CONFLICT", "Restore requires the unchanged MCP-owned replacement."
                )
            self._check(current, expected_revision)
            await self.context.recipient(chat.id, "allow_drafts")
            if await self.context.backend.account_id() != account:
                raise ToolError("ACCOUNT_CHANGED", "Account changed before restoring the draft.")
            await self.context.check_cooldown(account, f"draft:{chat.id}")
            latest = await self._get(account, chat.id)
            self._check(latest, expected_revision)
            if not latest.owned:
                raise ToolError("DRAFT_CONFLICT", "The replacement is no longer MCP-owned.")
            observed = await self._save(
                account, latest, previous, previous.text, owned=previous.owned
            )
            return {"applied": True, "restored": observed.model_dump(mode="json")}

    async def _save(
        self, account: str, latest: Draft, previous: Draft, text: str, *, owned: bool
    ) -> Draft:
        # Retain the previous snapshot before dispatch, but do not claim ownership yet.
        await self.context.store.save_draft(account, latest, previous)
        try:
            await self.context.backend.save_draft(latest.chat_id, text)
        except ToolError as exc:
            await self._record_wait(account, exc)
            raise

        # A failed verification must never turn an accepted write into a retryable error.
        try:
            observed = await self.context.backend.draft(latest.chat_id)
        except (ToolError, OSError) as exc:
            delay = None
            if isinstance(exc, ToolError):
                delay = exc.retry_after
                # A local cooldown failure must not mask the accepted write either.
                with suppress(ToolError):
                    await self._record_wait(account, exc)
            raise unverified_draft(
                "Telegram accepted the draft save, but the draft could not be read back.",
                delay,
            ) from None
        if observed.text != text or observed.has_media or not observed.supported:
            raise ToolError(
                "DRAFT_CONFLICT",
                "The observed draft differs from the requested draft. Read it again.",
            )
        observed = observed.model_copy(update={"owned": owned})
        try:
            await self.context.store.save_draft(account, observed, previous)
        except (ToolError, OSError):
            raise unverified_draft(
                "Telegram saved the draft, but the verified revision could not be stored locally."
            ) from None
        return observed

    async def _record_wait(self, account: str, exc: ToolError) -> None:
        if exc.code == "RATE_LIMITED" and exc.retry_after:
            await self.context.store.set_cooldown(
                account,
                exc.scope or "account",
                self.context.clock.utc_now() + timedelta(seconds=exc.retry_after),
            )

    async def _previous_snapshot(self, account: str, latest: Draft) -> Draft:
        if not latest.owned:
            return latest
        stored = await self.context.store.previous_draft(account, latest.chat_id)
        if stored is not None and stored.exists and not stored.owned:
            return stored
        return latest

    @staticmethod
    def _check(current: Draft, revision: str | None) -> None:
        if not current.supported:
            raise ToolError("DRAFT_UNSUPPORTED", "This native draft uses unsupported rich content.")
        if revision is None and current.exists:
            raise ToolError(
                "DRAFT_EXISTS", "A draft already exists; use update_draft with its revision."
            )
        if revision is not None and revision != current.revision:
            raise ToolError(
                "DRAFT_CONFLICT", "The draft changed; read it again before replacing it."
            )
