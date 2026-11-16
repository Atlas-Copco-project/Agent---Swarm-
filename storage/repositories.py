"""SQLite repositories: the only SQL in the project outside database.py.

Each repository implements a narrow interface consumed by platform services:
    * SQLiteExperimentRepository  <- engine's experiment sink
    * TelemetryPersistence        <- collector subscriber (events + audit + executions)
    * SQLiteIncidentRepository    <- incident store sink
    * ReportRepository            <- runner's result recorder

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from agents.schemas import ReportDraft, ReviewResult
from detection.schemas import SecurityIncident
from orchestration.schemas import ExperimentResult
from simulator.schemas import ExperimentRecord
from storage.database import Database
from telemetry.schemas import EventType, TelemetryEvent


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class SQLiteExperimentRepository:
    """Upsert-style persistence for experiment lifecycle state.

    Implements the engine's experiment-sink interface (callable).
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def __call__(self, record: ExperimentRecord) -> None:
        self.save(record)

    def save(self, record: ExperimentRecord) -> None:
        self._db.execute(
            """
            INSERT INTO experiments (
                experiment_id, objective, status, config_json, created_at,
                started_at, finished_at, result_summary, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(experiment_id) DO UPDATE SET
                status=excluded.status,
                started_at=excluded.started_at,
                finished_at=excluded.finished_at,
                result_summary=excluded.result_summary,
                error=excluded.error
            """,
            (
                record.experiment_id,
                record.config.objective,
                record.status.value,
                record.config.model_dump_json(),
                _iso(record.created_at),
                _iso(record.started_at),
                _iso(record.finished_at),
                record.result_summary,
                record.error,
            ),
        )

    def list_records(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT * FROM experiments ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in rows]

    def get_record(self, experiment_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM experiments WHERE experiment_id = ?", (experiment_id,)
        )
        return dict(row) if row else None


