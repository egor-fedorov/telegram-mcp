import stat
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from telegram_mcp.adapters.config import Settings, load_settings, save_settings
from telegram_mcp.domain.models import ToolError
from tests.support.windows_acl import assert_windows_token_acl

OUTBOUND_POLICY_DEFAULTS = {
    "allow_all_write_chats": False,
    "allow_one_off_sends": False,
    "require_send_message_confirmation": True,
    "require_send_file_confirmation": True,
    "require_bot_callback_confirmation": True,
    "require_draft_overwrite_confirmation": True,
}


@pytest.mark.parametrize("name,default", OUTBOUND_POLICY_DEFAULTS.items())
def test_outbound_policy_defaults_and_local_only_roundtrip(tmp_path, monkeypatch, name, default):
    path = tmp_path / "config.toml"
    monkeypatch.setenv("TELEGRAM_" + name.upper(), str(not default).lower())
    path.touch()
    assert getattr(load_settings(path), name) is default
    settings = Settings.model_validate({name: not default})
    save_settings(settings, path)
    assert getattr(load_settings(path), name) is not default
    assert getattr(load_settings(path).write_policy(), name) is not default


@pytest.mark.parametrize(
    "name", [name for name, field in Settings.model_fields.items() if field.annotation is bool]
)
@pytest.mark.parametrize("value", ['"false"', '"true"', '"yes"', "0", "1"])
def test_boolean_settings_require_toml_booleans(tmp_path, name, value):
    path = tmp_path / "config.toml"
    path.write_text(f"{name} = {value}\n", encoding="utf-8")
    with pytest.raises(ToolError, match=name):
        load_settings(path)


def test_configuration_roundtrip_and_file_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_SESSION_PATH"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "config.toml"
    settings = Settings(
        api_id=123,
        api_hash=SecretStr("example-not-a-real-key"),
        session_path=tmp_path / "test.session",
        allowed_folder_ids=[1],
        allow_public_channel_reads=True,
        allow_public_channel_discovery=True,
    )
    save_settings(settings, path)
    loaded = load_settings(path)
    assert loaded.credentials() == (123, "example-not-a-real-key")
    assert loaded.allowed_folder_ids == [1]
    assert loaded.allow_public_channel_reads is True
    assert loaded.allow_public_channel_discovery is True
    if sys.platform == "win32":
        assert_windows_token_acl(path)
    else:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "example-not-a-real-key" not in repr(loaded)


def test_save_settings_rejects_symlink_target(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX symlink test")
    real = tmp_path / "real.toml"
    real.write_text("allow_all_chats = false\n", encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)
    with pytest.raises(ToolError, match="LOCAL_IO_ERROR"):
        save_settings(Settings(allow_all_chats=True), link)
    assert real.read_text(encoding="utf-8") == "allow_all_chats = false\n"


def test_public_channels_require_explicit_configuration(tmp_path: Path) -> None:
    assert Settings().allow_public_channel_reads is False
    assert Settings().allow_public_channel_discovery is False
    path = tmp_path / "config.toml"
    path.write_text('allowed_chat_ids = ["1"]\n')
    assert load_settings(path).allow_public_channel_reads is False
    assert load_settings(path).allow_public_channel_discovery is False


def test_discovery_permission_is_independent_of_read_permissions(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("allow_all_chats = true\nallow_public_channel_reads = true\n")
    assert load_settings(path).allow_public_channel_discovery is False
    path.write_text("allow_public_channel_discovery = true\n")
    settings = load_settings(path)
    assert settings.allow_public_channel_discovery is True
    assert settings.allow_public_channel_reads is False
    assert settings.allow_all_chats is False
    assert settings.allowed_chat_ids == []
    assert settings.allowed_folder_ids == []


def test_attachment_permission_defaults_off_and_roundtrips(tmp_path: Path) -> None:
    assert not Settings().allow_attachment_downloads
    path = tmp_path / "config.toml"
    save_settings(Settings(allow_attachment_downloads=True), path)
    assert load_settings(path).allow_attachment_downloads


@pytest.mark.parametrize("ttl,stale", [(0, 300), (300, 0), (30, 120), (300, 300)])
def test_catalog_age_settings_roundtrip(tmp_path: Path, ttl: int, stale: int) -> None:
    assert Settings().catalog_cache_ttl_seconds == 300
    assert Settings().catalog_cache_stale_seconds == 300
    path = tmp_path / "config.toml"
    save_settings(Settings(catalog_cache_ttl_seconds=ttl, catalog_cache_stale_seconds=stale), path)
    settings = load_settings(path)
    assert settings.catalog_cache_ttl_seconds == ttl
    assert settings.catalog_cache_stale_seconds == stale


@pytest.mark.parametrize("value", [-1, 301])
def test_catalog_stale_age_is_bounded(value: int) -> None:
    with pytest.raises(ValidationError, match="catalog_cache_stale_seconds"):
        Settings(catalog_cache_stale_seconds=value)


def test_archive_and_schema_settings_defaults_and_roundtrip(tmp_path: Path) -> None:
    assert Settings().archive_directory is None
    assert Settings().mcp_schema_mode == "compact"
    path = tmp_path / "config.toml"
    save_settings(
        Settings(archive_directory=Path("~/telegram-archive"), mcp_schema_mode="full"), path
    )
    loaded = load_settings(path)
    assert loaded.archive_directory == Path("~/telegram-archive").expanduser().resolve()
    assert loaded.mcp_schema_mode == "full"


def test_prompt_timezone_defaults_to_utc_and_rejects_unknown_zones(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert Settings().timezone == "UTC"
    save_settings(Settings(timezone="Europe/Moscow"), path)
    assert load_settings(path).timezone == "Europe/Moscow"
    for value in ("Mars/Olympus", "+03:00", "../etc/passwd"):
        with pytest.raises(ValidationError, match="IANA time zone"):
            Settings(timezone=value)


def test_service_notifications_cannot_be_allowlisted(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('allowed_chat_ids = ["1", "777000"]\n', encoding="utf-8")
    with pytest.raises(ToolError, match="INVALID_CONFIGURATION") as error:
        load_settings(path)
    assert "777000" in error.value.detail


@pytest.mark.parametrize("chat_id", ["77700\u0660", "77700\uff10", "0777000", "+777000", "777000 "])
def test_noncanonical_chat_ids_cannot_be_allowlisted(tmp_path: Path, chat_id: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'allowed_chat_ids = ["1", "{chat_id}"]\n', encoding="utf-8")
    with pytest.raises(ToolError, match="INVALID_CONFIGURATION") as error:
        load_settings(path)
    assert "allowed_chat_ids" in error.value.detail
    assert "ASCII" in error.value.detail
