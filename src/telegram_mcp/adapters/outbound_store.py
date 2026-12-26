"""Private, account-bound files and a non-evicting outbound idempotency journal."""

import asyncio
import hashlib
import mimetypes
import secrets
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from telegram_mcp.adapters.journal_quota import (
    RECEIPT_RESERVE,
    check_capacity,
    migrate_quota,
    usage,
)
from telegram_mcp.adapters.local_uploads import read_allowed_file
from telegram_mcp.adapters.outbound_queries import index_values, prepare_indexes, query_operations
from telegram_mcp.adapters.state_database import open_private_database
from telegram_mcp.application.outbound_ports import OperationBatch, OperationFilter
from telegram_mcp.domain.models import MessageRef, ToolError
from telegram_mcp.domain.outbound import Draft, OutboundOperation, RegisteredFile

MAX_FILE = 20 * 1024 * 1024
MAX_LIBRARY = 100 * 1024 * 1024
MAX_FILES = 32
MAX_OPERATIONS = 100_000
MAX_OPERATION_BYTES = 128 * 1024 * 1024
OUTBOUND_SCHEMA_VERSION = 2
PRUNE_BATCH_SIZE = 256


class OutboundStore:
    def __init__(
        self,
        session: Path,
        directories: tuple[Path, ...] = (),
        *,
        private_paths: tuple[Path, ...] = (),
    ):
        self.path = session.with_suffix(".outbound.sqlite3")
        self.directories = directories
        self.private_paths = (
            *private_paths,
            Path(str(session) + ".lock"),
            *(
                Path(str(db) + suffix)
                for db in (session, self.path)
                for suffix in ("", "-journal", "-wal", "-shm")
            ),
        )
        self._lock = asyncio.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._connection: sqlite3.Connection | None = None
        self._closed = False

    def _open(self) -> sqlite3.Connection:
        db = open_private_database(self.path)
        try:
            db.execute("PRAGMA secure_delete = ON")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, OUTBOUND_SCHEMA_VERSION):
                raise ToolError("OUTBOUND_INCOMPATIBLE", "Unknown outbound storage version.")
            if version == 0:
                self._initialize_schema(db)
            if version < 2:
                migrate_quota(db)
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _initialize_schema(db: sqlite3.Connection) -> None:
        if db.execute("SELECT name FROM sqlite_master").fetchone() is None:
            db.execute("PRAGMA auto_vacuum = FULL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, metadata TEXT NOT NULL,
                data BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, key TEXT NOT NULL,
                value TEXT NOT NULL, chat_id TEXT, kind TEXT, status TEXT, created_at REAL,
                dispatched INTEGER, UNIQUE(account, key));
            CREATE TABLE IF NOT EXISTS drafts (
                account TEXT NOT NULL, chat TEXT NOT NULL, value TEXT NOT NULL,
                previous TEXT NOT NULL, PRIMARY KEY(account, chat));
            CREATE TABLE IF NOT EXISTS cooldowns (
                account TEXT NOT NULL, scope TEXT NOT NULL, until TEXT NOT NULL,
                PRIMARY KEY(account, scope));
        """)
        prepare_indexes(db)
        if db.execute("PRAGMA auto_vacuum").fetchone()[0] != 1:
            db.execute("PRAGMA auto_vacuum = FULL")
            db.execute("VACUUM")
        db.execute("PRAGMA user_version = 1")

    def _ensure_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = self._open()
        return self._connection

    def _close_connection(self) -> None:
        if self._connection is not None:
            with suppress(sqlite3.Error, OSError):
                self._connection.close()
            self._connection = None

    async def _run[T](self, action: Callable[[sqlite3.Connection], T]) -> T:
        async with self._lock:
            if self._closed:
                raise ToolError("OUTBOUND_STORAGE_UNAVAILABLE", "Outbound storage is closed.")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="outbound-db")

            def work() -> T:
                try:
                    db = self._ensure_connection()
                    with db:
                        return action(db)
                except ValidationError:
                    raise ToolError(
                        "OUTBOUND_INCOMPATIBLE", "Unsupported or damaged outbound storage record."
                    ) from None
                except (sqlite3.Error, OSError):
                    self._close_connection()
                    raise ToolError(
                        "OUTBOUND_STORAGE_UNAVAILABLE", "Cannot access private outbound storage."
                    ) from None

            # Shield and join cancellation: no background commit can race the next call.
            loop = asyncio.get_running_loop()
            task = asyncio.ensure_future(loop.run_in_executor(self._executor, work))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                while not task.done():
                    with suppress(asyncio.CancelledError):
                        await asyncio.shield(task)
                with suppress(Exception):
                    task.result()
                raise

    async def register(
        self,
        account: str,
        name: str,
        mime: str,
        data: bytes,
        now: datetime,
        attachment_id: str | None = None,
        source_identity: str | None = None,
    ) -> RegisteredFile:
        if not data or len(data) > MAX_FILE:
            raise ToolError("FILE_TOO_LARGE", "Use a nonempty file no larger than 20 MiB.")

        def write(db: sqlite3.Connection) -> RegisteredFile:
            count, size = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(data)), 0) FROM files"
            ).fetchone()
            if count >= MAX_FILES or size + len(data) > MAX_LIBRARY:
                raise ToolError(
                    "FILE_STORAGE_FULL", "Remove unused files with the local files CLI."
                )
            file = RegisteredFile(
                file_id=secrets.token_urlsafe(32),
                name=Path(name.replace("\\", "/")).name[:255],
                mime_type=mime,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                created_at=now,
                attachment_id=attachment_id,
                source_identity=source_identity,
            )
            db.execute(
                "INSERT INTO files VALUES (?, ?, ?, ?)",
                (file.file_id, account, file.model_dump_json(), data),
            )
            return file

        return await self._run(write)

    async def import_local(self, account: str, path: str, now: datetime) -> RegisteredFile:
        data = await asyncio.to_thread(
            read_allowed_file, Path(path), self.directories, MAX_FILE, self.private_paths
        )
        return await self.register(
            account,
            Path(path).name,
            mimetypes.guess_type(path)[0] or "application/octet-stream",
            data,
            now,
        )

    async def files(self, account: str) -> list[RegisteredFile]:
        return await self._run(
            lambda db: [
                RegisteredFile.model_validate_json(row[0])
                for row in db.execute(
                    "SELECT metadata FROM files WHERE account=? ORDER BY id", (account,)
                )
            ]
        )

    async def all_files(self) -> list[RegisteredFile]:
        return await self._run(
            lambda db: [
                RegisteredFile.model_validate_json(row[0])
                for row in db.execute("SELECT metadata FROM files ORDER BY id")
            ]
        )

    async def file(self, account: str, file_id: str) -> tuple[RegisteredFile, bytes]:
        def read(db: sqlite3.Connection) -> tuple[RegisteredFile, bytes]:
            row = db.execute(
                "SELECT metadata, data FROM files WHERE account=? AND id=?", (account, file_id)
            ).fetchone()
            if row is None:
                raise ToolError("FILE_UNAVAILABLE", "Unknown registered file for this account.")
            metadata = RegisteredFile.model_validate_json(row[0])
            if (
                len(row[1]) != metadata.size
                or hashlib.sha256(row[1]).hexdigest() != metadata.sha256
            ):
                raise ToolError("FILE_UNAVAILABLE", "Registered file integrity check failed.")
            return metadata, row[1]

        return await self._run(read)

    async def operation(self, account: str, key: str) -> OutboundOperation | None:
        def read(db: sqlite3.Connection) -> OutboundOperation | None:
            row = db.execute(
                "SELECT value FROM operations WHERE account=? AND key=?", (account, key)
            ).fetchone()
            return OutboundOperation.model_validate_json(row[0]) if row else None

        return await self._run(read)

    async def sent_source(self, account: str, ref: MessageRef) -> str | None:
        def read(db: sqlite3.Connection) -> str | None:
            row = db.execute(
                "SELECT id FROM operations WHERE account=? AND chat_id=? "
                "AND kind IN ('message','file') AND status='sent' "
                "AND json_extract(value, '$.receipt.message_ref.chat_id')=? "
                "AND json_extract(value, '$.receipt.message_ref.message_id')=? LIMIT 1",
                (account, ref.chat_id, ref.chat_id, ref.message_id),
            ).fetchone()
            return row[0] if row else None

        return await self._run(read)

    async def lookup_operation(self, account: str, operation_id: str) -> OutboundOperation:
        def read(db: sqlite3.Connection) -> OutboundOperation:
            row = db.execute(
                "SELECT value FROM operations WHERE account=? AND id=?", (account, operation_id)
            ).fetchone()
            if row is None:
                raise ToolError("OPERATION_UNAVAILABLE", "Unknown operation for this account.")
            return OutboundOperation.model_validate_json(row[0])

        return await self._run(read)

    async def create_operation(self, operation: OutboundOperation) -> OutboundOperation:
        def write(db: sqlite3.Connection) -> OutboundOperation:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT value FROM operations WHERE account=? AND key=?",
                (operation.account_id, operation.idempotency_key),
            ).fetchone()
            if row:
                return OutboundOperation.model_validate_json(row[0])
            db.execute(
                "INSERT INTO operations (id, account, key, value, chat_id, kind, status, "
                "created_at, dispatched) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    operation.operation_id,
                    operation.account_id,
                    operation.idempotency_key,
                    operation.model_dump_json(),
                    *index_values(operation),
                ),
            )
            check_capacity(db, MAX_OPERATION_BYTES, MAX_OPERATIONS)
            return operation

        return await self._run(write)

    async def journal_health(self) -> dict[str, object]:
        def read(db: sqlite3.Connection) -> dict[str, object]:
            entries, used, reserved = usage(db)
            total = used + reserved
            full = entries >= MAX_OPERATIONS or total + RECEIPT_RESERVE >= MAX_OPERATION_BYTES
            return dict(
                entries=entries,
                max_entries=MAX_OPERATIONS,
                bytes_used=used,
                reserved_bytes=reserved,
                max_bytes=MAX_OPERATION_BYTES,
                full=full,
                warning=full
                or entries >= MAX_OPERATIONS * 0.9
                or total >= MAX_OPERATION_BYTES * 0.9,
            )

        return await self._run(read)

    async def save_operation(self, operation: OutboundOperation) -> None:
        def write(db: sqlite3.Connection) -> None:
            db.execute("BEGIN IMMEDIATE")
            _, size, reserved = usage(db)
            db.execute(
                "UPDATE operations SET value=?, chat_id=?, kind=?, status=?, created_at=?, "
                "dispatched=? WHERE id=? AND account=?",
                (
                    operation.model_dump_json(),
                    *index_values(operation),
                    operation.operation_id,
                    operation.account_id,
                ),
            )
            check_capacity(db, MAX_OPERATION_BYTES, MAX_OPERATIONS, size + reserved)

        await self._run(write)

    async def operations(
        self,
        account: str,
        filters: OperationFilter,
        *,
        before: int | None,
        limit: int,
        active_ids: tuple[str, ...],
    ) -> OperationBatch:
        return await self._run(
            lambda db: query_operations(db, account, filters, before, limit, active_ids)
        )

    async def owned_draft(self, account: str, chat: str) -> Draft | None:
        def read(db: sqlite3.Connection) -> Draft | None:
            row = db.execute(
                "SELECT value FROM drafts WHERE account=? AND chat=?", (account, chat)
            ).fetchone()
            return Draft.model_validate_json(row[0]) if row else None

        return await self._run(read)

    async def owned_drafts(self, account: str, chat_ids: list[str]) -> dict[str, Draft]:
        if not chat_ids:
            return {}
        unique = list(dict.fromkeys(chat_ids))

        def read(db: sqlite3.Connection) -> dict[str, Draft]:
            result: dict[str, Draft] = {}
            for start in range(0, len(unique), PRUNE_BATCH_SIZE):
                chunk = unique[start : start + PRUNE_BATCH_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                rows = db.execute(
                    f"SELECT chat, value FROM drafts WHERE account=? AND chat IN ({placeholders})",  # noqa: S608 - fixed SQL fragments, values bound separately
                    (account, *chunk),
                ).fetchall()
                for chat, raw in rows:
                    result[chat] = Draft.model_validate_json(raw)
            return result

        return await self._run(read)

    async def previous_draft(self, account: str, chat: str) -> Draft | None:
        def read(db: sqlite3.Connection) -> Draft | None:
            row = db.execute(
                "SELECT previous FROM drafts WHERE account=? AND chat=?", (account, chat)
            ).fetchone()
            return Draft.model_validate_json(row[0]) if row else None

        return await self._run(read)

    async def saved_drafts(self, *, chat_id: str | None = None) -> list[dict[str, object]]:
        def read(db: sqlite3.Connection) -> list[dict[str, object]]:
            if chat_id is None:
                rows = db.execute(
                    "SELECT account, chat, value, previous FROM drafts ORDER BY account, chat"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT account, chat, value, previous FROM drafts WHERE chat=? "
                    "ORDER BY account, chat",
                    (chat_id,),
                ).fetchall()
            return [
                {
                    "account_id": account,
                    "chat_id": chat,
                    "current": Draft.model_validate_json(current).model_dump(mode="json"),
                    "previous": Draft.model_validate_json(previous).model_dump(mode="json"),
                }
                for account, chat, current, previous in rows
            ]

        return await self._run(read)

    async def save_draft(self, account: str, draft: Draft, previous: Draft) -> None:
        await self._run(
            lambda db: db.execute(
                "INSERT OR REPLACE INTO drafts VALUES (?, ?, ?, ?)",
                (account, draft.chat_id, draft.model_dump_json(), previous.model_dump_json()),
            )
        )

    async def file_metadata(self, file_id: str) -> RegisteredFile | None:
        def read(db: sqlite3.Connection) -> RegisteredFile | None:
            row = db.execute("SELECT metadata FROM files WHERE id=?", (file_id,)).fetchone()
            return RegisteredFile.model_validate_json(row[0]) if row else None

        return await self._run(read)

    async def remove_file(self, file_id: str) -> bool:
        return await self._run(
            lambda db: db.execute("DELETE FROM files WHERE id=?", (file_id,)).rowcount > 0
        )

    async def journal(
        self,
        *,
        chat_id: str | None = None,
        kind: str | None = None,
        status: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        def read(db: sqlite3.Connection) -> list[dict[str, object]]:
            clauses: list[str] = []
            params: list[str | int] = []
            if chat_id is not None:
                clauses.append("chat_id=?")
                params.append(chat_id)
            if kind is not None:
                clauses.append("kind=?")
                params.append(kind)
            if status is not None:
                raw_states = ("pending", "unknown") if status == "unknown" else (status,)
                clauses.append(f"status IN ({','.join('?' for _ in raw_states)})")
                params.extend(raw_states)
                clauses.append(
                    "CASE WHEN status='pending' AND dispatched=1 THEN 'unknown' ELSE status END = ?"
                )
                params.append(status)
            where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
            tail = "LIMIT ?" if limit is not None else ""
            if limit is not None:
                params.append(limit)
            rows = db.execute(
                f"SELECT id, kind, status, chat_id, dispatched, value FROM operations "  # noqa: S608 - fixed SQL fragments, values bound separately
                f"{where}ORDER BY rowid DESC {tail}",
                params,
            ).fetchall()
            items: list[dict[str, object]] = []
            for op_id, op_kind, op_status, op_chat, dispatched, raw in rows:
                if op_kind is None or op_status is None or op_chat is None or dispatched is None:
                    op = OutboundOperation.model_validate_json(raw)
                    op_id, op_kind = op.operation_id, op.kind
                    op_status, op_chat = op.receipt.status, op.chat_id
                    dispatched = int(op.dispatched)
                visible_status = "unknown" if op_status == "pending" and dispatched else op_status
                items.append(
                    {
                        "operation_id": op_id,
                        "kind": op_kind,
                        "status": visible_status,
                        "chat_id": op_chat,
                    }
                )
            return items

        return await self._run(read)

    async def prune_payloads(self, *, apply: bool = True) -> int:
        def work(db: sqlite3.Connection) -> int:
            count = 0
            last_rowid = 0
            while True:
                rows = db.execute(
                    "SELECT rowid, id, value FROM operations "
                    "WHERE rowid > ? "
                    "AND (status IN ('sent', 'completed', 'failed') OR status IS NULL) "
                    "AND (CASE WHEN json_valid(value) "
                    "THEN COALESCE(json_extract(value, '$.payload') != '{}', 1) ELSE 1 END) "
                    "ORDER BY rowid LIMIT ?",
                    (last_rowid, PRUNE_BATCH_SIZE),
                ).fetchall()
                if not rows:
                    return count
                last_rowid = rows[-1][0]
                updates: list[tuple[str, str]] = []
                for _, op_id, raw in rows:
                    op = OutboundOperation.model_validate_json(raw)
                    if op.payload and op.receipt.status in ("sent", "completed", "failed"):
                        if apply:
                            op.payload = {}
                            updates.append((op.model_dump_json(), op_id))
                        count += 1
                if updates:
                    db.executemany("UPDATE operations SET value=? WHERE id=?", updates)

        return await self._run(work)

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            executor = self._executor
            self._executor = None
            if executor is not None:
                loop = asyncio.get_running_loop()
                try:
                    await loop.run_in_executor(executor, self._close_connection)
                finally:
                    executor.shutdown(wait=True)
            else:
                self._close_connection()

    async def cooldowns(self, account: str, now: datetime) -> dict[str, datetime]:
        return await self._run(
            lambda db: {
                scope: until
                for scope, value in db.execute(
                    "SELECT scope, until FROM cooldowns WHERE account=?", (account,)
                )
                if (until := datetime.fromisoformat(value)) > now
            }
        )

    async def set_cooldown(self, account: str, scope: str, until: datetime) -> None:
        await self._run(
            lambda db: db.execute(
                "INSERT INTO cooldowns VALUES (?, ?, ?) ON CONFLICT(account, scope) "
                "DO UPDATE SET until=MAX(until, excluded.until)",
                (account, scope, until.isoformat()),
            )
        )
