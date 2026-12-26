"""Compose Telegram connectivity, granted capabilities and execution limits."""

from telegram_mcp.application.attachment_ports import (
    DOWNLOAD_TTL_SECONDS,
    MAX_ATTACHMENT_BYTES,
    MAX_DOWNLOAD_BYTES,
    MAX_DOWNLOAD_FILES,
)
from telegram_mcp.domain.outbound import WritePolicy
from telegram_mcp.domain.policy import ReadPolicy


def _merge_cooldowns(*groups: object) -> list[dict[str, object]]:
    merged: dict[str, int] = {}
    for group in groups:
        if not isinstance(group, list):
            continue
        for entry in group:
            if not isinstance(entry, dict):
                continue
            scope = entry.get("scope")
            retry = entry.get("retry_after_seconds")
            if isinstance(scope, str) and type(retry) is int and retry > 0:
                merged[scope] = max(merged.get(scope, 0), retry)
    return [
        {"scope": scope, "retry_after_seconds": retry} for scope, retry in sorted(merged.items())
    ]


def policy_status(
    status: dict[str, object],
    policy: ReadPolicy,
    writes: WritePolicy,
    extraction_available: bool,
    archive_enabled: bool,
    cursor_ttl: int,
    stored: list[dict[str, object]],
    journal: dict[str, object],
    *,
    compact: bool,
) -> dict[str, object]:
    cooldowns = _merge_cooldowns(status.get("cooldowns", []), stored)
    lists = {
        "allowed_chat_ids": policy.allowed_chat_ids,
        "allowed_folder_ids": policy.allowed_folder_ids,
        "allowed_write_chat_ids": writes.allowed_write_chat_ids,
    }
    selection: dict[str, object] = {}
    for key, ids in lists.items():
        selection[key] = list(ids[:10] if compact else ids)
        if compact:
            selection[key + "_count"] = len(ids)
            selection[key + "_truncated"] = len(ids) > 10
    return {
        **status,
        **selection,
        "journal": journal,
        "mode": "read_write" if writes.enabled else "read_only",
        "allow_outbound_inspection": writes.allow_outbound_inspection,
        "allow_drafts": writes.allow_drafts,
        "allow_send_messages": writes.allow_send_messages,
        "allow_send_files": writes.allow_send_files,
        "allow_bot_callbacks": writes.allow_bot_callbacks,
        "allow_all_write_chats": writes.allow_all_write_chats,
        "allow_one_off_sends": writes.allow_one_off_sends,
        "require_send_message_confirmation": writes.require_send_message_confirmation,
        "require_send_file_confirmation": writes.require_send_file_confirmation,
        "require_bot_callback_confirmation": writes.require_bot_callback_confirmation,
        "require_draft_overwrite_confirmation": writes.require_draft_overwrite_confirmation,
        "confirmation_required": writes.confirmation_required,
        "message_actions_enabled": bool(writes.message_actions.rules),
        "message_action_confirmation": writes.message_actions.confirmation,
        "confirmation_supported": None,
        "cooldowns": cooldowns,
        "allow_all_chats": policy.allow_all_chats,
        "allow_public_channel_reads": policy.allow_public_channel_reads,
        "allow_public_channel_discovery": policy.allow_public_channel_discovery,
        "allow_attachment_downloads": policy.allow_attachment_downloads,
        "text_extraction_available": extraction_available,
        "text_extraction_formats": ["pdf", "docx"] if extraction_available else [],
        "archive_enabled": archive_enabled,
        "attachment_max_bytes": MAX_ATTACHMENT_BYTES,
        "download_ttl_seconds": DOWNLOAD_TTL_SECONDS,
        "download_max_bytes": MAX_DOWNLOAD_BYTES,
        "download_max_files": MAX_DOWNLOAD_FILES,
        "cursor_ttl_seconds": cursor_ttl,
    }
