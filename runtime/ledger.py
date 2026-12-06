"""SQLite-backed execution ledger for Verge telemetry and trace replay."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional


LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS execution_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    workflow TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    subsystem TEXT NOT NULL,
    operation TEXT NOT NULL,
    params_json TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('ok', 'error')),
    error_code TEXT,
    error_message TEXT,
    latency_ms REAL NOT NULL,
    timestamp TEXT NOT NULL,
    step_index INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exec_events_run ON execution_events(run_id, step_index, id);
CREATE INDEX IF NOT EXISTS idx_exec_events_workflow ON execution_events(workflow, id);
"""


class ExecutionLedger:
    """Thread-safe SQLite execution telemetry store."""

    def __init__(
        self,
        db_path: str | Path = "data/verge.db",
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._on_event = on_event
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(LEDGER_SCHEMA_SQL)
                conn.commit()
            finally:
                conn.close()

    def record(
        self,
        *,
        run_id: str,
        workflow: str,
        worker_id: str,
        subsystem: str,
        operation: str,
        params: Optional[dict[str, Any]] = None,
        outcome: str = "ok",
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        latency_ms: float = 0.0,
        step_index: int = 0,
        timestamp: Optional[str] = None,
    ) -> dict[str, Any]:
        """Persist a structured execution event and return it as a dict."""
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        params_json = json.dumps(params or {}, sort_keys=True, default=str)

        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO execution_events (
                        run_id, workflow, worker_id, subsystem, operation, params_json,
                        outcome, error_code, error_message, latency_ms, timestamp, step_index
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        workflow,
                        worker_id,
                        subsystem,
                        operation,
                        params_json,
                        outcome,
                        error_code,
                        error_message,
                        round(float(latency_ms), 2),
                        ts,
                        int(step_index),
                    ),
                )
                event_id = cur.lastrowid
                conn.commit()
            finally:
                conn.close()

        event = {
            "id": event_id,
            "run_id": run_id,
            "workflow": workflow,
            "worker_id": worker_id,
            "subsystem": subsystem,
            "operation": operation,
            "params_json": params_json,
            "params": params or {},
            "outcome": outcome,
            "error_code": error_code,
            "error_message": error_message,
            "latency_ms": round(float(latency_ms), 2),
            "timestamp": ts,
            "step_index": int(step_index),
        }
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                pass
        return event

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["params"] = json.loads(d["params_json"])
        except Exception:
            d["params"] = {}
        return d

    def get_run(self, run_id: str) -> list[dict[str, Any]]:
        """Return all events for a run ordered by step_index and insertion order."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM execution_events WHERE run_id = ? ORDER BY step_index ASC, id ASC",
                    (run_id,),
                ).fetchall()
            finally:
                conn.close()
        return [self._row_to_dict(r) for r in rows]

    def get_last_healthy_run(
        self, workflow: str, exclude_run_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Return events for the most recent completely successful run of a workflow."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT run_id, MAX(id) AS last_id,
                           SUM(CASE WHEN outcome = 'error' THEN 1 ELSE 0 END) AS err_count
                    FROM execution_events
                    WHERE workflow = ?
                    GROUP BY run_id
                    HAVING err_count = 0
                    ORDER BY last_id DESC
                    """,
                    (workflow,),
                ).fetchall()
            finally:
                conn.close()

        for row in rows:
            if exclude_run_id and row["run_id"] == exclude_run_id:
                continue
            return self.get_run(row["run_id"])
        return []

    def get_recent_runs(self, limit: int = 15) -> list[dict[str, Any]]:
        """Return summaries of recent execution runs."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT run_id, workflow, worker_id,
                           COUNT(*) AS step_count,
                           SUM(CASE WHEN outcome = 'error' THEN 1 ELSE 0 END) AS error_count,
                           ROUND(SUM(latency_ms), 2) AS total_latency_ms,
                           MIN(timestamp) AS started_at,
                           MAX(timestamp) AS ended_at,
                           MAX(id) AS last_id
                    FROM execution_events
                    GROUP BY run_id
                    ORDER BY last_id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in rows]

    def clear(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM execution_events")
                conn.commit()
            finally:
                conn.close()
