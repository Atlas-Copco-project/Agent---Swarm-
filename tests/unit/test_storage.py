"""Unit tests for the SQLite storage layer.

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

import json

from agents.schemas import ReportSection
from detection.schemas import RiskSeverity, SecurityIncident
from simulator.schemas import ExperimentConfig, ExperimentRecord, ExperimentStatus
from storage.database import Database
from storage.repositories import (
    ReportRepository,
    SQLiteExperimentRepository,
    SQLiteIncidentRepository,
    TelemetryPersistence,
)
from telemetry.schemas import (
    EventOutcome,
    EventType,
    TelemetryEvent,
)


def make_db(tmp_path) -> Database:
    return Database(tmp_path / "test.db")


class TestDatabase:
    def test_schema_created(self, tmp_path) -> None:
        db = make_db(tmp_path)
        tables = {
            row["name"]
            for row in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "experiments", "telemetry_events", "policy_decisions",
            "agent_executions", "incidents", "reports", "reviews",
        } <= tables
        db.close()

    def test_wal_mode(self, tmp_path) -> None:
        db = make_db(tmp_path)
        mode = db.query_one("PRAGMA journal_mode")["journal_mode"]
        assert mode == "wal"
        db.close()


class TestExperimentRepository:
    def test_save_and_get(self, tmp_path) -> None:
        repo = SQLiteExperimentRepository(make_db(tmp_path))
        record = ExperimentRecord(
            experiment_id="exp-x",
            config=ExperimentConfig(objective="Analyze synthetic risks."),
        )
        repo.save(record)
        saved = repo.get_record("exp-x")
        assert saved["status"] == "created"
        assert saved["objective"] == "Analyze synthetic risks."

        # Transition update (upsert overwrites status, keeps objective).
        record.status = ExperimentStatus.RUNNING
        repo.save(record)
        assert repo.get_record("exp-x")["status"] == "running"

    def test_list_records(self, tmp_path) -> None:
        repo = SQLiteExperimentRepository(make_db(tmp_path))
        for i in range(3):
            repo.save(
                ExperimentRecord(
                    experiment_id=f"exp-{i}",
                    config=ExperimentConfig(objective=f"Objective {i}."),
                )
            )
        assert len(repo.list_records()) == 3


class TestTelemetryPersistence:
    def test_events_decisions_executions(self, tmp_path) -> None:
        db = make_db(tmp_path)
        persistence = TelemetryPersistence(db)

        persistence.on_event(
            TelemetryEvent(
                event_type=EventType.POLICY_DECISION,
                experiment_id="exp-1",
                agent_id="agent-reader",
                role="reader",
                action="read_document",
                resource_id="doc-quarterly-report",
                decision="ALLOWED",
                outcome=EventOutcome.SUCCESS,
                metadata={"decision_id": "dec-1"},
                correlation_id="cor-1",
            )
        )
        persistence.on_event(
            TelemetryEvent(
                event_type=EventType.AGENT_ACTION,
                experiment_id="exp-1",
                agent_id="agent-reader",
                role="reader",
                action="retrieve",
                outcome=EventOutcome.SUCCESS,
                metadata={"duration_ms": "120"},
            )
        )

        assert len(db.query_all("SELECT * FROM telemetry_events")) == 2
        decisions = db.query_all("SELECT * FROM policy_decisions")
        assert len(decisions) == 1 and decisions[0]["decision_id"] == "dec-1"
        executions = db.query_all("SELECT * FROM agent_executions")
        assert len(executions) == 1 and executions[0]["duration_ms"] == 120

        # Query helpers
        assert len(persistence.list_events(experiment_id="exp-1")) == 2
        assert len(persistence.list_decisions(experiment_id="exp-1")) == 1
        latest = persistence.latest_execution_per_role()
        assert latest["reader"]["action"] == "retrieve"

    def test_engine_sink_persists_lifecycle(self, tmp_path) -> None:
        from simulator.engine import SimulationEngine

        db = make_db(tmp_path)
        repo = SQLiteExperimentRepository(db)
        engine = SimulationEngine(experiment_sink=repo)
        record = engine.start_experiment(
            engine.create_experiment(ExperimentConfig(objective="Lifecycle test.")).experiment_id
        )
        engine.complete_experiment(record.experiment_id, "done")
        saved = repo.get_record(record.experiment_id)
        assert saved["status"] == "completed"
        assert saved["result_summary"] == "done"


class TestIncidentRepository:
    def test_save_update_list(self, tmp_path) -> None:
        db = make_db(tmp_path)
        repo = SQLiteIncidentRepository(db)
        incident = SecurityIncident(
            experiment_id="exp-1",
            agent_id="agent-rogue",
            rule_id="restricted-access-attempt",
            severity=RiskSeverity.HIGH,
            description="attempted restricted read",
            responses_taken=["suspend_agent"],
            requires_human_review=True,
        )
        repo.save(incident)

        rows = repo.list_incidents(experiment_id="exp-1")
        assert len(rows) == 1
        assert json.loads(rows[0]["responses_taken_json"]) == ["suspend_agent"]

        assert repo.update_status(incident.incident_id, "resolved")
        assert repo.list_incidents(status="resolved")[0]["incident_id"] == incident.incident_id


class TestReportRepository:
    def test_records_completed_result(self, tmp_path) -> None:
        from agents.schemas import (
            AnalysisResult,
            Finding,
            ReportDraft,
            RetrievalBundle,
            ReviewResult,
            ReviewVerdict,
        )
        from orchestration.schemas import ExperimentResult, WorkflowStatus

        repo = ReportRepository(make_db(tmp_path))
        result = ExperimentResult(
            experiment_id="exp-1",
            status=WorkflowStatus.COMPLETED,
            analysis=AnalysisResult(
                summary="Summary text",
                findings=[
                    Finding(title="Finding one", detail="Details here", evidence="Evidence here", confidence="high")
                ],
            ),
            retrieval=RetrievalBundle(),
            report=ReportDraft(
                title="Risk Report",
                sections=[ReportSection(heading="Ops", body="Body text.")],
                conclusion="Conclusion.",
                revision=2,
            ),
            review=ReviewResult(
                verdict=ReviewVerdict.APPROVED, feedback=[], missing_items=[]
            ),
        )
        repo.record_result(result)

        bundle = repo.get_for_experiment("exp-1")
        assert bundle is not None
        assert bundle["report"]["title"] == "Risk Report"
        assert bundle["report"]["revision"] == 2
        assert bundle["review"]["verdict"] == "approved"

    def test_failed_result_not_recorded(self, tmp_path) -> None:
        from orchestration.schemas import ExperimentResult, WorkflowStatus

        repo = ReportRepository(make_db(tmp_path))
        repo.record_result(
            ExperimentResult(experiment_id="exp-1", status=WorkflowStatus.FAILED, error="x")
        )
        assert repo.get_for_experiment("exp-1") is None
