from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from agronomy_agent.server.storage.backup import assert_no_pending_restore
from agronomy_agent.server.storage.schema import init_local_schema

_T = TypeVar("_T")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _from_json(value: str | None, fallback: Any = None) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


class SqliteStoreBase:
    """Thread-safe local SQLite connection and transaction base for TraceStore."""

    backend: str = "sqlite"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        assert_no_pending_restore(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._field_event_lock = threading.RLock()
        self._cursor_depth = 0
        self._cursor_rollback_only = False
        self._init_schema()
        self.db_path.chmod(0o600)

    @contextlib.contextmanager
    def _cursor(self) -> Iterator[sqlite3.Cursor]:
        # SQLite transactions belong to the connection, not the cursor. A
        # second request must not read, commit, or roll back another thread's
        # work on this shared connection. The RLock also permits field-event
        # methods to enter _cursor while holding their lock.
        with self._field_event_lock:
            outermost = self._cursor_depth == 0
            if outermost:
                self._cursor_rollback_only = False
            self._cursor_depth += 1
            cursor: sqlite3.Cursor | None = None
            failed = False
            try:
                cursor = self._conn.cursor()
                yield cursor
            except BaseException:
                failed = True
                self._cursor_rollback_only = True
                raise
            finally:
                try:
                    if cursor is not None:
                        cursor.close()
                except BaseException:
                    failed = True
                    self._cursor_rollback_only = True
                    raise
                finally:
                    self._cursor_depth -= 1
                    if outermost:
                        if self._cursor_rollback_only:
                            self._conn.rollback()
                            self._cursor_rollback_only = False
                            if not failed:
                                raise RuntimeError("nested cursor failure rolled back SQLite transaction")
                        else:
                            try:
                                self._conn.commit()
                            except BaseException:
                                self._conn.rollback()
                                raise

    def _init_schema(self) -> None:
        with self._cursor() as cursor:
            init_local_schema(cursor, ensure_column=self._ensure_column)

    def run_under_lock(self, fn: Callable[[], _T]) -> _T:
        """Execute a callback while holding the store's transaction lock."""
        with self._field_event_lock:
            return fn()

    def replace_database_and_reconnect(self, replace_fn: Callable[[], _T]) -> _T:
        """Close the SQLite handle under lock, run replace_fn, and reconnect cleanly."""
        with self._field_event_lock:
            if self._cursor_depth != 0:
                raise RuntimeError("cannot replace SQLite database while a transaction is active")
            old_conn = self._conn
            try:
                old_conn.rollback()
            except sqlite3.Error:
                pass
            old_conn.close()
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = Path(f"{self.db_path}{suffix}")
                if sidecar.exists() and not sidecar.is_symlink():
                    try:
                        sidecar.unlink()
                    except OSError:
                        pass
            try:
                result = replace_fn()
            finally:
                assert_no_pending_restore(self.db_path)
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
                self._conn.row_factory = sqlite3.Row
                self._init_schema()
                self.db_path.chmod(0o600)
            return result

    def _ensure_column(self, cursor: sqlite3.Cursor, table_name: str, column_name: str, column_type: str) -> None:
        columns = {row["name"] for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()}
        if column_name not in columns:
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex}"

    @staticmethod
    def _new_uuid() -> str:
        return str(uuid.uuid4())

    def _row_to_dict(self, row: sqlite3.Row | None) -> dict[str, Any]:
        return {} if row is None else dict(row)
