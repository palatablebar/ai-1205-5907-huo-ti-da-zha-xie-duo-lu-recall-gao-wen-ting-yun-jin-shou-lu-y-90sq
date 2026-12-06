"""SQLite WAL connection manager, optimistic locking, and atomic JSON writes."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockConflictError(RuntimeError):
    """Raised when an expected policy revision does not match SQLite WAL state."""

    def __init__(self, expected_revision: int, actual_revision: int) -> None:
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(
            f"Optimistic lock conflict: expected revision={expected_revision}, "
            f"actual revision={actual_revision}"
        )


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Write JSON payload atomically using tempfile + fsync + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.",
        suffix=".tmp",
        dir=str(dest.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


class CrabWalDatabase:
    """Thread-safe SQLite WAL database wrapper for policy revisions and recall ledger."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite connection with WAL mode and busy timeout."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire a serialized SQLite BEGIN IMMEDIATE write transaction."""
        with self._write_lock:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    @contextmanager
    def read_session(self) -> Iterator[sqlite3.Connection]:
        """Open a read-only SQLite session against WAL snapshot."""
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        """Create WAL tables for embargo policies, recall ledger, block orders, and sync events."""
        with self._write_lock:
            conn = self.connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS crab_policy_revisions (
                        revision INTEGER PRIMARY KEY,
                        config_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL,
                        note TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS crab_policy_active_head (
                        singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                        active_revision INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS crab_recall_ledger_entries (
                        trace_id TEXT PRIMARY KEY,
                        query_text TEXT NOT NULL,
                        dest_city TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        policy_revision INTEGER NOT NULL,
                        fusion_status TEXT NOT NULL,
                        shippable_count INTEGER NOT NULL,
                        blocked_count INTEGER NOT NULL,
                        free_energy REAL NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS crab_block_orders (
                        block_order_id TEXT PRIMARY KEY,
                        trace_id TEXT NOT NULL,
                        pond_id TEXT NOT NULL,
                        dest_city TEXT NOT NULL,
                        winning_rule_id TEXT NOT NULL,
                        winning_priority INTEGER NOT NULL,
                        block_reason TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        risk_flags_json TEXT NOT NULL DEFAULT '[]',
                        created_at_utc TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS crab_policy_sync_events (
                        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        subscriber_name TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        synced_at_utc TEXT NOT NULL
                    );
                    """
                )
                # Lightweight migration for databases created before risk_flags existed.
                block_columns = {
                    str(row["name"])
                    for row in conn.execute("PRAGMA table_info(crab_block_orders);").fetchall()
                }
                if "risk_flags_json" not in block_columns:
                    conn.execute(
                        "ALTER TABLE crab_block_orders "
                        "ADD COLUMN risk_flags_json TEXT NOT NULL DEFAULT '[]';"
                    )
            finally:
                conn.close()

    def journal_mode(self) -> str:
        """Return active SQLite journal_mode pragma string."""
        with self.read_session() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""
