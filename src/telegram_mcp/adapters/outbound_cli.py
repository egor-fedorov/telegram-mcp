"""Local maintenance preserves deduplication receipts and never contacts Telegram."""

import argparse
import asyncio
import json

from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.outbound_store import OutboundStore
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
    try:
        asyncio.run(_run(settings, args))
    finally:
        lease.close()


async def _run(settings: Settings, args: argparse.Namespace) -> None:
    store = OutboundStore(settings.session_path)
    try:
        if args.command == "files":
            result = await _run_files(store, args)
        elif args.command == "operations":
            result = await _run_operations(store, args)
        else:
            result = {"drafts": await store.saved_drafts(chat_id=args.chat_id)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await store.close()


async def _run_files(store: OutboundStore, args: argparse.Namespace) -> dict[str, object]:
    if args.action != "remove":
        return {"files": [file.model_dump(mode="json") for file in await store.all_files()]}
    metadata = await store.file_metadata(args.file_id)
    if metadata is None:
        raise ToolError("FILE_UNAVAILABLE", "Unknown registered file.")
    if args.apply:
        await store.remove_file(args.file_id)
    return {
        "file_id": args.file_id,
        "found": True,
        "file": metadata.model_dump(mode="json"),
        "applied": args.apply,
    }


async def _run_operations(store: OutboundStore, args: argparse.Namespace) -> dict[str, object]:
    if args.action == "prune-payloads":
        count = await store.prune_payloads(apply=args.apply)
        return {
            "applied": args.apply,
            "selected_count": count,
            "pruned": count if args.apply else 0,
            "deduplication_records_preserved": True,
        }
    return {
        "operations": await store.journal(
            chat_id=args.chat_id,
            kind=args.kind,
            status=args.status,
            limit=args.limit,
        )
    }
