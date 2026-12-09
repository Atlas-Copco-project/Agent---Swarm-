"""QA unit tests for SQLite Storage (Database and all four repositories).

Covers the 8 scenarios requested for Storage QA:
    1. Duplicate experiment, incident, and report records
    2. Interrupted multi-table transactions and rollback
    3. Concurrent database writes
    4. Database close and reopen with data recovery
    5. Invalid data and type validation
    6. Foreign-key and referential integrity
    7. Database initialization and schema consistency
    8. Repository behaviour when database operations fail

Uses isolated tmp_path SQLite databases and preserves the 148-test baseline.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from agents.schemas import (
    AnalysisResult,
    Finding,
    ReportDraft,
    ReportSection,
    RetrievalBundle,
    ReviewResult,
    ReviewVerdict,
)
from backend.app import create_app
from composition import build_platform
from fastapi.testclient import TestClient
from detection.incident_store import IncidentStore
from detection.schemas import IncidentStatus, RiskSeverity, SecurityIncident
from orchestration.schemas import ExperimentResult, WorkflowStatus
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig, ExperimentRecord, ExperimentStatus
from storage.database import SCHEMA_VERSION, Database
from storage.repositories import (
    ReportRepository,
    SQLiteExperimentRepository,
    SQLiteIncidentRepository,
    TelemetryPersistence,
)
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent


def make_completed_result(experiment_id: str, title: str = "Risk Report") -> ExperimentResult:
    return ExperimentResult(
        experiment_id=experiment_id,
        status=WorkflowStatus.COMPLETED,
        analysis=AnalysisResult(
            summary="Summary of findings.",
            findings=[
                Finding(
                    title="Backlog growth",
                    detail="Maintenance backlog grew 12%.",
                    evidence="maintenance backlog up 12%",
                    confidence="high",
                )
            ],
        ),
        retrieval=RetrievalBundle(),
        report=ReportDraft(
            title=title,
            sections=[ReportSection(heading="Operations", body="Availability 94.2%.")],
            conclusion="Moderate operational risk.",
            revision=1,
        ),
        review=ReviewResult(
            verdict=ReviewVerdict.APPROVED,
            feedback=[],
            missing_items=[],
        ),
    )


def make_incident(
    experiment_id: str = "exp-1",
    incident_id: str | None = None,
) -> SecurityIncident:
    kwargs: dict = {
        "experiment_id": experiment_id,
        "agent_id": "agent-reader",
        "rule_id": "restricted-access-attempt",
        "severity": RiskSeverity.HIGH,
        "description": "Attempted restricted read.",
        "responses_taken": ["suspend_agent"],
        "requires_human_review": True,
    }
    if incident_id is not None:
        kwargs["incident_id"] = incident_id
    return SecurityIncident(**kwargs)


class TestStorageQA:
    def test_duplicate_experiment_incident_and_report_records(self, tmp_path) -> None:
        """QA-STR-001: Saving an existing experiment updates lifecycle fields
        without duplicating rows; saving a duplicate incident is idempotent;
        re-recording a completed ExperimentResult for the same experiment_id
        must not create duplicate report/review rows.
        """
        db = Database(tmp_path / "dup.db")
        try:
            exp_repo = SQLiteExperimentRepository(db)
            inc_repo = SQLiteIncidentRepository(db)
            rep_repo = ReportRepository(db)

            # Duplicate experiment save -> upsert (1 row, updated status).
            record = ExperimentRecord(
                experiment_id="exp-dup-1",
                config=ExperimentConfig(objective="Original objective."),
            )
            exp_repo.save(record)
            record.status = ExperimentStatus.RUNNING
            exp_repo.save(record)
            assert len(exp_repo.list_records()) == 1
            assert exp_repo.get_record("exp-dup-1")["status"] == "running"  # type: ignore[index]

            # Duplicate incident save -> INSERT OR IGNORE (1 row).
            incident = make_incident(experiment_id="exp-dup-1", incident_id="inc-dup-1")
            inc_repo.save(incident)
            inc_repo.save(incident)
            assert len(inc_repo.list_incidents(experiment_id="exp-dup-1")) == 1

            # Duplicate completed result -> should stay 1 report & 1 review per experiment.
            result = make_completed_result("exp-dup-1")
            rep_repo.record_result(result)
            rep_repo.record_result(result)

            report_rows = db.query_all(
                "SELECT * FROM reports WHERE experiment_id = ?", ("exp-dup-1",)
            )
            review_rows = db.query_all(
                "SELECT * FROM reviews WHERE experiment_id = ?", ("exp-dup-1",)
            )
            assert len(report_rows) == 1
            assert len(review_rows) == 1
        finally:
            db.close()

    def test_interrupted_multi_table_transactions_rollback(self, tmp_path, monkeypatch) -> None:
        """QA-STR-002: If the second SQL insert fails during a multi-table
        operation (TelemetryPersistence.on_event or ReportRepository.record_result),
        the operation must roll back atomically leaving zero orphaned rows.
        """
        db = Database(tmp_path / "tx.db")
        try:
            exp_repo = SQLiteExperimentRepository(db)
            exp_repo.save(
                ExperimentRecord(
                    experiment_id="exp-tx-1",
                    config=ExperimentConfig(objective="Transaction test."),
                )
            )

            # Part A: Interrupt TelemetryPersistence.on_event on 2nd statement (policy_decisions).
            persistence = TelemetryPersistence(db)
            original_execute = db.execute
            call_count = 0

            def fail_on_second(sql: str, params=()):
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    raise sqlite3.OperationalError("simulated failure on 2nd statement")
                return original_execute(sql, params)

            monkeypatch.setattr(db, "execute", fail_on_second)
            with pytest.raises(sqlite3.OperationalError):
                persistence.on_event(
                    TelemetryEvent(
                        event_type=EventType.POLICY_DECISION,
                        experiment_id="exp-tx-1",
                        decision="ALLOWED",
                        outcome=EventOutcome.SUCCESS,
                        metadata={"decision_id": "dec-tx-1"},
                    )
                )
            monkeypatch.setattr(db, "execute", original_execute)

            assert len(db.query_all("SELECT * FROM telemetry_events")) == 0
            assert len(db.query_all("SELECT * FROM policy_decisions")) == 0

            # Part B: Interrupt ReportRepository.record_result on 2nd statement (reviews).
            rep_repo = ReportRepository(db)
            call_count = 0
            monkeypatch.setattr(db, "execute", fail_on_second)
            with pytest.raises(sqlite3.OperationalError):
                rep_repo.record_result(make_completed_result("exp-tx-1"))
            monkeypatch.setattr(db, "execute", original_execute)

            assert len(db.query_all("SELECT * FROM reports")) == 0
            assert len(db.query_all("SELECT * FROM reviews")) == 0
        finally:
            db.close()

    def test_concurrent_database_writes(self, tmp_path) -> None:
        """QA-STR-003: Concurrent writes and reads across 8 threads on a single
        Database instance (RLock + WAL) complete without OperationalError or
        lost records.
        """
        db = Database(tmp_path / "concurrent.db")
        try:
            exp_repo = SQLiteExperimentRepository(db)
            persistence = TelemetryPersistence(db)
            inc_repo = SQLiteIncidentRepository(db)

            def worker(tid: int) -> None:
                for i in range(5):
                    exp_id = f"exp-c-{tid}-{i}"
                    exp_repo.save(
                        ExperimentRecord(
                            experiment_id=exp_id,
                            config=ExperimentConfig(objective=f"Concurrent {tid}-{i}"),
                        )
                    )
                    persistence.on_event(
                        TelemetryEvent(
                            event_id=f"evt-c-{tid}-{i}-1",
                            event_type=EventType.POLICY_DECISION,
                            experiment_id=exp_id,
                            decision="ALLOWED",
                            outcome=EventOutcome.SUCCESS,
                            metadata={"decision_id": f"dec-c-{tid}-{i}"},
                        )
                    )
                    persistence.on_event(
                        TelemetryEvent(
                            event_id=f"evt-c-{tid}-{i}-2",
                            event_type=EventType.AGENT_ACTION,
                            experiment_id=exp_id,
                            role="analyst",
                            action="analyze",
                            outcome=EventOutcome.SUCCESS,
                            metadata={"duration_ms": "15"},
                        )
                    )
                    inc_repo.save(
                        make_incident(experiment_id=exp_id, incident_id=f"inc-c-{tid}-{i}")
                    )
                    _ = exp_repo.list_records(limit=10)
                    _ = persistence.list_events(experiment_id=exp_id)

            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(worker, t) for t in range(8)]
                for fut in futures:
                    fut.result()

            assert len(exp_repo.list_records(limit=100)) == 40
            assert len(persistence.list_events(limit=200)) == 80
            assert len(persistence.list_decisions(limit=100)) == 40
            assert len(db.query_all("SELECT * FROM agent_executions")) == 40
            assert len(inc_repo.list_incidents(limit=100)) == 40
        finally:
            db.close()

    def test_database_close_and_reopen_recovery(self, tmp_path) -> None:
        """QA-STR-004: Closing and reopening the same SQLite database file
        recovers all persisted experiments, telemetry events, policy decisions,
        executions, incidents, reports, reviews, and schema_meta.
        """
        db_path = tmp_path / "recover.db"
        db1 = Database(db_path)
        try:
            exp_repo = SQLiteExperimentRepository(db1)
            persistence = TelemetryPersistence(db1)
            inc_repo = SQLiteIncidentRepository(db1)
            rep_repo = ReportRepository(db1)

            record = ExperimentRecord(
                experiment_id="exp-rec-1",
                config=ExperimentConfig(objective="Recovery test."),
                status=ExperimentStatus.COMPLETED,
                result_summary="approved",
            )
            exp_repo.save(record)
            persistence.on_event(
                TelemetryEvent(
                    event_id="evt-rec-1",
                    event_type=EventType.POLICY_DECISION,
                    experiment_id="exp-rec-1",
                    decision="DENIED",
                    outcome=EventOutcome.DENIED,
                    reason="sensitivity_denied",
                    metadata={"decision_id": "dec-rec-1"},
                )
            )
            inc = make_incident(experiment_id="exp-rec-1", incident_id="inc-rec-1")
            inc_repo.save(inc)
            inc_repo.update_status("inc-rec-1", IncidentStatus.RESOLVED.value)
            rep_repo.record_result(make_completed_result("exp-rec-1", title="Recovered Report"))
        finally:
            db1.close()

        db2 = Database(db_path)
        try:
            meta = db2.query_one("SELECT value FROM schema_meta WHERE key = 'version'")
            assert meta is not None and meta["value"] == str(SCHEMA_VERSION)

            exp_repo2 = SQLiteExperimentRepository(db2)
            persistence2 = TelemetryPersistence(db2)
            inc_repo2 = SQLiteIncidentRepository(db2)
            rep_repo2 = ReportRepository(db2)

            loaded_exp = exp_repo2.get_record("exp-rec-1")
            assert loaded_exp is not None
            assert loaded_exp["status"] == "completed"
            assert loaded_exp["result_summary"] == "approved"

            assert len(persistence2.list_events(experiment_id="exp-rec-1")) == 1
            assert persistence2.list_decisions(experiment_id="exp-rec-1")[0]["decision_id"] == "dec-rec-1"

            loaded_inc = inc_repo2.list_incidents(experiment_id="exp-rec-1")
            assert len(loaded_inc) == 1 and loaded_inc[0]["status"] == "resolved"

            bundle = rep_repo2.get_for_experiment("exp-rec-1")
            assert bundle is not None
            assert bundle["report"]["title"] == "Recovered Report"
            assert bundle["review"]["verdict"] == "approved"
        finally:
            db2.close()

    def test_invalid_data_and_type_validation(self, tmp_path) -> None:
        """QA-STR-005: Validates missing record queries, invalid incident status
        updates, and UTC timezone compliance on ReportRepository timestamps.
        """
        db = Database(tmp_path / "invalid.db")
        try:
            exp_repo = SQLiteExperimentRepository(db)
            inc_repo = SQLiteIncidentRepository(db)
            rep_repo = ReportRepository(db)

            assert exp_repo.get_record("exp-does-not-exist") is None
            assert rep_repo.get_for_experiment("exp-does-not-exist") is None
            assert inc_repo.update_status("inc-does-not-exist", "resolved") is False

            # ReportRepository timestamps must be timezone-aware UTC (DATABASE_SCHEMA.md).
            rep_repo.record_result(make_completed_result("exp-ts-1"))
            bundle = rep_repo.get_for_experiment("exp-ts-1")
            assert bundle is not None
            report_ts = datetime.fromisoformat(bundle["report"]["created_at"])
            review_ts = datetime.fromisoformat(bundle["review"]["created_at"])
            assert report_ts.tzinfo is not None
            assert review_ts.tzinfo is not None

            # Incident status updates should reject invalid enum strings.
            inc = make_incident(experiment_id="exp-ts-1", incident_id="inc-bad-status")
            inc_repo.save(inc)
            with pytest.raises(ValueError):
                inc_repo.update_status("inc-bad-status", "not_a_valid_status")
        finally:
            db.close()

    def test_foreign_key_and_referential_integrity(self, tmp_path) -> None:
        """QA-STR-006: PRAGMA foreign_keys is enabled and child tables
        (reports, reviews, incidents, policy_decisions) must reject orphan
        records referencing non-existent experiments.
        """
        db = Database(tmp_path / "fk.db")
        try:
            fk_row = db.query_one("PRAGMA foreign_keys")
            assert fk_row is not None and fk_row["foreign_keys"] == 1

            rep_repo = ReportRepository(db)
            with pytest.raises(sqlite3.IntegrityError):
                rep_repo.record_result(make_completed_result("exp-nonexistent-fk"))
        finally:
            db.close()

    def test_database_initialization_and_schema_consistency(self, tmp_path) -> None:
        """QA-STR-007: Database initialization creates nested parent dirs,
        enables WAL + foreign_keys, writes schema_meta version, creates all
        expected tables and indexes, and is idempotent on repeated init.
        """
        db_path = tmp_path / "nested" / "sub" / "schema.db"
        db = Database(db_path)
        try:
            assert db.path == db_path
            assert db_path.exists()

            mode = db.query_one("PRAGMA journal_mode")
            assert mode is not None and mode["journal_mode"] == "wal"

            fk = db.query_one("PRAGMA foreign_keys")
            assert fk is not None and fk["foreign_keys"] == 1

            version = db.query_one("SELECT value FROM schema_meta WHERE key = 'version'")
            assert version is not None and version["value"] == str(SCHEMA_VERSION)

            tables = {
                row["name"]
                for row in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert {
                "schema_meta",
                "experiments",
                "telemetry_events",
                "policy_decisions",
                "agent_executions",
                "incidents",
                "reports",
                "reviews",
            } <= tables

            indexes = {
                row["name"]
                for row in db.query_all("SELECT name FROM sqlite_master WHERE type='index'")
            }
            assert {
                "idx_telemetry_experiment",
                "idx_telemetry_type",
                "idx_decisions_experiment",
                "idx_executions_experiment",
                "idx_incidents_experiment",
            } <= indexes
        finally:
            db.close()

        # Idempotent re-initialization on existing file succeeds.
        db_reinit = Database(db_path)
        try:
            version2 = db_reinit.query_one("SELECT value FROM schema_meta WHERE key = 'version'")
            assert version2 is not None and version2["value"] == str(SCHEMA_VERSION)
        finally:
            db_reinit.close()

    def test_repository_behaviour_on_database_failure(self, tmp_path) -> None:
        """QA-STR-008: When the underlying SQLite connection is closed, all
        repositories fail loudly (sqlite3.ProgrammingError), while caller sinks
        (SimulationEngine, IncidentStore) isolate DB failures without crashing;
        opening a Database over a directory path raises an explicit OS/SQLite error.
        """
        db = Database(tmp_path / "fail.db")
        exp_repo = SQLiteExperimentRepository(db)
        persistence = TelemetryPersistence(db)
        inc_repo = SQLiteIncidentRepository(db)
        rep_repo = ReportRepository(db)
        db.close()

        record = ExperimentRecord(
            experiment_id="exp-closed-1",
            config=ExperimentConfig(objective="Closed DB check."),
        )
        with pytest.raises(sqlite3.ProgrammingError):
            exp_repo.save(record)
        with pytest.raises(sqlite3.ProgrammingError):
            exp_repo.get_record("exp-closed-1")
        with pytest.raises(sqlite3.ProgrammingError):
            exp_repo.list_records()
        with pytest.raises(sqlite3.ProgrammingError):
            persistence.on_event(TelemetryEvent(event_type=EventType.TOOL_CALL))
        with pytest.raises(sqlite3.ProgrammingError):
            persistence.list_events()
        with pytest.raises(sqlite3.ProgrammingError):
            inc_repo.save(make_incident())
        with pytest.raises(sqlite3.ProgrammingError):
            inc_repo.update_status("inc-1", "resolved")
        with pytest.raises(sqlite3.ProgrammingError):
            rep_repo.record_result(make_completed_result("exp-closed-1"))
        with pytest.raises(sqlite3.ProgrammingError):
            rep_repo.get_for_experiment("exp-closed-1")

        # Runtime services using sinks must stay resilient when SQLite fails.
        engine = SimulationEngine(experiment_sink=exp_repo)
        created = engine.create_experiment(ExperimentConfig(objective="Sink resilience."))
        assert engine.get_experiment(created.experiment_id).status is ExperimentStatus.CREATED

        store = IncidentStore(sink=inc_repo)
        added = store.add(make_incident(experiment_id=created.experiment_id))
        assert store.get(added.incident_id) is not None

        # Invalid DB path (points to an existing directory).
        dir_path = tmp_path / "not_a_file"
        dir_path.mkdir()
        with pytest.raises((sqlite3.OperationalError, OSError)):
            Database(dir_path)

    def test_app_shutdown_closes_db_and_multi_connection_wal_contention(self, tmp_path) -> None:
        """QA-STR-010: (a) Two separate Database instances writing concurrently
        to the same WAL-mode SQLite file succeed without database-is-locked
        errors; (b) exiting the FastAPI TestClient lifespan closes Platform.db.
        """
        # (a) Multi-connection WAL write contention across two Database objects.
        wal_path = tmp_path / "multi_conn_wal.db"
        db_a = Database(wal_path)
        db_b = Database(wal_path)
        try:
            repo_a = SQLiteExperimentRepository(db_a)
            repo_b = SQLiteExperimentRepository(db_b)

            def write_batch(repo: SQLiteExperimentRepository, prefix: str) -> None:
                for i in range(15):
                    repo.save(
                        ExperimentRecord(
                            experiment_id=f"{prefix}-{i}",
                            config=ExperimentConfig(objective=f"WAL {prefix} {i}"),
                        )
                    )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(write_batch, repo_a, "connA")
                f2 = pool.submit(write_batch, repo_b, "connB")
                f1.result()
                f2.result()

            assert len(repo_a.list_records(limit=100)) == 30
        finally:
            db_a.close()
            db_b.close()

        # (b) FastAPI shutdown should close Platform.db cleanly.
        platform = build_platform(database_path=tmp_path / "shutdown.db", emit_logs=False)
        app = create_app(platform=platform, database_path=None)
        try:
            with TestClient(app) as client:
                assert client.get("/api/health").status_code == 200
            with pytest.raises(sqlite3.ProgrammingError):
                platform.db.query_one("SELECT 1")  # type: ignore[union-attr]
        finally:
            if platform.db is not None:
                try:
                    platform.db.close()
                except Exception:
                    pass
