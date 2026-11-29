"""Scoped outbound use cases and their shared journal."""

from collections.abc import Callable
from datetime import datetime

from telegram_mcp.application.access import AccessFactory
from telegram_mcp.application.attachments import AttachmentService
from telegram_mcp.application.audit import AuditSink, observe
from telegram_mcp.application.callbacks import CallbackService
from telegram_mcp.application.drafts import DraftService
from telegram_mcp.application.files import FileService
from telegram_mcp.application.message_actions import MessageActions
from telegram_mcp.application.outbound_access import OutboundContext
from telegram_mcp.application.outbound_inspection import OutboundInspection
from telegram_mcp.application.outbound_journal import OperationJournal
from telegram_mcp.application.outbound_ports import (
    Confirm,
    OperationFilter,
    OutboundPort,
    OutboundStorePort,
)
from telegram_mcp.application.ports import (
    Backend,
    Clock,
    CursorPort,
)
from telegram_mcp.application.sending import SendService
from telegram_mcp.domain.message_actions import ActionPreview, ActionReceipt, Visibility
from telegram_mcp.domain.models import (
    ToolError,
)
from telegram_mcp.domain.outbound import (
    CallbackReceipt,
    Draft,
    DraftList,
    FileList,
    JournalState,
    OperationKind,
    OperationPage,
    RecipientResolution,
    RegisteredFile,
    SendReceipt,
    SendVerification,
    WritePolicy,
)


