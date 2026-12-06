"""Scoped key-value state store keyed by (worker_id, workflow_id, key)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


STORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS worker_state (
    worker_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    state_key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (worker_id, workflow_id, state_key)
);
"""


class ScopedStore:
    """SQLite-backed key-value store isolated by worker_id + workflow_id."""

    def __init__(self, db_path: str | Path = "data/verge.db") -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(STORE_SCHEMA_SQL)
                conn.commit()
            finally:
                conn.close()

    def put(self, worker_id: str, workflow_id: str, key: str, value: Any) -> dict[str, Any]:
        ts = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(value, default=str)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO worker_state (worker_id, workflow_id, state_key, value_json, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(worker_id, workflow_id, state_key)
                    DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (worker_id, workflow_id, key, payload, ts),
                )
                conn.commit()
            finally:
                conn.close()
        return {"worker_id": worker_id, "workflow_id": workflow_id, "key": key, "value": value, "updated_at": ts}

    def get(self, worker_id: str, workflow_id: str, key: str) -> Optional[Any]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT value_json FROM worker_state WHERE worker_id = ? AND workflow_id = ? AND state_key = ?",
                    (worker_id, workflow_id, key),
                ).fetchone()
            finally:
                conn.close()
        if row is None:
            return None
        return json.loads(row["value_json"])

    def list_entries(self, worker_id: str, workflow_id: str) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT state_key, value_json FROM worker_state WHERE worker_id = ? AND workflow_id = ?",
                    (worker_id, workflow_id),
                ).fetchall()
            finally:
                conn.close()
        return {r["state_key"]: json.loads(r["value_json"]) for r in rows}

    def clear(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM worker_state")
                conn.commit()
            finally:
                conn.close()
