"""Transactional, non-evicting SQLite operation accounting."""

import sqlite3

from telegram_mcp.domain.models import ToolError

# Room for bounded callback content including JSON escaping, references and errors.
RECEIPT_RESERVE = 32 * 1024


def migrate_quota(db: sqlite3.Connection) -> None:
    """Scan once. Triggers keep all counters in the transaction changing the row."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE journal_usage (entries INTEGER, bytes_used INTEGER, pending INTEGER)"
        )
        db.execute("""
            INSERT INTO journal_usage SELECT COUNT(*),
            COALESCE(SUM(length(CAST(value AS BLOB))), 0),
            COUNT(*) FILTER (WHERE status='pending')
            FROM operations
        """)
        db.execute("""
            CREATE TRIGGER journal_insert AFTER INSERT ON operations BEGIN
              UPDATE journal_usage SET entries=entries+1,
              bytes_used=bytes_used+length(CAST(NEW.value AS BLOB)),
              pending=pending+(NEW.status IS 'pending');
            END
        """)
        db.execute("""
            CREATE TRIGGER journal_update AFTER UPDATE ON operations BEGIN
              UPDATE journal_usage SET bytes_used=bytes_used+length(CAST(NEW.value AS BLOB))
              -length(CAST(OLD.value AS BLOB)),
              pending=pending+(NEW.status IS 'pending')-(OLD.status IS 'pending');
            END
        """)
        db.execute("""
            CREATE TRIGGER journal_delete AFTER DELETE ON operations BEGIN
              UPDATE journal_usage SET entries=entries-1,
              bytes_used=bytes_used-length(CAST(OLD.value AS BLOB)),
              pending=pending-(OLD.status IS 'pending');
            END
        """)
        db.execute("PRAGMA user_version = 2")


def usage(db: sqlite3.Connection) -> tuple[int, int, int]:
    row = db.execute("SELECT entries, bytes_used, pending FROM journal_usage").fetchone()
    if not row:
        raise ToolError("OUTBOUND_INCOMPATIBLE", "Missing journal accounting.")
    return row[0], row[1], row[2] * RECEIPT_RESERVE


def check_capacity(
    db: sqlite3.Connection, limit: int, maximum: int, previous: int | None = None
) -> None:
    count, size, reserved = usage(db)
    if (previous is None and count > maximum) or size + reserved > max(limit, previous or 0):
        raise ToolError(
            "OPERATION_STORAGE_FULL",
            "Journal capacity reached. Existing operations remain recoverable.",
        )
