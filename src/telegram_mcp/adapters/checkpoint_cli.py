"""Offline inspection and explicit cleanup under exclusive session ownership."""

import argparse
import json

from telegram_mcp.adapters.checkpoints import CheckpointStore
from telegram_mcp.adapters.clock import SystemClock
from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.private_paths import prepare_private_directory
from telegram_mcp.adapters.session import SessionLease
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.references import is_canonical_chat_id


def run(settings: Settings, args: argparse.Namespace) -> None:
    if args.chat_id is not None and not is_canonical_chat_id(args.chat_id):
        raise ToolError("INVALID_ARGUMENT", "--chat-id: use a canonical numeric chat ID.")
    prepare_private_directory(settings.session_path.parent)
    lease = SessionLease(settings.session_path)
    lease.acquire()
    store = CheckpointStore(settings.session_path, SystemClock())
    try:
        result = (
            store.status()
            if args.action == "status"
            else store.prune(
                chat_id=args.chat_id, include_protected=args.include_protected, apply=args.apply
            )
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        store.close()
        lease.close()
