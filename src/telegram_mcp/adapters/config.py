"""Configuration is read locally; no credential is exposed as an MCP argument."""

import os
import re
import tempfile
import tomllib
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Literal

from platformdirs import user_cache_path, user_config_path, user_data_path
from pydantic import (
    BeforeValidator,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    field_validator,
)

from telegram_mcp.adapters.private_paths import create_private_parents, protect_private_path
from telegram_mcp.domain.message_actions import ActionPolicy
from telegram_mcp.domain.models import Model, ToolError
from telegram_mcp.domain.outbound import WritePolicy
from telegram_mcp.domain.periods import load_zone
from telegram_mcp.domain.policy import SERVICE_NOTIFICATIONS_ID, ReadPolicy
from telegram_mcp.domain.references import is_canonical_chat_id


def _nonempty_path(value: object) -> object:
    # Path("") becomes the working directory and loses the original input.
    if isinstance(value, str) and (not value.strip() or "\0" in value):
        raise ValueError("use a nonempty path without null characters")
    return value


LocalPath = Annotated[Path, BeforeValidator(_nonempty_path)]


class Settings(Model):
    _source_text: str | None = PrivateAttr(default=None)
    _baseline: dict = PrivateAttr(default_factory=dict)
    _source_path: Path | None = PrivateAttr(default=None)
    _env_overrides: frozenset[str] = PrivateAttr(default_factory=frozenset)
    _file_values: dict[str, int | str] = PrivateAttr(default_factory=dict)
    api_id: int | None = Field(default=None, gt=0)
    api_hash: SecretStr | None = Field(default=None, min_length=1)
    session_path: LocalPath = Field(
        default_factory=lambda: user_data_path("telegram-mcp") / "account.session"
    )
    allowed_chat_ids: list[str] = Field(default_factory=list)
    allowed_folder_ids: list[int] = Field(default_factory=list)
    allow_all_chats: bool = False
    allow_public_channel_reads: bool = False
    allow_public_channel_discovery: bool = False
    allow_attachment_downloads: bool = False
    allow_outbound_inspection: bool = Field(default=False, strict=True)
    outbound_audit: bool = Field(default=False, strict=True)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "WARNING"
    http_access_log: bool = Field(default=False, strict=True)
    allow_drafts: bool = False
    allow_send_messages: bool = False
    allow_send_files: bool = False
    allow_bot_callbacks: bool = False
    allowed_write_chat_ids: list[str] = Field(default_factory=list)
    allow_all_write_chats: bool = Field(default=False, strict=True)
    allow_one_off_sends: bool = Field(default=False, strict=True)
    require_send_message_confirmation: bool = Field(default=True, strict=True)
    require_send_file_confirmation: bool = Field(default=True, strict=True)
    require_bot_callback_confirmation: bool = Field(default=True, strict=True)
    require_draft_overwrite_confirmation: bool = Field(default=True, strict=True)
    message_actions: ActionPolicy = Field(default_factory=ActionPolicy)
    allowed_upload_directories: list[LocalPath] = Field(default_factory=list)
    archive_directory: LocalPath | None = None
    mcp_schema_mode: Literal["compact", "full"] = "compact"
    timezone: str = "UTC"
    rpc_timeout_seconds: float = Field(default=20, gt=0, le=60)
    max_dialogs: int = Field(default=10000, ge=1, le=100000)
    catalog_cache_ttl_seconds: float = Field(default=300, ge=0, le=300)
    catalog_cache_stale_seconds: float = Field(default=300, ge=0, le=300)
    rpc_pages_per_call: int = Field(default=12, ge=1, le=100)
    cursor_ttl_seconds: int = Field(default=900, ge=1)
    max_cursors: int = Field(default=128, ge=1)
    http_port: int = Field(default=8765, ge=1, le=65535, strict=True)
    http_token_path: LocalPath = Field(
        default_factory=lambda: user_data_path("telegram-mcp") / "mcp.token"
    )

    @property
    def source_path(self) -> Path:
        return self._source_path or config_path()

    @property
    def audit_path(self) -> Path:
        return self.session_path.with_suffix(".outbound-audit.jsonl")

    def session_files(self) -> tuple[Path, ...]:
        from telegram_mcp.adapters.observability import AuditLog

        return (
            *AuditLog(self.audit_path).paths(),
            Path(str(self.session_path) + ".lock"),
            *(
                Path(str(db) + suffix)
                for db in (self.session_path, self.session_path.with_suffix(".outbound.sqlite3"))
                for suffix in ("", "-journal", "-wal", "-shm")
            ),
        )

    def private_upload_paths(self) -> tuple[Path, ...]:
        data = user_data_path("telegram-mcp")
        paths: list[Path] = [
            self.http_token_path,
            Path(str(self.http_token_path) + ".lock"),
            *self.session_files(),
            user_config_path("telegram-mcp"),
            user_cache_path("telegram-mcp"),
            data,
            data / "watches",
            data / "checkpoints",
        ]
        # An explicit --config takes precedence even if the secondary selector is invalid.
        with suppress(ToolError):
            paths.append(config_path())
        if self._source_path is not None:
            paths.append(self._source_path)
        if self.archive_directory is not None:
            paths.append(self.archive_directory)
        return tuple(paths)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            load_zone(value)
        except ToolError:
            raise ValueError("must be an IANA time zone name such as Europe/Moscow") from None
        return value

    @field_validator("allowed_chat_ids", "allowed_write_chat_ids")
    @classmethod
    def refuse_service_notifications(cls, value: list[str]) -> list[str]:
        if any(not is_canonical_chat_id(chat_id) for chat_id in value):
            raise ValueError(
                "use numeric chat IDs with ASCII digits, no leading zeros, "
                "and an optional minus sign"
            )
        if SERVICE_NOTIFICATIONS_ID in value:
            raise ValueError(
                f"remove {SERVICE_NOTIFICATIONS_ID}; Telegram service notifications contain "
                "login codes and are never readable"
            )
        return value

    def write_policy(self) -> WritePolicy:
        return WritePolicy(
            message_actions=self.message_actions,
            allow_drafts=self.allow_drafts,
            allow_outbound_inspection=self.allow_outbound_inspection,
            allow_send_messages=self.allow_send_messages,
            allow_send_files=self.allow_send_files,
            allow_bot_callbacks=self.allow_bot_callbacks,
            allowed_write_chat_ids=tuple(self.allowed_write_chat_ids),
            allow_all_write_chats=self.allow_all_write_chats,
            allow_one_off_sends=self.allow_one_off_sends,
            require_send_message_confirmation=self.require_send_message_confirmation,
            require_send_file_confirmation=self.require_send_file_confirmation,
            require_bot_callback_confirmation=self.require_bot_callback_confirmation,
            require_draft_overwrite_confirmation=self.require_draft_overwrite_confirmation,
        )

    def credentials(self) -> tuple[int, str]:
        if self.api_id is None or self.api_hash is None:
            raise ToolError("AUTH_REQUIRED", "Run telegram-mcp login in a local terminal first.")
        return self.api_id, self.api_hash.get_secret_value()


