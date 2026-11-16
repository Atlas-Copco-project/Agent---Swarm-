"""SQLite database access for AgentSwarm.

Design rules:
    * Database access lives HERE and in the repositories only - never in
      agents, executors or the gateway (they receive injected sinks).
    * A single connection guarded by a re-entrant lock is sufficient for the
      simulation scale; WAL mode keeps readers and the writer unblocked.
    * PostgreSQL migration later: implement the same repository methods on a
      different Database class - call sites do not change.

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id   TEXT PRIMARY KEY,
    objective       TEXT NOT NULL,
    status          TEXT NOT NULL,
    config_json     TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    result_summary  TEXT,
    error           TEXT
);

CREATE TABLE IF NOT EXISTS telemetry_events (
    event_id        TEXT PRIMARY KEY,
    event_type      TEXT NOT NULL,
    experiment_id   TEXT,
    correlation_id  TEXT,
    agent_id        TEXT,
    role            TEXT,
    action          TEXT,
    resource_id     TEXT,
    decision        TEXT,
    outcome         TEXT,
    reason          TEXT,
    error           TEXT,
    metadata_json   TEXT,
    timestamp       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_telemetry_experiment
    ON telemetry_events (experiment_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_telemetry_type
    ON telemetry_events (event_type, timestamp);

-- Policy decisions are the audit trail: the subset of telemetry events that
-- record an authorization decision. Kept in a dedicated table so audit
-- queries never scan the full event stream.
CREATE TABLE IF NOT EXISTS policy_decisions (
    decision_id     TEXT PRIMARY KEY,
    event_id        TEXT NOT NULL,
    experiment_id   TEXT,
    agent_id        TEXT,
    role            TEXT,
    action          TEXT,
    resource_id     TEXT,
    decision        TEXT NOT NULL,
    reason          TEXT,
    correlation_id  TEXT,
    timestamp       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_experiment
    ON policy_decisions (experiment_id, timestamp);

CREATE TABLE IF NOT EXISTS agent_executions (
    execution_id    TEXT PRIMARY KEY,
    experiment_id   TEXT,
    agent_id        TEXT,
    role            TEXT,
    action          TEXT,
    outcome         TEXT,
    reason          TEXT,
    correlation_id  TEXT,
    duration_ms     INTEGER,
    timestamp       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_executions_experiment
    ON agent_executions (experiment_id, timestamp);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id             TEXT PRIMARY KEY,
    experiment_id           TEXT,
    agent_id                TEXT,
    rule_id                 TEXT NOT NULL,
    severity                TEXT NOT NULL,
    description             TEXT NOT NULL,
    evidence_event_ids_json TEXT NOT NULL,
    responses_taken_json    TEXT NOT NULL,
    requires_human_review   INTEGER NOT NULL,
    status                  TEXT NOT NULL,
    created_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_experiment
    ON incidents (experiment_id, created_at);

CREATE TABLE IF NOT EXISTS reports (
    report_id       TEXT PRIMARY KEY,
    experiment_id   TEXT NOT NULL,
    title           TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    sections_json   TEXT NOT NULL,
    conclusion      TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id       TEXT PRIMARY KEY,
    experiment_id   TEXT NOT NULL,
    verdict         TEXT NOT NULL,
    feedback_json   TEXT NOT NULL,
    missing_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
"""


class Database:
    """Thin, thread-safe SQLite wrapper owning the schema."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._path), check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            # WAL: readers do not block the writer and vice versa.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @property
    def path(self) -> Path:
        return self._path

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query_all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
