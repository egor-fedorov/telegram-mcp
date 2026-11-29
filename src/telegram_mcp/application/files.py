"""Immutable reusable files with fresh authorization of Telegram provenance."""

import asyncio
from collections.abc import Sequence

from telegram_mcp.application.attachment_ports import AttachmentKind, AttachmentSource
from telegram_mcp.application.attachments import AttachmentService, parse_attachment_id
from telegram_mcp.application.outbound_access import OutboundContext
from telegram_mcp.domain.models import MessageRef, ToolError
from telegram_mcp.domain.outbound import FileList, RegisteredFile

LIST_FILES_TIMEOUT_SECONDS = 30.0
_HIDDEN_FILE_ERRORS = frozenset(
    {
        "ACCESS_DENIED",
        "ATTACHMENT_UNAVAILABLE",
        "ATTACHMENT_PROTECTED",
        "AUTH_NOTIFICATION_FILTERED",
        "DOWNLOADS_DISABLED",
        "FILE_UNAVAILABLE",
    }
)


class FileService:
    def __init__(self, context: OutboundContext, attachments: AttachmentService):
        self.context = context
        self.attachments = attachments

    def _enabled(self) -> None:
        policy = self.context.policies()
        if not (policy.allow_drafts or policy.allow_send_files):
            raise ToolError(
                "WRITES_DISABLED", "Enable allow_drafts or allow_send_files to register files."
            )

    async def register(
        self, attachment_id: str | None = None, path: str | None = None
    ) -> RegisteredFile:
        self._enabled()
        if (attachment_id is None) == (path is None):
            raise ToolError("INVALID_ARGUMENT", "Supply exactly one of attachment_id and path.")
        account = await self.context.backend.account_id()
        if path is not None:
            return await self.context.store.import_local(
                account, path, self.context.clock.utc_now()
            )
        assert attachment_id is not None
        stored, data = await self.attachments.extraction_input(attachment_id)
        await self.attachments.revalidate(stored)
        self._enabled()
        return await self.context.store.register(
            account,
            stored.result.name,
            stored.result.mime_type,
            data,
            self.context.clock.utc_now(),
            attachment_id,
            stored.identity,
        )

    async def list(self) -> FileList:
        self._enabled()
        account = await self.context.backend.account_id()
        files = await self.context.store.files(account)
        telegram_files = [file for file in files if file.attachment_id is not None]
        if not telegram_files:
            return FileList(files=files)
        try:
            async with asyncio.timeout(LIST_FILES_TIMEOUT_SECONDS):
                verified = await self._verify_telegram_files(telegram_files)
        except TimeoutError:
            raise ToolError(
                "CONNECTION_ERROR",
                "Timed out verifying Telegram attachment provenance; retry list_files.",
            ) from None
        # Do not expose metadata from sources whose access has since been revoked.
        visible = [file for file in files if file.attachment_id is None or file.file_id in verified]
        return FileList(files=visible)

    async def _verify_telegram_files(self, files: Sequence[RegisteredFile]) -> set[str]:
        try:
            self.attachments.ensure_enabled()
            access = await self.context.access.load(explicit=True)
        except ToolError as exc:
            if exc.code in _HIDDEN_FILE_ERRORS:
                return set()
            raise
        by_chat: dict[str, list[tuple[RegisteredFile, MessageRef, AttachmentKind]]] = {}
        for file in files:
            assert file.attachment_id is not None
            try:
                ref, kind = parse_attachment_id(file.attachment_id)
            except ToolError as exc:
                if exc.code in _HIDDEN_FILE_ERRORS:
                    continue
                raise
            by_chat.setdefault(ref.chat_id, []).append((file, ref, kind))
        verified: set[str] = set()
        for chat_id, entries in by_chat.items():
            try:
                await access.allow_explicit(chat_id)
                outcomes = await self.attachments.backend.prepare_attachments(
                    chat_id, [(ref, kind) for _, ref, kind in entries]
                )
            except ToolError as exc:
                if exc.code in _HIDDEN_FILE_ERRORS:
                    continue
                raise
            for file, ref, kind in entries:
                outcome = outcomes.get(f"{ref.key}:{kind}")
                if isinstance(outcome, ToolError):
                    if outcome.code in _HIDDEN_FILE_ERRORS:
                        continue
                    raise outcome
                if isinstance(outcome, AttachmentSource) and (
                    outcome.identity == file.source_identity
                ):
                    verified.add(file.file_id)
        return verified

    async def read(self, account: str, file_id: str) -> tuple[RegisteredFile, bytes]:
        self._enabled()
        metadata, data = await self.context.store.file(account, file_id)
        await self._authorize(metadata)
        return metadata, data

    async def _authorize(self, file: RegisteredFile) -> None:
        if file.attachment_id is None:
            return
        self.attachments.ensure_enabled()
        ref, kind = parse_attachment_id(file.attachment_id)
        context = await self.context.access.load(explicit=True)
        await context.allow_explicit(ref.chat_id)
        source = await self.attachments.backend.prepare_attachment(ref, kind)
        if source.identity != file.source_identity:
            raise ToolError("FILE_UNAVAILABLE", "The original Telegram attachment has changed.")
