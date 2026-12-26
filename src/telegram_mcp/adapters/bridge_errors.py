"""Preserve transport failures before the MCP SDK discards HTTP status and headers."""

import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import anyio
import httpx2
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED, INTERNAL_ERROR, INVALID_REQUEST

from telegram_mcp.domain.models import ToolError

_BUSY = -32073
_TOKEN = -32071


def retry_delay(response: httpx2.Response) -> int:
    raw = response.headers.get("retry-after", "").strip()
    if raw.isascii() and raw.isdecimal() and len(raw) <= 9:
        return max(1, int(raw))
    try:
        until = parsedate_to_datetime(raw)
        return max(1, math.ceil((until - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 5


class BridgeTransport(httpx2.AsyncHTTPTransport):
    """Supply sanitized JSON-RPC errors correlated by the SDK with the original POST."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await super().handle_async_request(request)
        if request.method != "POST" or response.status_code not in (401, 503):
            return response
        await response.aclose()
        busy = response.status_code == 503
        return httpx2.Response(
            response.status_code,
            json={
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": _BUSY if busy else _TOKEN,
                    "message": "Shared server transport error",
                    "data": retry_delay(response) if busy else None,
                },
            },
        )


def token_error() -> ToolError:
    return ToolError(
        "HTTP_TOKEN_ERROR",
        "The shared server rejected authorization. Use the same token file and reconnect.",
    )


def unavailable() -> ToolError:
    return ToolError(
        "SHARED_SERVER_UNAVAILABLE",
        "Cannot connect to the shared Telegram server. Start 'serve --transport http' "
        "and use the same http_port and http_token_path for connect. If it is already running, "
        "check that both commands use the same token file.",
    )


def timed_out() -> ToolError:
    return ToolError(
        "SHARED_SERVER_TIMEOUT",
        "The shared Telegram server did not respond in time. Retry or check the running server.",
    )


def server_busy(delay: int = 5) -> ToolError:
    return ToolError(
        "SERVER_BUSY",
        "The shared Telegram server is overloaded. Retry shortly.",
        delay,
    )


def _classify_group(
    group: BaseExceptionGroup[BaseException], *, include_mcp_errors: bool
) -> ToolError | None:
    items: list[ToolError] = []
    for sub in group.exceptions:
        classified = _classify_transport_error(sub, include_mcp_errors=include_mcp_errors)
        if classified is None:
            return None
        items.append(classified)
    if not items:
        return None
    for code in ("HTTP_TOKEN_ERROR", "SHARED_SERVER_TIMEOUT", "SERVER_BUSY"):
        for item in items:
            if item.code == code:
                return item
    return items[0]


def _is_lost_mcp_session(exc: MCPError) -> bool:
    code = exc.error.code
    message = exc.error.message or ""
    if code == CONNECTION_CLOSED:
        return True
    if code == INVALID_REQUEST and "session" in message.lower():
        return True
    return code == INTERNAL_ERROR and message == "Server returned an error response"


def _classify_transport_error(
    exc: BaseException, *, include_mcp_errors: bool = False
) -> ToolError | None:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        return _classify_group(exc, include_mcp_errors=include_mcp_errors)
    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return timed_out()
    if isinstance(exc, httpx2.HTTPStatusError):
        if exc.response.status_code == 503:
            return server_busy(retry_delay(exc.response))
        if exc.response.status_code == 401:
            return token_error()
    if isinstance(exc, MCPError):
        if exc.error.code == _BUSY:
            delay = exc.error.data
            return server_busy(delay if type(delay) is int and delay > 0 else 5)
        if exc.error.code == _TOKEN:
            return token_error()
        if exc.error.code == INVALID_REQUEST and "session" in exc.error.message.lower():
            return ToolError(
                "SHARED_SESSION_LOST",
                "The shared session ended. Check operation status before retrying.",
            )
    if isinstance(
        exc,
        (
            httpx2.HTTPError,
            OSError,
            anyio.BrokenResourceError,
            anyio.ClosedResourceError,
            anyio.EndOfStream,
        ),
    ):
        return unavailable()
    if isinstance(exc, MCPError) and (include_mcp_errors or _is_lost_mcp_session(exc)):
        return unavailable()
    return None


def _is_session_lost(exc: BaseException) -> bool:
    classified = _classify_transport_error(exc)
    return classified is not None and classified.code in {
        "SHARED_SERVER_UNAVAILABLE",
        "SHARED_SESSION_LOST",
        "HTTP_TOKEN_ERROR",
    }