def _absolute_path(path: Path, source: str) -> Path:
    try:
        return path.expanduser().absolute()
    except (OSError, RuntimeError, ValueError):
        raise ToolError("INVALID_CONFIGURATION", f"{source}: invalid path.") from None


def config_path() -> Path:
    selected = os.environ.get("TELEGRAM_MCP_CONFIG")
    if selected is None:
        return user_config_path("telegram-mcp") / "config.toml"
    if not selected.strip():
        raise ToolError("INVALID_CONFIGURATION", "TELEGRAM_MCP_CONFIG: use a nonempty path.")
    return _absolute_path(Path(selected), "TELEGRAM_MCP_CONFIG")


def validation_error(
    error: ValidationError, source: str, overrides: dict[str, str] | None = None
) -> ToolError:
    """Describe fields and expectations without including submitted values."""
    details = []
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        location = ".".join(str(part) for part in item["loc"]) or "configuration"
        origin = (overrides or {}).get(str(item["loc"][0]), source) if item["loc"] else source
        details.append(f"{origin}: {location}: {item['msg']}")
    return ToolError("INVALID_CONFIGURATION", "; ".join(details))


def validate_settings(settings: Settings, source: str) -> Settings:
    try:
        validated = Settings.model_validate(settings.model_dump(warnings=False))
    except ValidationError as exc:
        raise validation_error(exc, source) from None
    validated._source_text = settings._source_text
    validated._baseline = settings._baseline.copy()
    validated._source_path = settings._source_path
    validated._env_overrides = settings._env_overrides
    validated._file_values = dict(settings._file_values)
    return validated


