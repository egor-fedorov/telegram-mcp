"""Profile diagnostics and maintenance that do not expose Telegram credentials."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from telegram_mcp.adapters.config import Settings
from telegram_mcp.adapters.http_token import load_token, rotate_token
from telegram_mcp.adapters.private_paths import reject_redirected_database_files
from telegram_mcp.adapters.session import SessionLease, lease_state
from telegram_mcp.adapters.watches import WatchStore
from telegram_mcp.application.service import Service
from telegram_mcp.domain.models import ToolError
from telegram_mcp.domain.watches import watch_info


def _binding(path: Path) -> str:
    try:
        if any(p.is_symlink() or p.is_junction() for p in path.parents):
            raise OSError
        reject_redirected_database_files(path)
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            keys = db.execute("SELECT auth_key FROM sessions LIMIT 2").fetchall()
        if len(keys) == 1 and isinstance(keys[0][0], bytes) and keys[0][0]:
            return hashlib.sha256(keys[0][0]).hexdigest()
    except (OSError, sqlite3.Error):
        pass
    raise ToolError(
        "AUTH_REQUIRED", "A local Telegram session with one active account is required."
    )


def _watches(settings: Settings, args: argparse.Namespace) -> dict:
    path = settings.session_path
    if not path.is_file():
        raise ToolError("AUTH_REQUIRED", "Log in with this profile first.")
    lease = SessionLease(path)
    lease.acquire()
    try:
        binding = _binding(path)
        with closing(WatchStore(path)) as store:
            if args.action == "list":
                states = store.list(binding) if store.path.exists() else []
                return {"watches": [s.model_dump(mode="json") for s in states]}
            if args.action == "prune-inactive":
                if args.apply and _binding(path) != binding:
                    raise ToolError("ACCOUNT_CHANGED", "The login changed. Preview again.")
                return store.inactive(binding, apply=args.apply)
            state = store.get(args.name, binding) if store.path.exists() else None
            if state is None:
                raise ToolError("WATCH_NOT_FOUND", "No watch with that name for this session.")
            result = {"watch": watch_info(state).model_dump(mode="json")}
            if args.action == "delete":
                result["deleted"] = args.apply and store.delete(args.name, binding)
            return result
    finally:
        lease.close()


def doctor(settings: Settings, path: Path) -> dict:
    token_path = settings.http_token_path
    readiness = "missing"
    if token_path.exists() or token_path.is_symlink():
        try:
            load_token(token_path)
            readiness = "ready"
        except ToolError:
            readiness = "invalid"
    return {
        "configuration": "valid" if path.is_file() else "defaults",
        "credentials_configured": settings.api_id is not None and settings.api_hash is not None,
        "session_file": settings.session_path.is_file(),
        "session_lease": lease_state(settings.session_path),
        "http_token": readiness,
        "http_lease": lease_state(token_path),
        "http_port": settings.http_port,
    }


def run(settings: Settings, path: Path, args: argparse.Namespace) -> None:
    if args.command == "config":
        result = {"valid": True, "configuration": "file" if path.is_file() else "defaults"}
    elif args.command == "doctor":
        result = doctor(settings, path)
    elif args.command == "token":
        if args.apply:
            rotate_token(settings.http_token_path, settings.http_port)
        result = {
            "rotated": args.apply,
            "http_port": settings.http_port,
            "http_token_path": str(settings.http_token_path),
        }
    else:
        result = _watches(settings, args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


async def restore(service: Service, args: argparse.Namespace) -> None:
    try:
        result = await service.restore_draft(args.chat_id, args.expected_revision, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await service.close()
