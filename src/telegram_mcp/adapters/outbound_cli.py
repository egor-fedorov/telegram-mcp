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

_ACTION_CHOICES = {
    "files": {"list", "remove"},
    "operations": {"list", "prune-payloads"},
    "drafts": {"list"},
}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--file-id", help="Registered file to remove with files remove")
    parser.add_argument(
        "--kind",
        choices=["message", "file", "callback", "edit", "delete"],
        help="Filter operations list by kind",
    )
    parser.add_argument(
        "--status",
        choices=["pending", "sent", "completed", "failed", "unknown"],
        help="Filter operations list by status",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of rows returned by operations list",
    )


def reject_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.file_id is not None:
        parser.error("--file-id requires files remove")
    if args.kind is not None or args.status is not None or args.limit is not None:
        parser.error("--kind, --status, and --limit require operations list")


def validate_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    choices = _ACTION_CHOICES[args.command]
    if args.checkpoint_action not in choices:
        parser.error(f"Use {args.command} {' or '.join(sorted(choices))}")
    if args.all or args.include_protected:
        parser.error("Checkpoint selectors are not supported by this command")
    if args.checkpoint_action == "remove" and not args.file_id:
        parser.error("files remove requires --file-id")
    if args.file_id and args.checkpoint_action != "remove":
        parser.error("--file-id requires files remove")
    if args.checkpoint_action == "list" and args.apply:
        parser.error("--apply requires a cleanup action")
    _validate_filters(parser, args)


def _validate_filters(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.chat_id is not None and not (
        args.command in ("operations", "drafts") and args.checkpoint_action == "list"
    ):
        parser.error(
            "--chat-id is supported only with checkpoints prune, operations list, or drafts list"
        )
    has_op_filters = args.kind is not None or args.status is not None or args.limit is not None
    if has_op_filters and not (args.command == "operations" and args.checkpoint_action == "list"):
        parser.error("--kind, --status, and --limit require operations list")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")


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
    if args.checkpoint_action != "remove":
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
    if args.checkpoint_action == "prune-payloads":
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
