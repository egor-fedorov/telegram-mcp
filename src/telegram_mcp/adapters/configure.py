"""Interactive, reviewable changes to local configuration sections."""

import asyncio
import json
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from telegram_mcp.adapters.config import Settings, save_settings, validate_settings
from telegram_mcp.application.ports import Backend
from telegram_mcp.domain.models import ToolError

SECTIONS = {
    "access": (
        "allowed_folder_ids",
        "allowed_chat_ids",
        "allow_public_channel_reads",
        "allow_public_channel_discovery",
        "allow_all_chats",
        "allow_attachment_downloads",
    ),
    "storage": ("timezone", "archive_directory", "allowed_upload_directories"),
    "outbound": (
        "allow_drafts",
        "allow_send_messages",
        "allow_send_files",
        "allow_bot_callbacks",
        "allowed_write_chat_ids",
        "allow_all_write_chats",
        "allow_one_off_sends",
        "require_send_message_confirmation",
        "require_send_file_confirmation",
        "require_bot_callback_confirmation",
        "require_draft_overwrite_confirmation",
        "allow_outbound_inspection",
        "outbound_audit",
    ),
    "message_actions": ("message_actions",),
    "logging": ("log_level", "http_access_log"),
}


async def prompt_boolean(prompt: str, current: bool) -> bool:
    while True:
        value = (
            (await asyncio.to_thread(input, f"{prompt} [y/n, Enter keeps {current}]: "))
            .strip()
            .lower()
        )
        if not value:
            return current
        if value in {"y", "yes", "n", "no"}:
            return value in {"y", "yes"}
        print("Enter y or n, or press Enter to keep the current setting.")


def _ids(key: str, value: str) -> list[int] | list[str]:
    if value == "[]":
        return []
    parts = [item.strip() for item in value.split(",")]
    if key == "allowed_folder_ids":
        try:
            return [int(item) for item in parts]
        except ValueError:
            raise ToolError(
                "INVALID_ARGUMENT", f"{key}: enter comma-separated integer IDs."
            ) from None
    return parts


async def _edit(settings: Settings, key: str) -> None:
    current = getattr(settings, key)
    if isinstance(current, bool):
        setattr(settings, key, await prompt_boolean(key, current))
        return
    hint = "Enter keeps current"
    if key == "message_actions":
        hint += ', enter a TOML inline table, e.g. { confirmation = "always", rules = [] }'
    elif key.endswith("_ids"):
        hint += ", comma-separated IDs or [] to clear"
    elif key == "allowed_upload_directories":
        hint += ", TOML array of quoted paths, [] to clear"
    elif key == "archive_directory":
        hint += ", - clears the path"
    raw = (await asyncio.to_thread(input, f"{key} ({hint}): ")).strip()
    if not raw:
        return
    if key.endswith("_ids"):
        setattr(settings, key, _ids(key, raw))
    elif key in ("message_actions", "allowed_upload_directories"):
        try:
            value = tomllib.loads("value = " + raw)
            if value.keys() != {"value"}:
                raise ValueError
            if key == "message_actions":
                value["value"] = type(settings.message_actions).model_validate(
                    settings.message_actions.model_dump() | value["value"]
                )
            setattr(settings, key, value["value"])
        except (TypeError, ValueError):
            raise ToolError(
                "INVALID_ARGUMENT", f"{key}: enter a valid TOML value for this setting."
            ) from None
    elif key == "archive_directory":
        settings.archive_directory = None if raw == "-" else Path(raw)
    else:
        setattr(settings, key, raw)


async def configure(
    settings: Settings,
    path: Path,
    backend_factory: Callable[[Settings], Backend],
    section: str = "access",
) -> None:
    if not sys.stdin.isatty():
        raise ToolError(
            "INTERACTIVE_CONFIGURATION_REQUIRED", "Run configure in an interactive terminal."
        )
    updated = settings.model_copy(deep=True)
    fields = SECTIONS[section]
    folders = None
    if section == "access":
        backend = backend_factory(settings)
        try:
            folders = await backend.folder_names()
        finally:
            await backend.close()
        for folder in folders:
            print(f"{folder.id}: {folder.title}")
    for key in fields:
        await _edit(updated, key)
        if (
            key == "allowed_folder_ids"
            and updated.allowed_folder_ids != settings.allowed_folder_ids
        ):
            if folders is not None and set(updated.allowed_folder_ids) - {f.id for f in folders}:
                raise ToolError("FOLDER_NOT_FOUND", "A selected folder does not exist.")
        if key == "allowed_chat_ids":
            validate_settings(updated, "Configuration input")
    updated = validate_settings(updated, "Configuration input")
    before, after = (
        obj.model_dump(mode="json", include=set(fields)) for obj in (settings, updated)
    )
    changes = {
        key: {"from": before[key], "to": after[key]} for key in fields if before[key] != after[key]
    }
    if changes:
        print(json.dumps(changes, indent=2, ensure_ascii=False))
        if not await prompt_boolean("Save these settings locally?", False):
            return
    if changes or not await asyncio.to_thread(path.exists):
        await asyncio.to_thread(save_settings, updated, path)
    print(f"Configuration: {path}. Restart the server to apply saved changes.")
