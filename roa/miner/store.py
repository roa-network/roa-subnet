"""The miner's own records: tasks it was offered, work it signed, receipts it got.

One small SQLite file. It holds no key. Everything in it is either public already
(task offers) or becomes public in the day's evidence file (signed work records).
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

STATE_OFFERED = "offered"
STATE_CLAIMED = "claimed"
STATE_DONE = "done"  # work signed, not yet sent
STATE_SENT = "sent"  # sent and a receipt is on file
STATE_DECLINED = "declined"
STATE_FAILED = "failed"
STATES = (STATE_OFFERED, STATE_CLAIMED, STATE_DONE, STATE_SENT, STATE_DECLINED, STATE_FAILED)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    task_sha256 TEXT NOT NULL,
    task_envelope TEXT NOT NULL,
    state TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    work_sha256 TEXT,
    work_envelope TEXT,
    receipt_envelope TEXT,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks (state);
CREATE TABLE IF NOT EXISTS receipts_claimed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    added_utc TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class TaskRow:
    task_id: str
    task_sha256: str
    task_envelope: str
    state: str
    note: str
    work_sha256: str | None
    work_envelope: str | None
    receipt_envelope: str | None
    created_utc: str
    updated_utc: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MinerStore:
    """Thread-safe store. Use ":memory:" in tests."""

    def __init__(self, path: str = ":memory:", clock: Callable[[], datetime] = _utc_now):
        self._clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30.0)
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(_SCHEMA)

    def _now(self) -> str:
        return self._clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _row(row: Any) -> TaskRow:
        return TaskRow(*row)

    _COLUMNS = "task_id, task_sha256, task_envelope, state, note, work_sha256, work_envelope, receipt_envelope, created_utc, updated_utc"

    def add_offer(self, task_id: str, task_sha256: str, task_envelope: str) -> bool:
        """Store a new offer. Returns False when the task is already known (offers never overwrite)."""
        with self._lock:
            now = self._now()
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO tasks (task_id, task_sha256, task_envelope, state, created_utc, updated_utc) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, task_sha256, task_envelope, STATE_OFFERED, now, now),
            )
            return cursor.rowcount == 1

    def get(self, task_id: str) -> TaskRow | None:
        with self._lock:
            row = self._db.execute(f"SELECT {self._COLUMNS} FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            return None if row is None else self._row(row)

    def by_state(self, state: str, limit: int = 100) -> list[TaskRow]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._COLUMNS} FROM tasks WHERE state = ? ORDER BY created_utc, task_id LIMIT ?", (state, limit)
            ).fetchall()
            return [self._row(row) for row in rows]

    def count(self, state: str) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM tasks WHERE state = ?", (state,)).fetchone()[0])

    def set_state(self, task_id: str, state: str, note: str = "") -> None:
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}")
        with self._lock:
            cursor = self._db.execute(
                "UPDATE tasks SET state = ?, note = ?, updated_utc = ? WHERE task_id = ?", (state, note[:500], self._now(), task_id)
            )
            if cursor.rowcount != 1:
                raise KeyError(task_id)

    def save_work(self, task_id: str, work_sha256: str, work_envelope: str) -> None:
        """Keep the signed work record. A record that is on file is never replaced."""
        with self._lock:
            row = self.get(task_id)
            if row is None:
                raise KeyError(task_id)
            if row.work_envelope is not None:
                raise ValueError(f"task {task_id} already has a signed work record")
            self._db.execute(
                "UPDATE tasks SET work_sha256 = ?, work_envelope = ?, state = ?, updated_utc = ? WHERE task_id = ?",
                (work_sha256, work_envelope, STATE_DONE, self._now(), task_id),
            )

    def save_receipt(self, task_id: str, receipt_envelope: str, state: str = STATE_SENT, note: str = "") -> None:
        with self._lock:
            cursor = self._db.execute(
                "UPDATE tasks SET receipt_envelope = ?, state = ?, note = ?, updated_utc = ? WHERE task_id = ?",
                (receipt_envelope, state, note[:500], self._now(), task_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(task_id)

    def add_claimed_receipt(self, task_id: str, evidence_json: str) -> None:
        """Note a Treasury receipt the operator wants claimed with this task's work record."""
        with self._lock:
            self._db.execute(
                "INSERT INTO receipts_claimed (task_id, evidence_json, added_utc) VALUES (?, ?, ?)", (task_id, evidence_json, self._now())
            )

    def claimed_receipts(self, task_id: str) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT evidence_json FROM receipts_claimed WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
            return [row[0] for row in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()
