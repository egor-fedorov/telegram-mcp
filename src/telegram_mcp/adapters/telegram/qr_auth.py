"""Bounded interactive QR authorization through Telethon's public login API."""

import asyncio
from collections.abc import Callable
from typing import Any

from telethon import errors

from telegram_mcp.domain.models import ToolError

MAX_QR_CODES = 3
MAX_QR_WAIT_SECONDS = 60


async def _wait_token(qr: Any) -> Any:
    # qr.wait() observes Telegram's expiry; also cap unexpectedly long lifetimes.
    async with asyncio.timeout(MAX_QR_WAIT_SECONDS):
        return await qr.wait()


async def _scan(qr: Any, show_qr: Callable[[str], None]) -> Any:
    waiting = asyncio.create_task(_wait_token(qr))
    try:
        # Register Telethon's update handler before the user can scan the code.
        await asyncio.sleep(0)
        if not waiting.done():
            show_qr(qr.url)
        try:
            return await waiting
        except (TimeoutError, errors.AuthTokenExpiredError):
            return None
    finally:
        if not waiting.done():
            waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def scan_codes(
    client: Any,
    show_qr: Callable[[str], None],
    timeout_seconds: float,
) -> Any:
    for _ in range(MAX_QR_CODES):
        qr = await asyncio.wait_for(client.qr_login(), timeout_seconds)
        user = await _scan(qr, show_qr)
        if user is not None:
            return user
    raise ToolError(
        "QR_LOGIN_EXPIRED",
        "No QR code was accepted before expiry. Run login --qr again when the phone is ready.",
    )