class OutboundService:
    """Outbound operations shared by the MCP facade and local operator commands."""

    def __init__(
        self,
        backend: Backend,
        access: AccessFactory,
        write_policy: Callable[[], WritePolicy],
        clock: Clock,
        cursors: CursorPort,
        attachments: AttachmentService,
        outbound_backend: OutboundPort | None,
        outbound_store: OutboundStorePort | None,
        audit: AuditSink | None = None,
    ) -> None:
        self._audit = audit
        self._write_policy = write_policy
        self._outbound_store = outbound_store
        self._outbound: OutboundContext | None = None
        if outbound_backend is not None and outbound_store is not None:
            self._outbound = OutboundContext(
                outbound_backend, outbound_store, access, backend, write_policy, clock
            )
            self._files = FileService(self._outbound, attachments)
            self._drafts = DraftService(self._outbound, cursors)
            self._journal = OperationJournal(self._outbound)
            self._actions = MessageActions(self._outbound, self._journal, backend)
            self._inspection = OutboundInspection(self._outbound, self._journal, backend, cursors)
            self._sending = SendService(self._outbound, self._files, self._journal, backend)
            self._callbacks = CallbackService(self._outbound, self._journal, backend)

    @property
    def writes_enabled(self) -> bool:
        return self._write_policy().enabled

    @property
    def outbound_policy(self) -> WritePolicy:
        return self._write_policy()

    async def preview_message_action(
        self, message_ref: str | None = None, source_operation_id: str | None = None
    ) -> ActionPreview:
        self._require_outbound()
        return await self._actions.preview(message_ref, source_operation_id)

    async def edit_message(
        self,
        text: str,
        expected_revision: str,
        idempotency_key: str,
        message_ref: str | None = None,
        source_operation_id: str | None = None,
        confirm: Confirm | None = None,
    ) -> ActionReceipt:
        self._require_outbound()
        return await observe(
            self._audit,
            "edit_message",
            self._actions.apply(
                "edit",
                expected_revision,
                idempotency_key,
                message_ref,
                source_operation_id,
                text,
                confirm,
            ),
            message_ref,
        )

    async def delete_message(
        self,
        visibility: Visibility,
        expected_revision: str,
        idempotency_key: str,
        message_ref: str | None = None,
        source_operation_id: str | None = None,
        confirm: Confirm | None = None,
    ) -> ActionReceipt:
        self._require_outbound()
        if visibility not in ("for_me", "for_everyone"):
            raise ToolError("INVALID_ARGUMENT", "Choose for_me or for_everyone explicitly.")
        return await observe(
            self._audit,
            "delete_message",
            self._actions.apply(
                "delete_for_me" if visibility == "for_me" else "delete_for_everyone",
                expected_revision,
                idempotency_key,
                message_ref,
                source_operation_id,
                None,
                confirm,
            ),
            message_ref,
        )

    def _require_outbound(self) -> None:
        if self._outbound is None:
            raise ToolError(
                "WRITES_DISABLED", "Outbound features are not available on this backend."
            )

    def _require_inspection(self, enabled: bool) -> None:
        self._require_outbound()
        if not enabled:
            raise ToolError("WRITES_DISABLED", "This outbound inspection capability is disabled.")

    async def register_file(
        self, attachment_id: str | None = None, path: str | None = None
    ) -> RegisteredFile:
        self._require_outbound()
        return await observe(
            self._audit, "register_file", self._files.register(attachment_id, path), None
        )

    async def list_files(self) -> FileList:
        self._require_outbound()
        return await self._files.list()

    async def get_draft(self, chat_ref: str) -> Draft:
        self._require_outbound()
        return await self._drafts.get(chat_ref)

    async def list_drafts(self, limit: int = 30, cursor: str | None = None) -> DraftList:
        self._require_outbound()
        return await self._drafts.list(limit, cursor)

    async def create_draft(self, chat_ref: str, text: str, file_id: str | None = None) -> Draft:
        self._require_outbound()
        return await observe(
            self._audit,
            "create_draft",
            self._drafts.write(chat_ref, text, file_id, None, None),
            chat_ref,
        )

    async def update_draft(
        self,
        chat_ref: str,
        text: str,
        expected_revision: str,
        file_id: str | None = None,
        confirm: Confirm | None = None,
    ) -> Draft:
        self._require_outbound()
        return await observe(
            self._audit,
            "update_draft",
            self._drafts.write(chat_ref, text, file_id, expected_revision, confirm),
            chat_ref,
        )

    async def restore_draft(
        self, chat_id: str, expected_revision: str | None, *, apply: bool
    ) -> dict[str, object]:
        self._require_outbound()
        return await observe(
            self._audit if apply else None,
            "restore_draft",
            self._drafts.restore(chat_id, expected_revision, apply=apply),
            chat_id,
        )

    async def send_message(
        self,
        chat_ref: str,
        text: str,
        idempotency_key: str,
        reply_to: str | None = None,
        confirm: Confirm | None = None,
    ) -> SendReceipt:
        self._require_outbound()
        return await observe(
            self._audit,
            "send_message",
            self._sending.send(chat_ref, text, idempotency_key, reply_to=reply_to, confirm=confirm),
            chat_ref,
        )

    async def send_file(
        self,
        chat_ref: str,
        file_id: str,
        caption: str,
        idempotency_key: str,
        reply_to: str | None = None,
        confirm: Confirm | None = None,
    ) -> SendReceipt:
        self._require_outbound()
        return await observe(
            self._audit,
            "send_file",
            self._sending.send(chat_ref, caption, idempotency_key, file_id, reply_to, confirm),
            chat_ref,
        )

    async def get_send_status(
        self, operation_id: str | None = None, idempotency_key: str | None = None
    ) -> SendReceipt | CallbackReceipt | ActionReceipt:
        self._require_inspection(self.outbound_policy.can_inspect_journal)
        return await self._journal.status(operation_id, idempotency_key)

    async def resolve_recipient(self, chat_ref: str) -> RecipientResolution:
        self._require_inspection(self.outbound_policy.sending_enabled)
        return await self._inspection.resolve(chat_ref)

    async def verify_sent_message(self, operation_id: str) -> SendVerification:
        self._require_inspection(self.outbound_policy.can_verify_sends)
        return await self._inspection.verify(operation_id)

    async def list_operations(
        self,
        chat_id: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        kind: OperationKind | None = None,
        status: JournalState | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> OperationPage:
        self._require_inspection(self.outbound_policy.can_inspect_journal)
        return await self._inspection.list(
            OperationFilter(chat_id, kind, status, date_from, date_to), limit, cursor
        )

    async def invoke_button(
        self,
        message_ref: str,
        button_id: str,
        expected_revision: str,
        idempotency_key: str,
        confirm: Confirm | None = None,
    ) -> CallbackReceipt:
        self._require_outbound()
        return await observe(
            self._audit,
            "invoke_button",
            self._callbacks.invoke(
                message_ref, button_id, expected_revision, idempotency_key, confirm
            ),
            message_ref,
        )
