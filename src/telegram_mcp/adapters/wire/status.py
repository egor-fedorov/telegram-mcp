"""Authorization, connection and policy status."""

from typing import Annotated, Literal, NotRequired

from pydantic import AwareDatetime, Field, with_config
from typing_extensions import TypedDict

from telegram_mcp.adapters.wire.common import CONFIG, ChatID, Issue
from telegram_mcp.domain.message_actions import ConfirmationPolicy


@with_config(CONFIG)
class Cooldown(TypedDict):
    scope: str
    retry_after_seconds: int


@with_config(CONFIG)
class BuildInfo(TypedDict):
    version: str
    build_commit: str | None


@with_config(CONFIG)
class ServerInfo(BuildInfo):
    started_at: NotRequired[AwareDatetime]


@with_config(CONFIG)
class JournalHealth(TypedDict):
    state: Literal["unchecked", "ready", "full", "unavailable"]
    cooldowns_fresh: bool
    error: NotRequired[str]
    entries: NotRequired[int]
    max_entries: NotRequired[int]
    bytes_used: NotRequired[int]
    reserved_bytes: NotRequired[int]
    max_bytes: NotRequired[int]
    full: NotRequired[bool]
    warning: NotRequired[bool]


@with_config(CONFIG)
class WorkerIsolation(TypedDict):
    landlock: bool
    windows_job: bool
    memory_limit_bytes: int | None


@with_config(CONFIG)
class Status(TypedDict):
    last_extraction_worker: WorkerIsolation | None
    journal: JournalHealth
    allowed_chat_ids_count: NotRequired[int]
    allowed_chat_ids_truncated: NotRequired[bool]
    allowed_write_chat_ids_count: NotRequired[int]
    allowed_write_chat_ids_truncated: NotRequired[bool]
    allowed_folder_ids_count: NotRequired[int]
    allowed_folder_ids_truncated: NotRequired[bool]
    server: ServerInfo
    connect: BuildInfo | None
    authorized: bool | None
    connected: bool
    error: NotRequired[Issue]
    mode: Literal["read_only", "read_write"]
    allow_outbound_inspection: bool
    allow_drafts: bool
    allow_send_messages: bool
    allow_send_files: bool
    allow_bot_callbacks: bool
    allowed_write_chat_ids: list[ChatID]
    allow_all_write_chats: bool
    allow_one_off_sends: bool
    require_send_message_confirmation: bool
    require_send_file_confirmation: bool
    require_bot_callback_confirmation: bool
    require_draft_overwrite_confirmation: bool
    message_actions_enabled: bool
    message_action_confirmation: ConfirmationPolicy
    confirmation_required: bool
    confirmation_supported: bool | None
    cooldowns: list[Cooldown]
    allow_all_chats: bool
    allow_public_channel_reads: bool
    allow_public_channel_discovery: bool
    allow_attachment_downloads: bool
    text_extraction_available: bool
    text_extraction_formats: list[Literal["pdf", "docx"]]
    archive_enabled: bool
    attachment_max_bytes: Annotated[int, Field(gt=0)]
    download_ttl_seconds: Annotated[int, Field(gt=0)]
    download_max_bytes: Annotated[int, Field(gt=0)]
    download_max_files: Annotated[int, Field(gt=0)]
    allowed_chat_ids: list[ChatID]
    allowed_folder_ids: list[int]
    cursor_ttl_seconds: Annotated[int, Field(gt=0)]