def local_io_error(action: str, path: Path, error: OSError) -> ToolError:
    if isinstance(error, PermissionError):
        reason = "permission denied; check file and directory permissions"
    elif isinstance(error, FileNotFoundError):
        reason = "file or parent directory does not exist"
    elif isinstance(error, IsADirectoryError):
        reason = "expected a file, found a directory"
    elif isinstance(error, NotADirectoryError):
        reason = "a parent path is not a directory"
    else:
        reason = "local filesystem operation failed; check the path and available disk space"
    return ToolError("LOCAL_IO_ERROR", f"Cannot {action} {path}: {reason}.")


def _check_token_location(settings: Settings, config: Path) -> None:
    """Keep both files used by the HTTP owner separate from application state."""
    data = user_data_path("telegram-mcp")
    protected = (
        config,
        Path(str(config) + ".lock"),
        user_config_path("telegram-mcp") / "config.toml",
        *settings.session_files(),
    )
    token = settings.http_token_path
    try:
        reserved = {path.resolve() for path in protected}
        roots = [(data / name).resolve() for name in ("watches", "checkpoints")]
        for path in (token, Path(str(token) + ".lock")):
            target = path.resolve()
            if target in reserved or any(target.is_relative_to(root) for root in roots):
                raise ToolError(
                    "INVALID_CONFIGURATION",
                    f"{config}: http_token_path: choose a separate file outside profile state.",
                )
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if info.st_nlink > 1:
                raise ToolError(
                    "INVALID_CONFIGURATION", f"{config}: http_token_path: avoid hard links."
                )
    except (OSError, RuntimeError, ValueError):
        raise ToolError(
            "INVALID_CONFIGURATION", f"{config}: http_token_path: cannot verify profile paths."
        ) from None


def load_settings(path: Path | None = None, *, allow_missing: bool = False) -> Settings:
    explicit = path is not None or "TELEGRAM_MCP_CONFIG" in os.environ
    path = config_path() if path is None else _absolute_path(path, "--config")
    try:
        content = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        if explicit and not allow_missing:
            raise ToolError(
                "INVALID_CONFIGURATION", f"{path}: configuration file does not exist."
            ) from None
        content = ""
    except UnicodeError:
        raise ToolError("INVALID_CONFIGURATION", f"{path}: configuration must use UTF-8.") from None
    except OSError as exc:
        raise local_io_error("read configuration", path, exc) from None
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        # TOML diagnostics identify syntax/position; never print the input line.
        line = getattr(exc, "lineno", None)
        column = getattr(exc, "colno", None)
        if line is None:
            match = re.search(r"\(at line (\d+), column (\d+)\)$", str(exc))
            if match:
                line, column = match.groups()
        position = f" at line {line}, column {column}" if line is not None else ""
        raise ToolError(
            "INVALID_CONFIGURATION", f"{path}: invalid TOML syntax{position}."
        ) from None
    file_data = dict(data)
    overrides = {}
    for key, environment in (
        ("api_id", "TELEGRAM_API_ID"),
        ("api_hash", "TELEGRAM_API_HASH"),
        ("session_path", "TELEGRAM_SESSION_PATH"),
    ):
        value = os.environ.get(environment)
        if value or (key == "session_path" and value is not None):
            data[key] = value
            overrides[key] = environment
    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        raise validation_error(exc, str(path), overrides) from None
    for key in ("session_path", "http_token_path", "archive_directory"):
        if getattr(settings, key) is None:
            continue
        location = f"{overrides.get(key, str(path))}: {key}"
        setattr(settings, key, _absolute_path(getattr(settings, key), location))
    if not str(settings.session_path).endswith(".session"):
        settings.session_path = Path(str(settings.session_path) + ".session")
    settings.allowed_upload_directories = [
        _absolute_path(directory, f"{path}: allowed_upload_directories.{index}")
        for index, directory in enumerate(settings.allowed_upload_directories)
    ]
    _check_token_location(settings, path)
    settings._source_text = content
    settings._source_path = path.absolute()
    settings._env_overrides = frozenset(overrides)
    settings._file_values = _file_override_values(file_data, overrides)
    settings._baseline = _persistent_values(settings)
    return settings


