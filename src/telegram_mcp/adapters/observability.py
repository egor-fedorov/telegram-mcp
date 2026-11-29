"""Local diagnostics with allowlisted HTTP fields and private outbound audit rotation."""

import json
import logging
import os
import sys
import threading
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from telegram_mcp.adapters.private_paths import (
    PRIVATE_OPEN_FLAGS,
    create_private_parents,
    protect_private_path,
)


def configure_logging(level: str, *, access_log: bool = False) -> None:
    logging.basicConfig(level=level, stream=sys.stderr)
    logging.getLogger("telegram_mcp").setLevel(level)
    logging.getLogger("telegram_mcp.access").setLevel(logging.INFO if access_log else level)
    # SDK, MTProto and HTTP debug logs can include request payloads or credentials.
    for name in (
        "mcp",
        "mcp_types",
        "httpx",
        "httpx2",
        "httpcore",
        "httpcore2",
        "telethon",
        "uvicorn",
    ):
        logging.getLogger(name).setLevel(
            max(logging.WARNING, logging.getLevelNamesMapping()[level])
        )


class AccessLog:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method")
        method = method if method in ("GET", "HEAD", "POST", "DELETE", "OPTIONS") else "OTHER"
        route = "/mcp" if scope.get("path") == "/mcp" else "<other>"

        async def record(message: Message) -> None:
            if message["type"] == "http.response.start":
                logging.getLogger("telegram_mcp.access").info(
                    "%s %s %d", method, route, message["status"]
                )
            await send(message)

        await self.app(scope, receive, record)


class AuditLog:
    limit = 5 * 1024 * 1024
    backups = 3

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def paths(self) -> tuple[Path, ...]:
        return (self.path, *(Path(f"{self.path}.{n}") for n in range(1, self.backups + 1)))

    def __call__(
        self,
        action: str,
        stage: str,
        chat_id: str | None,
        operation_id: str | None,
        code: str | None,
    ) -> None:
        event = {
            "at": datetime.now(UTC).isoformat(),
            "action": action,
            "stage": stage,
            "chat_id": chat_id,
            "operation_id": operation_id,
            "code": code,
        }
        with self.lock:
            create_private_parents(self.path.parent)
            paths = self.paths()
            if any(p.is_symlink() or p.is_junction() for p in paths):
                raise OSError("Redirected audit log")
            if self.path.exists() and self.path.stat().st_size >= self.limit:
                for source, target in reversed(list(pairwise(paths))):
                    if source.exists():
                        os.replace(source, target)
            fd = os.open(
                self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | PRIVATE_OPEN_FLAGS, 0o600
            )
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                protect_private_path(self.path)
                stream.write(json.dumps({k: v for k, v in event.items() if v is not None}) + "\n")
