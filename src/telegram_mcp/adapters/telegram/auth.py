"""Interactive authentication's Telegram and local session resource operations."""

import asyncio
import os
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from telethon import TelegramClient, errors

from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.private_paths import (
    create_private_parents,
    protect_private_path,
    reject_redirected_database_files,
)
from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.adapters.telegram.qr_auth import scan_codes
from telegram_mcp.adapters.version import get_version
from telegram_mcp.domain.models import ToolError


async def _login(
    client: Any,
    phone: Callable[[], str],
    code: Callable[[], str],
    password: Callable[[], str],
    show_qr: Callable[[str], None] | None,
    timeout_seconds: float,
) -> Any:
    # Each deadline starts after the corresponding local interactive prompt.
    await asyncio.wait_for(client.connect(), timeout_seconds)
    user = await asyncio.wait_for(client.get_me(), timeout_seconds)
    if user is not None:
        return user
    try:
        if show_qr is not None:
            return await scan_codes(client, show_qr, timeout_seconds)
        number = phone()
        await asyncio.wait_for(client.send_code_request(number), timeout_seconds)
        return await asyncio.wait_for(client.sign_in(phone=number, code=code()), timeout_seconds)
    except errors.SessionPasswordNeededError:
        return await asyncio.wait_for(client.sign_in(password=password()), timeout_seconds)


async def _authorize(
    client: Any,
    phone: Callable[[], str],
    code: Callable[[], str],
    password: Callable[[], str],
    show_qr: Callable[[str], None] | None,
    timeout_seconds: float,
) -> Any:
    try:
        try:
            user = await _login(client, phone, code, password, show_qr, timeout_seconds)
        except BaseException:
            # Cleanup failure must not mask cancellation or a Telegram retry delay.
            with suppress(Exception):
                await asyncio.wait_for(client.disconnect(), timeout_seconds)
            raise
        await asyncio.wait_for(client.disconnect(), timeout_seconds)
        return user
    except (ToolError, EOFError):
        raise
    except (
        errors.FloodWaitError,
        errors.FloodPremiumWaitError,
        errors.FloodTestPhoneWaitError,
    ) as exc:
        raise ToolError(
            "RATE_LIMITED", f"Telegram requests a wait of {exc.seconds} seconds.", exc.seconds
        ) from None
    except errors.PasswordHashInvalidError:
        raise ToolError(
            "AUTH_PASSWORD_INVALID", "The 2FA password was rejected. Run login again."
        ) from None
    except (TimeoutError, ConnectionError, OSError):
        raise ToolError(
            "CONNECTION_ERROR", "Telegram request timed out or the connection failed. Retry later."
        ) from None
    except (errors.ServerError, errors.TimedOutError):
        raise ToolError(
            "TELEGRAM_UNAVAILABLE", "Telegram is temporarily unavailable. Retry later."
        ) from None
    except (
        errors.PhoneCodeInvalidError,
        errors.PhoneCodeExpiredError,
        errors.PhoneNumberInvalidError,
    ):
        raise ToolError(
            "AUTH_INVALID", "Telegram rejected the number or code. Retry login."
        ) from None
    except Exception:
        if show_qr is not None:
            raise ToolError(
                "QR_LOGIN_FAILED", "QR login could not be completed. Retry later."
            ) from None
        raise ToolError("LOGIN_FAILED", "Login could not be completed. Retry later.") from None


async def authenticate(
    settings: Settings,
    *,
    phone: Callable[[], str],
    code: Callable[[], str],
    password: Callable[[], str],
    show_qr: Callable[[str], None] | None = None,
    client_factory: Callable[..., Any] = TelegramClient,
) -> None:
    api_id, api_hash = settings.credentials()
    session = settings.session_path
    reject_redirected_database_files(session)
    create_private_parents(session.parent)
    lease = SessionLease(session)
    lease.acquire(conflict_message="Stop the MCP server before logging in.")
    try:
        previous_umask = os.umask(0o077)
        try:
            client = client_factory(
                str(session),
                api_id,
                api_hash,
                device_model="Telegram Context MCP",
                app_version=get_version(),
                request_retries=1,
                connection_retries=1,
                flood_sleep_threshold=0,
                raise_last_call_error=True,
            )
            if session.exists():
                protect_private_path(session)
            user = await _authorize(
                client, phone, code, password, show_qr, settings.rpc_timeout_seconds
            )
            if user is None:
                raise ToolError("AUTH_REQUIRED", "Telegram authorization was not confirmed.")
            if user.bot:
                raise ToolError("USER_ACCOUNT_REQUIRED", "This server expects a user account.")
        finally:
            os.umask(previous_umask)
        protect_private_path(session)
    except Exception as exc:
        if isinstance(exc, (ToolError, OSError, EOFError)):
            raise
        if show_qr is None:
            raise ToolError("LOGIN_FAILED", "Login could not be completed. Retry later.") from None
        raise ToolError(
            "QR_LOGIN_FAILED", "QR login could not be completed. Retry later."
        ) from None
    finally:
        lease.close()
