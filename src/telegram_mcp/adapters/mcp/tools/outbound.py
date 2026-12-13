"""Locally permitted drafts, immutable files, sends and bot callbacks."""

from datetime import datetime
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp_types import CallToolResult, ToolAnnotations
from pydantic.json_schema import SkipJsonSchema

from telegram_mcp.adapters import wire
from telegram_mcp.adapters.mcp.confirmation import ConfirmationRounds, supports_confirmation
from telegram_mcp.adapters.mcp.errors import Expose
from telegram_mcp.adapters.mcp.params import READONLY
from telegram_mcp.adapters.mcp.registration import enabled_tool
from telegram_mcp.adapters.tool_gate import ToolCallGate
from telegram_mcp.adapters.wire import outbound as dto
from telegram_mcp.application.service import Service
from telegram_mcp.domain.outbound import JournalState, OperationKind

WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)
LOCAL = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)


def register(
    server: MCPServer[None], service: Service, expose: Expose, gate: ToolCallGate, names: set[str]
) -> None:
    rounds = ConfirmationRounds()

    @enabled_tool(server, names, LOCAL)
    @expose
    async def register_file(
        attachment_id: str | None = None, path: str | None = None
    ) -> Annotated[CallToolResult, dto.RegisteredFile]:
        """Register immutable file bytes for permitted sends. Supply attachment_id XOR path.

        Local paths must be inside allowed_upload_directories. Telegram sources require
        download permission and are rechecked on reuse. Limits: 20 MiB/file, 100 MiB/32 files.
        Files persist until removed with the local files CLI; no automatic eviction.
        """
        return wire.encode(await service.register_file(attachment_id, path))

    @enabled_tool(server, names, READONLY)
    @expose
    async def list_files() -> Annotated[CallToolResult, dto.FileList]:
        """List this account's reusable files whose source is still accessible."""
        return wire.encode(await service.list_files())

    @enabled_tool(server, names, READONLY)
    @expose
    async def get_draft(chat_ref: str) -> Annotated[CallToolResult, dto.Draft]:
        """Read the native Telegram draft and revision for one allowed ordinary dialog."""
        return wire.encode(await service.get_draft(chat_ref))

    @enabled_tool(server, names, READONLY)
    @expose
    async def list_drafts(
        limit: int = 30, cursor: str | None = None
    ) -> Annotated[CallToolResult, dto.DraftList]:
        """List permitted drafts with read checks; all-chat writes scan only readable sources."""
        return wire.encode(await service.list_drafts(limit, cursor))

    @enabled_tool(server, names, WRITE)
    @expose
    async def create_draft(
        chat_ref: str, text: str, file_id: SkipJsonSchema[str | None] = None
    ) -> Annotated[CallToolResult, dto.Draft]:
        """Create a native text-only draft when empty.

        Changes Telegram state but does not send. Requires allow_drafts and read+write grants.
        On DRAFT_EXISTS or DRAFT_UNVERIFIED, call get_draft before any further changes.
        """
        return wire.encode(await service.create_draft(chat_ref, text, file_id))

    @enabled_tool(server, names, WRITE)
    @rounds.wrap
    @expose
    async def update_draft(
        chat_ref: str,
        text: str,
        expected_revision: str,
        ctx: Context[None, Any],
        file_id: SkipJsonSchema[str | None] = None,
    ) -> Annotated[CallToolResult, dto.Draft]:
        """Replace a draft at its expected revision; user overwrites follow local form policy.

        Server-owned unchanged drafts need no prompt. Telegram has no atomic compare-and-swap;
        a user edit during the save can still race. Only plain text is supported.
        On DRAFT_UNVERIFIED, call get_draft before any further changes.
        """
        return wire.encode(
            await service.update_draft(
                chat_ref, text, expected_revision, file_id, rounds.confirmation(ctx, gate)
            )
        )

    @enabled_tool(server, names, WRITE)
    @rounds.wrap
    @expose
    async def send_message(
        chat_ref: str,
        text: str,
        idempotency_key: str,
        ctx: Context[None, Any],
        reply_to: str | None = None,
    ) -> Annotated[CallToolResult, dto.SendReceipt]:
        """Send one plain-text message under local permission/form policies. No automatic previews.

        Use an ID, username or t.me chat link. One-off grants always require a client form.
        Other grants use require_send_message_confirmation. Keep the idempotency_key and exact
        arguments after a failure/unknown outcome; a new key may send twice. Maximum 4096 UTF-16
        units. No splitting, paid sends, scheduling or automatic draft clearing.
        """
        return wire.encode(
            await service.send_message(
                chat_ref, text, idempotency_key, reply_to, rounds.confirmation(ctx, gate)
            )
        )

    @enabled_tool(server, names, WRITE)
    @rounds.wrap
    @expose
    async def send_file(
        chat_ref: str,
        file_id: str,
        caption: str,
        idempotency_key: str,
        ctx: Context[None, Any],
        reply_to: str | None = None,
    ) -> Annotated[CallToolResult, dto.SendReceipt]:
        """Send one registered file plus plain caption under local permission/form policies.

        Requires allow_send_files and a recipient grant. Caption maximum 1024 UTF-16 units.
        Uses require_send_file_confirmation; one-off grants always require a client form.
        Reuse the same key and arguments to recover an uncertain send. No bulk sending.
        """
        return wire.encode(
            await service.send_file(
                chat_ref,
                file_id,
                caption,
                idempotency_key,
                reply_to,
                rounds.confirmation(ctx, gate),
            )
        )

    @enabled_tool(server, names, READONLY)
    @expose
    async def get_send_status(
        operation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> Annotated[CallToolResult, dto.SendReceipt | dto.CallbackReceipt | dto.ActionReceipt]:
        """Read this account's MCP receipt in result. Supply operation_id XOR idempotency_key.

        Never dispatches or retries. A receipt is not a fresh verification of the message.
        """
        # A union's schema requires a result envelope even for explicit CallToolResult output.
        return wire.encode({"result": await service.get_send_status(operation_id, idempotency_key)})

    @enabled_tool(server, names, READONLY)
    @expose
    async def resolve_recipient(
        chat_ref: str, ctx: Context[None, Any]
    ) -> Annotated[CallToolResult, dto.RecipientResolution]:
        """Resolve an exact recipient to ID/name/type and local send/form policies without history.

        Use the numeric ID for sending. This preview grants no access and does not guarantee
        Telegram will accept a send. No joining, bot starting or trial messages.
        """
        result = await service.resolve_recipient(chat_ref)
        result.confirmation_supported = supports_confirmation(ctx)
        return wire.encode(result)

    @enabled_tool(server, names, READONLY)
    @expose
    async def verify_sent_message(
        operation_id: str,
    ) -> Annotated[CallToolResult, dto.SendVerification]:
        """Re-read only the exact outgoing message from this account's MCP send receipt.

        Does not grant history, replies or downloads. Separates receipt from read-back and
        content comparison; attachment metadata matches never prove byte integrity.
        Unavailable does not prove deletion; unknown sends without a reference cannot be checked.
        """
        return wire.encode(await service.verify_sent_message(operation_id))

    @enabled_tool(server, names, READONLY)
    @expose
    async def list_operations(
        chat_id: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        kind: OperationKind | None = None,
        status: JournalState | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> Annotated[CallToolResult, dto.OperationPage]:
        """List this account's MCP journal, newest entries first. Manual Telegram sends are absent.

        Use numeric chat_id, timezone-aware creation dates [date_from, date_to), limit 1..100
        and unchanged filters for cursors. Legacy entries with unknown dates are excluded by
        date filters. Status is evaluated per page. Never dispatches or retries operations.
        """
        return wire.encode(
            await service.list_operations(chat_id, date_from, date_to, kind, status, limit, cursor)
        )

    @enabled_tool(server, names, WRITE)
    @rounds.wrap
    @expose
    async def invoke_button(
        message_ref: str,
        button_id: str,
        expected_revision: str,
        idempotency_key: str,
        ctx: Context[None, Any],
    ) -> Annotated[CallToolResult, dto.CallbackReceipt]:
        """Invoke one ordinary callback in a permitted private bot dialog under local form policy.

        Requires allow_bot_callbacks, read+write grants and the exact current message revision.
        Forms follow require_bot_callback_confirmation in the server's local configuration.
        No URL/auth/payment/WebApp/2FA/contact/location actions. Duplicate keys replay receipts;
        unknown callbacks are never retried. Observed same-peer message refs are bounded to
        five seconds/20 items, incomplete, and are not proof the callback caused them.
        """
        return wire.encode(
            await service.invoke_button(
                message_ref,
                button_id,
                expected_revision,
                idempotency_key,
                rounds.confirmation(ctx, gate),
            )
        )
