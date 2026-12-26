"""Persist intent before dispatch and never guess whether a remote write succeeded."""

import asyncio
import math
import secrets
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from datetime import timedelta
from typing import Literal

from telegram_mcp.application.audit import journal_event
from telegram_mcp.application.outbound_access import OutboundContext, require_confirmation
from telegram_mcp.application.outbound_ports import Confirm, ConfirmationPending
from telegram_mcp.domain.message_actions import ActionReceipt
from telegram_mcp.domain.models import MessageRef, ToolError
from telegram_mcp.domain.outbound import (
    CallbackReceipt,
    OperationKind,
    OutboundOperation,
    RecipientBinding,
    SendReceipt,
    check_key,
    request_digest,
    text_digest,
)

Receipt = SendReceipt | CallbackReceipt | ActionReceipt
Prepare = Callable[[OutboundOperation], Awaitable[tuple[bool, str]]]


class OperationJournal:
    def __init__(self, context: OutboundContext):
        self.context = context
        self._lock = asyncio.Lock()
        self._active: set[str] = set()

    async def lookup(
        self, operation_id: str | None = None, idempotency_key: str | None = None
    ) -> OutboundOperation:
        if (operation_id is None) == (idempotency_key is None):
            raise ToolError("INVALID_ARGUMENT", "Supply operation_id XOR idempotency_key.")
        if idempotency_key is not None:
            check_key(idempotency_key)
        account = await self.context.backend.account_id()
        if operation_id is not None:
            return await self.context.store.lookup_operation(account, operation_id)
        assert idempotency_key is not None  # noqa: S101
        operation = await self.context.store.operation(account, idempotency_key)
        if operation is None:
            raise ToolError("OPERATION_UNAVAILABLE", "Unknown operation for this account.")
        return operation

    async def status(
        self, operation_id: str | None = None, idempotency_key: str | None = None
    ) -> Receipt:
        return self.visible_receipt(await self.lookup(operation_id, idempotency_key))

    def visible_receipt(self, operation: OutboundOperation) -> Receipt:
        if (
            operation.receipt.status == "pending"
            and operation.dispatched
            and operation.operation_id not in self._active
        ):
            return operation.receipt.model_copy(update={"status": "unknown"})
        return operation.receipt

    @property
    def active_ids(self) -> tuple[str, ...]:
        return tuple(self._active)

    async def _save(self, operation: OutboundOperation) -> None:
        if operation.receipt.status in ("sent", "completed", "failed"):
            operation.payload = {}
        operation.updated_at = self.context.clock.utc_now()
        await self.context.store.save_operation(operation)

    async def callback_progress(
        self, operation: OutboundOperation, answer: CallbackReceipt | None
    ) -> None:
        """Commit the dispatch boundary and then the filtered reply before observation."""
        if answer is None:
            await self._check_account(operation)
            operation.dispatched = True
        else:
            operation.receipt = answer
        await self._save(operation)

    async def authorize(self, operation: OutboundOperation) -> None:
        capability = self.capability(operation.kind)
        if operation.recipient is not None:
            if operation.recipient.chat_id != operation.chat_id:
                raise ToolError("WRITE_ACCESS_DENIED", "Stored recipient identity is inconsistent.")
            await self.context.revalidate(operation.recipient, capability)
        else:
            await self.context.recipient(
                operation.chat_id, capability, bot=operation.kind == "callback", grant="allowlist"
            )

    async def cooldowns(self) -> list[dict[str, object]]:
        account = await self.context.backend.account_id()
        now = self.context.clock.utc_now()
        return [
            {"scope": scope, "retry_after_seconds": math.ceil((until - now).total_seconds())}
            for scope, until in (await self.context.store.cooldowns(account, now)).items()
        ]

    async def record_cooldown(self, account: str, error: ToolError) -> None:
        if error.code == "RATE_LIMITED" and error.retry_after:
            await self.context.store.set_cooldown(
                account,
                error.scope or "account",
                self.context.clock.utc_now() + timedelta(seconds=error.retry_after),
            )

    @staticmethod
    def capability(kind: str) -> str:
        return {
            "message": "allow_send_messages",
            "file": "allow_send_files",
            "callback": "allow_bot_callbacks",
        }[kind]

    @staticmethod
    def digest(kind: str, chat: str, identity: dict) -> str:
        return request_digest({"kind": kind, "chat": chat, "request": identity})

    async def replay(
        self, account: str, chat: str, kind: str, key: str, identity: dict
    ) -> Receipt | None:
        check_key(key)
        operation = await self.context.store.operation(account, key)
        if operation is None:
            return None
        receipt = self._replay(operation, self.digest(kind, chat, identity))
        journal_event(operation, replay=receipt is not None)
        return receipt

    def _replay(self, operation: OutboundOperation, digest: str) -> Receipt | None:
        if operation.request_hash != digest:
            raise ToolError(
                "IDEMPOTENCY_CONFLICT", "This idempotency_key belongs to a different request."
            )
        if (
            operation.receipt.status in ("sent", "completed", "failed")
            or operation.operation_id in self._active
        ):
            return operation.receipt
        if operation.kind in ("callback", "edit", "delete") and operation.dispatched:
            return operation.receipt.model_copy(update={"status": "unknown"})
        if (
            isinstance(operation.receipt, (SendReceipt, ActionReceipt))
            and operation.receipt.retry_at
        ):
            if operation.receipt.retry_at > self.context.clock.utc_now():
                return operation.receipt
        return None

    async def run(
        self,
        *,
        account: str,
        chat: str,
        kind: Literal["message", "file", "callback"],
        key: str,
        payload: dict,
        identity: dict,
        description: str | Callable[[OutboundOperation], str],
        confirm: Confirm | None,
        validate: Callable[[OutboundOperation], Awaitable[None]],
        dispatch: Callable[[OutboundOperation], Awaitable[Receipt]],
        recipient: RecipientBinding | None = None,
        reply_selector: str | None = None,
        reply_ref: MessageRef | None = None,
        before_dispatch: Callable[[OutboundOperation], Awaitable[None]] | None = None,
    ) -> Receipt:
        async def prepare(op: OutboundOperation) -> tuple[bool, str]:
            await self.authorize(op)
            await validate(op)
            prompt = description if isinstance(description, str) else description(op)
            return self._requires_confirmation(op), prompt

        operation_id = secrets.token_urlsafe(32)
        receipt = (
            CallbackReceipt(operation_id=operation_id, status="pending")
            if kind == "callback"
            else SendReceipt(
                operation_id=operation_id, status="pending", chat_id=chat, file=payload.get("file")
            )
        )
        operation = self._new(account, chat, kind, key, identity, receipt)
        operation.payload = payload
        operation.recipient = recipient
        operation.reply_selector, operation.reply_ref = reply_selector, reply_ref
        if kind in ("message", "file"):
            operation.expected_text_sha256 = text_digest(payload["text"])
        return await self._run(
            operation,
            prepare,
            confirm,
            dispatch,
            "callback" if kind == "callback" else "send",
            before_dispatch=before_dispatch,
        )

    def _new(
        self,
        account: str,
        chat: str,
        kind: OperationKind,
        key: str,
        identity: dict,
        receipt: Receipt,
    ) -> OutboundOperation:
        check_key(key)
        now = self.context.clock.utc_now()
        return OutboundOperation(
            operation_id=receipt.operation_id,
            account_id=account,
            chat_id=chat,
            kind=kind,
            idempotency_key=key,
            request_hash=self.digest(kind, chat, identity),
            receipt=receipt,
            random_id=secrets.randbits(63) or 1,
            created_at=now,
            updated_at=now,
        )

    async def run_action(
        self,
        account: str,
        key: str,
        identity: dict,
        receipt: ActionReceipt,
        prepare: Prepare,
        confirm: Confirm | None,
        dispatch: Callable[[OutboundOperation], Awaitable[ActionReceipt]],
        lock: asyncio.Lock,
    ) -> ActionReceipt:
        operation = self._new(
            account,
            receipt.message_ref.chat_id,
            "edit" if receipt.action == "edit" else "delete",
            key,
            identity,
            receipt,
        )
        result = await self._run(operation, prepare, confirm, dispatch, "message_action", lock)
        assert isinstance(result, ActionReceipt)  # noqa: S101
        return result

    async def _run(
        self,
        initial: OutboundOperation,
        prepare: Prepare,
        confirm: Confirm | None,
        dispatch: Callable[[OutboundOperation], Awaitable[Receipt]],
        scope: str,
        lock: asyncio.Lock | None = None,
        before_dispatch: Callable[[OutboundOperation], Awaitable[None]] | None = None,
    ) -> Receipt:
        async with self._lock:
            operation = await self.context.store.create_operation(initial)
            replay = self._replay(operation, initial.request_hash)
            journal_event(operation, replay=replay is not None)
            if replay is not None:
                return replay
            self._active.add(operation.operation_id)
        try:
            return await self._execute(
                operation, prepare, confirm, dispatch, scope, lock, before_dispatch
            )
        finally:
            self._active.discard(operation.operation_id)

    async def _check_account(self, operation: OutboundOperation) -> None:
        if await self.context.backend.account_id() != operation.account_id:
            raise ToolError("ACCOUNT_CHANGED", "Account changed while confirming this action.")

    async def _prepare_for_dispatch(
        self,
        operation: OutboundOperation,
        before_dispatch: Callable[[OutboundOperation], Awaitable[None]] | None,
    ) -> None:
        await self._check_account(operation)
        if before_dispatch is not None:
            await before_dispatch(operation)
            await self._check_account(operation)

    async def _execute(
        self,
        operation: OutboundOperation,
        prepare: Prepare,
        confirm: Confirm | None,
        dispatch: Callable[[OutboundOperation], Awaitable[Receipt]],
        scope: str,
        lock: asyncio.Lock | None,
        before_dispatch: Callable[[OutboundOperation], Awaitable[None]] | None = None,
    ) -> Receipt:
        was_dispatched = operation.dispatched
        try:
            scope = f"{scope}:{operation.chat_id}"
            await self.context.check_cooldown(operation.account_id, scope)
            required, description = await prepare(operation)
            if not operation.confirmed and required:
                await require_confirmation(
                    confirm, f"{description}\nOperation: {operation.operation_id}"
                )
                operation.confirmed = True
            operation.confirmation_source = "form" if operation.confirmed else "config"
            async with lock if lock is not None else nullcontext():
                await self.context.check_cooldown(operation.account_id, scope)
                required, _ = await prepare(operation)
                if not operation.confirmed and required:
                    raise ToolError(
                        "CONFIRMATION_REQUIRED", "Confirmation policy changed before dispatch."
                    )
                await self._prepare_for_dispatch(operation, before_dispatch)
                if operation.kind != "callback":
                    operation.dispatched = True
                if isinstance(operation.receipt, (SendReceipt, ActionReceipt)):
                    operation.receipt.error = None
                    operation.receipt.retry_at = None
                elif isinstance(operation.receipt, CallbackReceipt):
                    operation.receipt.error = None
                if operation.kind != "callback":
                    await self._save(operation)
                operation.receipt = await dispatch(operation)
        except ConfirmationPending:
            await self._save(operation)
            raise
        except ToolError as exc:
            self._failure(operation, exc, was_dispatched)
            await self.record_cooldown(operation.account_id, exc)
        except BaseException:
            self._failure(
                operation,
                ToolError(
                    "OPERATION_INTERRUPTED", "The operation was interrupted; inspect its status."
                ),
                was_dispatched,
            )
            await asyncio.shield(self._save(operation))
            raise
        await self._save(operation)
        return operation.receipt

    def _requires_confirmation(self, operation: OutboundOperation) -> bool:
        grant = operation.recipient.grant if operation.recipient else "allowlist"
        return self.context.policies().requires_confirmation(operation.kind, grant)

    def _failure(
        self, operation: OutboundOperation, error: ToolError, was_dispatched: bool
    ) -> None:
        if operation.receipt.status == "completed":
            return
        uncertain = operation.dispatched and error.code in (
            "CONNECTION_ERROR",
            "TELEGRAM_UNAVAILABLE",
            "OPERATION_INTERRUPTED",
            "SEND_UNCERTAIN",
            "CALLBACK_UNCERTAIN",
            "ACTION_UNCERTAIN",
        )
        deferrable = error.code == "RATE_LIMITED" or (
            not operation.dispatched and error.code in ("SERVER_BUSY", "CATALOG_LOADING")
        )
        if uncertain or was_dispatched:
            operation.receipt.status = "unknown"
        elif deferrable:
            operation.receipt.status = "pending"
            operation.dispatched = False
        else:
            operation.receipt.status = "failed"
        operation.receipt.error = error.issue(chat_id=operation.chat_id)
        if isinstance(operation.receipt, (SendReceipt, ActionReceipt)):
            operation.receipt.retry_at = (
                self.context.clock.utc_now() + timedelta(seconds=error.retry_after)
                if error.retry_after and operation.receipt.status != "failed"
                else None
            )
