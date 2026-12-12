"""Parse exact chat selectors without resolving or granting access to a source."""

import re
from urllib.parse import ParseResult, urlparse

from telegram_mcp.domain.models import CHAT_ID_PATTERN, MAX_MESSAGE_ID, ToolError
from telegram_mcp.domain.policy import SERVICE_NOTIFICATIONS_ID

MAX_CHANNEL_ID = 2**63 - 1


def is_canonical_chat_id(value: str) -> bool:
    """Policy IDs must match the ASCII decimal form produced by Telegram peer mapping."""
    return re.fullmatch(CHAT_ID_PATTERN, value) is not None


def is_canonical_positive_int(value: str, *, maximum: int = MAX_MESSAGE_ID) -> bool:
    """Positive ASCII decimal integers without leading zeros, bounded for TL fields."""
    return (
        len(value) <= len(str(maximum))
        and re.fullmatch(r"[1-9][0-9]*", value) is not None
        and int(value) <= maximum
    )


def telegram_url(ref: str) -> ParseResult:
    """Translate malformed authorities into a reference error before any entity lookup."""
    try:
        url = urlparse(ref)
        if (
            url.scheme in ("https", "http")
            and url.hostname in ("t.me", "telegram.me", "www.t.me")
            and url.username is None
            and (url.port is None or url.port > 0)
        ):
            return url
    except ValueError:
        # urllib rejects malformed brackets, Unicode authorities and invalid ports.
        pass
    raise ToolError("INVALID_REFERENCE", "Expected a Telegram link on t.me or telegram.me.")


def chat_target(ref: str) -> int | str:
    value = ref.strip()
    if value.startswith(("t.me/", "telegram.me/", "www.t.me/")):
        value = "https://" + value
    if value.startswith(("https://", "http://")):
        url = telegram_url(value)
        value = url.path.strip("/")
        if value.startswith("s/"):
            value = value[2:]
        if "/" in value or value.startswith("+"):
            raise ToolError(
                "INVALID_REFERENCE", "Invite links and message links are not chat references."
            )
    if is_canonical_chat_id(value):
        return int(value)
    if not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}|me", value):
        raise ToolError("INVALID_REFERENCE", "Use a numeric chat ID or exact username.")
    return value


def reject_service_chat_ref(ref: str) -> int | str:
    """Validate chat_ref syntax and block service notifications before any entity RPC."""
    target = chat_target(ref)
    if str(target) == SERVICE_NOTIFICATIONS_ID:
        raise ToolError(
            "ACCESS_DENIED",
            "Telegram service notifications contain login codes and are never readable.",
        )
    return target