class TelemetryPersistence:
    """Collector subscriber: telemetry events, audit decisions, executions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def on_event(self, event: TelemetryEvent) -> None:
        self._insert_event(event)
        if event.event_type is EventType.POLICY_DECISION:
            self._insert_decision(event)
        elif event.event_type is EventType.AGENT_ACTION:
            self._insert_execution(event)

    def _insert_event(self, event: TelemetryEvent) -> None:
        self._db.execute(
            """
            INSERT OR IGNORE INTO telemetry_events (
                event_id, event_type, experiment_id, correlation_id, agent_id,
                role, action, resource_id, decision, outcome, reason, error,
                metadata_json, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.event_type.value,
                event.experiment_id,
                event.correlation_id,
                event.agent_id,
                event.role,
                event.action,
                event.resource_id,
                event.decision,
                event.outcome.value if event.outcome else None,
                event.reason,
                event.error,
                json.dumps(event.metadata) if event.metadata else None,
                _iso(event.timestamp),
            ),
        )

    def _insert_decision(self, event: TelemetryEvent) -> None:
        decision_id = (event.metadata or {}).get("decision_id") or event.event_id
        self._db.execute(
            """
            INSERT OR IGNORE INTO policy_decisions (
                decision_id, event_id, experiment_id, agent_id, role, action,
                resource_id, decision, reason, correlation_id, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                event.event_id,
                event.experiment_id,
                event.agent_id,
                event.role,
                event.action,
                event.resource_id,
                event.decision,
                event.reason,
                event.correlation_id,
                _iso(event.timestamp),
            ),
        )

    def _insert_execution(self, event: TelemetryEvent) -> None:
        duration_ms = (event.metadata or {}).get("duration_ms")
        self._db.execute(
            """
            INSERT OR IGNORE INTO agent_executions (
                execution_id, experiment_id, agent_id, role, action, outcome,
                reason, correlation_id, duration_ms, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.experiment_id,
                event.agent_id,
                event.role,
                event.action,
                event.outcome.value if event.outcome else None,
                event.reason,
                event.correlation_id,
                int(duration_ms) if duration_ms else None,
                _iso(event.timestamp),
            ),
        )

    # --- query helpers used by the backend ----------------------------------

    def list_events(
        self,
        *,
        experiment_id: str | None = None,
        event_type: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM telemetry_events WHERE 1=1"
        params: list[Any] = []
        if experiment_id:
            sql += " AND experiment_id = ?"
            params.append(experiment_id)
        if event_type:
            sql += " AND event_type = ?"
            params.append(event_type)
        sql += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        return [dict(row) for row in self._db.query_all(sql, tuple(params))]

    def list_decisions(
        self, *, experiment_id: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM policy_decisions WHERE 1=1"
        params: list[Any] = []
        if experiment_id:
            sql += " AND experiment_id = ?"
            params.append(experiment_id)
        sql += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        return [dict(row) for row in self._db.query_all(sql, tuple(params))]

    def latest_execution_per_role(self) -> dict[str, dict[str, Any]]:
        """Most recent agent execution for each role (agent-status API)."""
        rows = self._db.query_all(
            """
            SELECT ae.* FROM agent_executions ae
            JOIN (
                SELECT role, MAX(timestamp) AS max_ts
                FROM agent_executions GROUP BY role
            ) latest ON ae.role = latest.role AND ae.timestamp = latest.max_ts
            """
        )
        return {row["role"]: dict(row) for row in rows}


class SQLiteIncidentRepository:
    """Incident-store sink (callable) plus query helpers for the incident API."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def __call__(self, incident: SecurityIncident) -> None:
        self.save(incident)

    def save(self, incident: SecurityIncident) -> None:
        self._db.execute(
            """
            INSERT OR IGNORE INTO incidents (
                incident_id, experiment_id, agent_id, rule_id, severity,
                description, evidence_event_ids_json, responses_taken_json,
                requires_human_review, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident.incident_id,
                incident.experiment_id,
                incident.agent_id,
                incident.rule_id,
                incident.severity.value,
                incident.description,
                json.dumps(incident.evidence_event_ids),
                json.dumps(incident.responses_taken),
                int(incident.requires_human_review),
                incident.status.value,
                _iso(incident.created_at),
            ),
        )

    def update_status(self, incident_id: str, status: str) -> bool:
        cursor = self._db.execute(
            "UPDATE incidents SET status = ? WHERE incident_id = ?",
            (status, incident_id),
        )
        return cursor.rowcount > 0

    def list_incidents(
        self,
        *,
        experiment_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM incidents WHERE 1=1"
        params: list[Any] = []
        if experiment_id:
            sql += " AND experiment_id = ?"
            params.append(experiment_id)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        return [dict(row) for row in self._db.query_all(sql, tuple(params))]


class ReportRepository:
    """Persists final reports and reviews when a workflow completes."""

    def __init__(self, db: Database) -> None:
        self._db = db
        import uuid

        self._uuid = uuid

    def record_result(self, result: ExperimentResult) -> None:
        if result.status.value != "completed" or result.report is None:
            return
        report: ReportDraft = result.report
        self._db.execute(
            """
            INSERT OR IGNORE INTO reports (
                report_id, experiment_id, title, revision, sections_json,
                conclusion, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"rep-{self._uuid.uuid4().hex[:12]}",
                result.experiment_id,
                report.title,
                report.revision,
                json.dumps([section.model_dump(mode="json") for section in report.sections]),
                report.conclusion,
                datetime.now().isoformat(),
            ),
        )
        if result.review is not None:
            review: ReviewResult = result.review
            self._db.execute(
                """
                INSERT OR IGNORE INTO reviews (
                    review_id, experiment_id, verdict, feedback_json,
                    missing_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rev-{self._uuid.uuid4().hex[:12]}",
                    result.experiment_id,
                    review.verdict.value,
                    json.dumps(review.feedback),
                    json.dumps(review.missing_items),
                    datetime.now().isoformat(),
                ),
            )

    def get_for_experiment(self, experiment_id: str) -> dict[str, Any] | None:
        report = self._db.query_one(
            "SELECT * FROM reports WHERE experiment_id = ? ORDER BY created_at DESC LIMIT 1",
            (experiment_id,),
        )
        review = self._db.query_one(
            "SELECT * FROM reviews WHERE experiment_id = ? ORDER BY created_at DESC LIMIT 1",
            (experiment_id,),
        )
        if report is None and review is None:
            return None
        return {
            "report": dict(report) if report else None,
            "review": dict(review) if review else None,
        }
