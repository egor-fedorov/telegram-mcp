"""Collect only operation metadata while a write request crosses application layers."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass

from telegram_mcp.application.outbound_ports import ConfirmationPending
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.outbound import OutboundOperation
from telegram_mcp.domain.references import is_canonical_chat_id

AuditSink = Callable[[str, str, str | None, str | None, str | None], None]


@dataclass
class _Event:
    chat_id: str | None
    operation_id: str | None = None
    replay: bool = False


_event: ContextVar[_Event | None] = ContextVar("outbound_audit", default=None)


def journal_event(operation: OutboundOperation, *, replay: bool = False) -> None:
    event = _event.get()
    if event is not None:
        event.chat_id, event.operation_id = operation.chat_id, operation.operation_id
        event.replay = replay


async def observe[R](
    sink: AuditSink | None, action: str, result: Awaitable[R], selector: str | None = None
) -> R:
    if sink is None:
        return await result
    chat = (selector or "").split(":", 1)[0]
    event = _Event(chat if is_canonical_chat_id(chat) else None)
    token = _event.set(event)
    stage, code = "interrupted", None
    try:
        value = await result
        stage = "replay" if event.replay else getattr(value, "status", "completed")
        code = getattr(getattr(value, "error", None), "code", None)
        if event.chat_id is None:
            event.chat_id = getattr(value, "chat_id", None)
        return value
    except ConfirmationPending:
        stage = "awaiting_confirmation"
        raise
    except ToolError as exc:
        code = exc.code
        stage = "unknown" if code == "DRAFT_UNVERIFIED" else "failed"
        raise
    finally:
        _event.reset(token)
        try:
            await asyncio.to_thread(sink, action, stage, event.chat_id, event.operation_id, code)
        except Exception:
            # A log write must never turn a successful Telegram dispatch into a retry.
            logging.getLogger(__name__).warning("Could not write the local outbound audit event.")