def _file_override_values(
    file_data: dict[str, object], overrides: dict[str, str]
) -> dict[str, int | str]:
    values: dict[str, int | str] = {}
    for key in overrides:
        if key in file_data:
            raw = file_data[key]
            if isinstance(raw, (int, str)) and not isinstance(raw, bool):
                values[key] = raw
    return values


def _persistent_values(settings: Settings) -> dict:
    data = settings.model_dump(mode="json", exclude_none=True)
    if settings.api_hash:
        data["api_hash"] = settings.api_hash.get_secret_value()
    for key in settings._env_overrides:
        if key in settings._file_values:
            data[key] = settings._file_values[key]
        else:
            data.pop(key, None)
    return data


def _check_original(settings: Settings, path: Path) -> None:
    if settings._source_path == path.absolute():
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current = b""
        if current != (settings._source_text or "").encode("utf-8"):
            raise ToolError("CONFIG_CHANGED", "Configuration changed on disk. Reopen it and retry.")


def save_settings(settings: Settings, path: Path) -> None:
    import tomlkit
    from tomlkit.exceptions import ParseError

    from telegram_mcp.adapters.session import SessionLease

    settings = validate_settings(settings, str(path))
    data = _persistent_values(settings)
    loaded = settings._source_path == path.absolute()
    try:
        doc = tomlkit.parse(settings._source_text or "") if loaded else tomlkit.document()
    except ParseError:
        raise ToolError(
            "INVALID_CONFIGURATION", f"{path}: the TOML editor cannot preserve this document."
        ) from None
    for key in settings._baseline.keys() - data.keys():
        doc.pop(key, None)
    for key, value in data.items():
        if loaded and settings._baseline.get(key) == value:
            continue
        if key == "message_actions" and key in doc:
            # Keep comments on unchanged subkeys when only the policy or rule list changes.
            table = doc[key]
            for field, item in value.items():
                if settings._baseline.get(key, {}).get(field) != item:
                    table[field] = item
        else:
            doc[key] = value
    text = doc.as_string()
    try:
        if path.is_symlink() or path.is_junction():
            raise OSError("Configuration path cannot be a symbolic link or junction")
        create_private_parents(path.parent)
        fd, temporary = tempfile.mkstemp(prefix=".config-", dir=path.parent)
        temp_path = Path(temporary)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                protect_private_path(temp_path)
                stream.write(text)
            lease = SessionLease(path)
            lease.acquire(conflict_message="Another local command is updating the configuration.")
            try:
                _check_original(settings, path)
                os.replace(temporary, path)
                protect_private_path(path)
            finally:
                lease.close()
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporary)
    except OSError as exc:
        raise local_io_error("write configuration", path, exc) from None


class ConfiguredPolicyProvider:
    """Snapshot current in-memory settings on each call, without reading credentials."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def current(self) -> ReadPolicy:
        return ReadPolicy(
            allowed_chat_ids=tuple(self.settings.allowed_chat_ids),
            allowed_folder_ids=tuple(self.settings.allowed_folder_ids),
            allow_all_chats=self.settings.allow_all_chats,
            allow_public_channel_reads=self.settings.allow_public_channel_reads,
            allow_public_channel_discovery=self.settings.allow_public_channel_discovery,
            allow_attachment_downloads=self.settings.allow_attachment_downloads,
        )
