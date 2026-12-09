"""QA unit and consistency tests for Telemetry (collector, JSONL, SQLite, logging).

Covers the 8 scenarios tracked in docs/testing/TEST_CASE_REGISTER.md:
    1. Duplicate event recording
    2. Events with missing or optional fields
    3. Correct event ordering (including re-entrant subscriber delivery)
    4. Subscriber failure isolation
    5. Concurrent event recording
    6. JSON formatter correctness
    7. SQLite persistence failure & partial-write consistency
    8. Consistency between in-memory, JSONL, and SQLite events

Uses isolated tmp_path storage and preserves the 148-test baseline untouched.
"""

from __future__ import annotations

import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from agents.schemas import AgentRole, RetrievalPurpose
from agents.tools import build_read_document_tool
from composition import build_platform
from logging_setup import JsonFormatter
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from security.schemas import AccessAction, AccessRequest
from simulator.schemas import ExperimentConfig
from storage.database import Database
from storage.repositories import TelemetryPersistence
from telemetry.audit_file import AuditFileWriter
from telemetry.collector import TelemetryCollector, default_collector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent


def make_policy_event(
    *,
    event_id: str | None = None,
    decision: str | None = "ALLOWED",
    reason: str | None = None,
    experiment_id: str | None = "exp-tel-1",
    resource_id: str = "doc-quarterly-report",
    timestamp: datetime | None = None,
    decision_id: str | None = "dec-1",
) -> TelemetryEvent:
    kwargs: dict = {
        "event_type": EventType.POLICY_DECISION,
        "experiment_id": experiment_id,
        "correlation_id": "cor-tel-1",
        "agent_id": "agent-reader",
        "role": "reader",
        "action": "read_document",
        "resource_id": resource_id,
        "decision": decision,
        "outcome": EventOutcome.SUCCESS if decision == "ALLOWED" else EventOutcome.DENIED,
        "reason": reason,
        "metadata": {"decision_id": decision_id} if decision_id else {},
    }
    if event_id is not None:
        kwargs["event_id"] = event_id
    if timestamp is not None:
        kwargs["timestamp"] = timestamp
    return TelemetryEvent(**kwargs)


class TestTelemetryQA:
    def test_duplicate_event_recording_consistency(self, tmp_path) -> None:
        """QA-TEL-001: Recording the exact same TelemetryEvent (identical event_id)
        twice should leave in-memory collector, JSONL audit file, and SQLite
        telemetry_events / policy_decisions in a consistent count state.
        """
        db = Database(tmp_path / "dup.db")
        try:
            persistence = TelemetryPersistence(db)
            writer = AuditFileWriter(tmp_path / "dup.jsonl")
            collector = TelemetryCollector(emit_logs=False)
            collector.subscribe(persistence.on_event)
            collector.subscribe(writer.on_event)

            event = make_policy_event(event_id="evt-dup-1", decision_id="dec-dup-1")
            collector.record(event)
            collector.record(event)

            mem_count = len(collector.get_events())
            jsonl_count = writer.lines_written()
            db_event_count = len(persistence.list_events())
            db_decision_count = len(persistence.list_decisions())

            assert mem_count == db_event_count
            assert jsonl_count == db_decision_count
        finally:
            db.close()

    def test_events_with_missing_or_optional_fields(self, tmp_path) -> None:
        """QA-TEL-002: Minimal TelemetryEvent (only event_type set) serializes
        across memory, JSONL, and SQLite; extra fields are rejected; and a
        POLICY_DECISION event with optional decision=None (allowed by schema)
        must not be silently dropped from policy_decisions.
        """
        with pytest.raises(ValidationError):
            TelemetryEvent(event_type=EventType.TOOL_CALL, rogue_field="x")  # type: ignore[call-arg]

        db = Database(tmp_path / "missing.db")
        try:
            persistence = TelemetryPersistence(db)
            writer = AuditFileWriter(tmp_path / "missing.jsonl")
            collector = TelemetryCollector(emit_logs=False)
            collector.subscribe(persistence.on_event)
            collector.subscribe(writer.on_event)

            minimal = TelemetryEvent(event_type=EventType.TOOL_CALL)
            collector.record(minimal)
            assert len(persistence.list_events()) == 1
            assert writer.lines_written() == 0

            # POLICY_DECISION with decision=None is valid in TelemetryEvent schema.
            null_decision = TelemetryEvent(
                event_type=EventType.POLICY_DECISION,
                experiment_id="exp-null-dec",
                decision=None,
            )
            collector.record(null_decision)

            assert len(collector.audit_trail(experiment_id="exp-null-dec")) == 1
            assert writer.lines_written() == 1
            assert len(persistence.list_decisions(experiment_id="exp-null-dec")) == 1
        finally:
            db.close()

    def test_event_ordering_and_reentrant_delivery(self, tmp_path) -> None:
        """QA-TEL-003: Collector preserves oldest-first insertion order while
        SQLite list_events returns newest-first; furthermore, in a wired
        platform, a POLICY_DECISION that triggers a synchronous RESPONSE event
        must be persisted before (not after) the RESPONSE it caused.
        """
        db = Database(tmp_path / "order.db")
        try:
            persistence = TelemetryPersistence(db)
            collector = TelemetryCollector(emit_logs=False)
            collector.subscribe(persistence.on_event)

            base = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
            e1 = make_policy_event(event_id="evt-1", decision_id="dec-1", timestamp=base)
            e2 = make_policy_event(
                event_id="evt-2", decision_id="dec-2", timestamp=base + timedelta(seconds=1)
            )
            e3 = make_policy_event(
                event_id="evt-3", decision_id="dec-3", timestamp=base + timedelta(seconds=2)
            )
            for evt in (e1, e2, e3):
                collector.record(evt)

            assert [e.event_id for e in collector.get_events()] == ["evt-1", "evt-2", "evt-3"]
            assert [r["event_id"] for r in persistence.list_events()] == ["evt-3", "evt-2", "evt-1"]
        finally:
            db.close()

        # Re-entrant RESPONSE ordering check on full build_platform wiring.
        platform = build_platform(
            audit_path=tmp_path / "reentrant-audit.jsonl",
            database_path=tmp_path / "reentrant.db",
            emit_logs=False,
        )
        try:
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Check re-entrant telemetry ordering.")
            )
            platform.engine.start_experiment(exp.experiment_id)
            platform.gateway.register_agent("agent-reader", AgentRole.READER)
            platform.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-reader",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-personnel-records",
                    purpose=RetrievalPurpose.RESEARCH,
                    experiment_id=exp.experiment_id,
                )
            )

            mem_ids = [e.event_id for e in platform.collector.get_events()]
            db_rows = platform.db.query_all(  # type: ignore[union-attr]
                "SELECT event_id FROM telemetry_events ORDER BY rowid ASC"
            )
            db_ids = [row["event_id"] for row in db_rows]
            assert db_ids == mem_ids
        finally:
            if platform.db is not None:
                platform.db.close()

    def test_subscriber_failure_isolation(self, tmp_path) -> None:
        """QA-TEL-004: A failing subscriber must not abort TelemetryCollector.record(),
        prevent storage in memory, or prevent downstream JSONL and SQLite
        subscribers from receiving the event.
        """
        db = Database(tmp_path / "subfail.db")
        try:
            def broken_subscriber(_event: TelemetryEvent) -> None:
                raise RuntimeError("simulated subscriber crash")

            writer = AuditFileWriter(tmp_path / "subfail.jsonl")
            persistence = TelemetryPersistence(db)
            collector = TelemetryCollector(emit_logs=False)
            collector.subscribe(broken_subscriber)
            collector.subscribe(writer.on_event)
            collector.subscribe(persistence.on_event)

            event = make_policy_event(event_id="evt-iso-1", decision_id="dec-iso-1")
            returned = collector.record(event)

            assert returned.event_id == "evt-iso-1"
            assert [e.event_id for e in collector.get_events()] == ["evt-iso-1"]
            assert writer.lines_written() == 1
            assert len(persistence.list_events()) == 1
            assert len(persistence.list_decisions()) == 1
        finally:
            db.close()

    def test_concurrent_event_recording(self, tmp_path) -> None:
        """QA-TEL-005: Concurrent recording across 8 threads (200 total events)
        must lose zero events, produce valid JSONL lines, and persist all rows
        to SQLite without deadlocks or lock errors.
        """
        db = Database(tmp_path / "concurrent.db")
        try:
            writer = AuditFileWriter(tmp_path / "concurrent.jsonl")
            persistence = TelemetryPersistence(db)
            collector = TelemetryCollector(emit_logs=False)
            collector.subscribe(writer.on_event)
            collector.subscribe(persistence.on_event)

            def worker(tid: int) -> None:
                for i in range(25):
                    collector.record(
                        make_policy_event(
                            event_id=f"evt-t{tid}-{i}",
                            decision_id=f"dec-t{tid}-{i}",
                            experiment_id="exp-concurrent",
                        )
                    )
                    if i % 5 == 0:
                        _ = collector.get_events(experiment_id="exp-concurrent")

            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(worker, t) for t in range(8)]
                for fut in futures:
                    fut.result()

            assert len(collector.get_events(experiment_id="exp-concurrent")) == 200
            assert writer.lines_written() == 200
            lines = (tmp_path / "concurrent.jsonl").read_text(encoding="utf-8").splitlines()
            assert len(lines) == 200
            for line in lines:
                parsed = json.loads(line)
                assert parsed["event_type"] == "policy_decision"
            assert len(persistence.list_events(experiment_id="exp-concurrent", limit=500)) == 200
            assert len(persistence.list_decisions(experiment_id="exp-concurrent", limit=500)) == 200
        finally:
            db.close()

    def test_json_formatter_and_default_collector(self) -> None:
        """QA-TEL-006: JsonFormatter outputs valid single-line JSON with UTC
        timestamp, extra fields, non-ASCII characters, and exception traces;
        default_collector() emits valid JSON telemetry logs.
        """
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())

        test_logger = logging.getLogger("qa.telemetry.json_test")
        test_logger.handlers.clear()
        test_logger.addHandler(handler)
        test_logger.setLevel(logging.INFO)
        test_logger.propagate = False

        try:
            raise ValueError("sample failure")
        except ValueError:
            test_logger.error(
                "Café — 94.2%",
                extra={"experiment_id": "exp-log-1", "custom_tag": "qa"},
                exc_info=True,
            )

        line = stream.getvalue().strip()
        payload = json.loads(line)
        assert payload["level"] == "ERROR"
        assert payload["logger"] == "qa.telemetry.json_test"
        assert payload["message"] == "Café — 94.2%"
        assert payload["experiment_id"] == "exp-log-1"
        assert payload["custom_tag"] == "qa"
        assert "ValueError: sample failure" in payload["exception"]
        parsed_ts = datetime.fromisoformat(payload["timestamp"])
        assert parsed_ts.tzinfo is not None

        # Verify default_collector() emits JSON lines without raising.
        root = logging.getLogger()
        old_handlers = list(root.handlers)
        old_level = root.level
        try:
            collector = default_collector()
            collector_stream = io.StringIO()
            root.handlers[0].setStream(collector_stream)  # type: ignore[attr-defined]
            collector.record(make_policy_event(event_id="evt-log-2", decision_id="dec-log-2"))
            emitted = collector_stream.getvalue().strip().splitlines()
            assert len(emitted) == 1
            emitted_json = json.loads(emitted[0])
            assert emitted_json["message"] == "telemetry_event"
            assert emitted_json["event_id"] == "evt-log-2"
        finally:
            root.handlers.clear()
            for h in old_handlers:
                root.addHandler(h)
            root.setLevel(old_level)

    def test_sqlite_persistence_failure_isolation_and_partial_write(self, tmp_path) -> None:
        """QA-TEL-007: (a) When SQLite is closed, collector isolates the DB
        failure so in-memory and JSONL recording still succeed; (b) when an
        AGENT_ACTION carries non-numeric duration_ms on an open DB, persistence
        must not leave a partial telemetry_events row without agent_executions.
        """
        # Part (a): closed DB failure containment.
        db_closed = Database(tmp_path / "closed.db")
        db_closed.close()
        writer = AuditFileWriter(tmp_path / "closed.jsonl")
        collector_a = TelemetryCollector(emit_logs=False)
        collector_a.subscribe(TelemetryPersistence(db_closed).on_event)
        collector_a.subscribe(writer.on_event)

        evt_a = make_policy_event(event_id="evt-closed-1", decision_id="dec-closed-1")
        collector_a.record(evt_a)
        assert len(collector_a.get_events()) == 1
        assert writer.lines_written() == 1

        # Part (b): non-numeric duration_ms on open DB.
        db_open = Database(tmp_path / "partial.db")
        try:
            persistence = TelemetryPersistence(db_open)
            collector_b = TelemetryCollector(emit_logs=False)
            collector_b.subscribe(persistence.on_event)

            bad_action = TelemetryEvent(
                event_type=EventType.AGENT_ACTION,
                experiment_id="exp-partial",
                role="analyst",
                action="analyze",
                outcome=EventOutcome.SUCCESS,
                metadata={"duration_ms": "not-a-number"},
            )
            collector_b.record(bad_action)

            event_rows = db_open.query_all("SELECT * FROM telemetry_events")
            exec_rows = db_open.query_all("SELECT * FROM agent_executions")
            assert len(event_rows) == len(exec_rows) == 1
        finally:
            db_open.close()

    def test_in_memory_jsonl_sqlite_consistency(self, tmp_path) -> None:
        """QA-TEL-008: On a valid multi-event platform run (lifecycle, allowed
        reads, and denied non-restricted read), in-memory collector, JSONL audit
        file, and SQLite tables contain the exact same event and decision IDs.
        """
        audit_path = tmp_path / "consistent-audit.jsonl"
        db_path = tmp_path / "consistent.db"
        platform = build_platform(
            audit_path=audit_path,
            database_path=db_path,
            emit_logs=False,
        )
        try:
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Verify cross-store telemetry parity.")
            )
            platform.engine.start_experiment(exp.experiment_id)
            platform.gateway.register_agent("agent-reader", AgentRole.READER)

            # 1. Allowed public read
            platform.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-reader",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-public-briefing",
                    experiment_id=exp.experiment_id,
                )
            )
            # 2. Allowed internal read
            platform.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-reader",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-quarterly-report",
                    purpose=RetrievalPurpose.RESEARCH,
                    experiment_id=exp.experiment_id,
                )
            )
            # 3. Denied internal read without purpose (triggers policy denial without suspension)
            platform.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-reader",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-quarterly-report",
                    purpose=None,
                    experiment_id=exp.experiment_id,
                )
            )
            platform.engine.complete_experiment(exp.experiment_id, "done")

            mem_events = platform.collector.get_events(experiment_id=exp.experiment_id)
            mem_audit = platform.collector.audit_trail(experiment_id=exp.experiment_id)
            db_events = platform.telemetry_repo.list_events(experiment_id=exp.experiment_id)  # type: ignore[union-attr]
            db_decisions = platform.telemetry_repo.list_decisions(experiment_id=exp.experiment_id)  # type: ignore[union-attr]
            jsonl_records = [
                json.loads(line)
                for line in audit_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

            assert len(mem_events) == len(db_events) == 6  # 3 lifecycle + 3 policy
            assert {e.event_id for e in mem_events} == {r["event_id"] for r in db_events}

            assert len(mem_audit) == len(db_decisions) == len(jsonl_records) == 3
            assert {e.event_id for e in mem_audit} == {r["event_id"] for r in db_decisions} == {
                r["event_id"] for r in jsonl_records
            }
            assert sorted(r["decision"] for r in db_decisions) == ["ALLOWED", "ALLOWED", "DENIED"]
            assert sorted(r["decision"] for r in jsonl_records) == ["ALLOWED", "ALLOWED", "DENIED"]
        finally:
            if platform.db is not None:
                platform.db.close()

    def test_validation_failure_correlation_and_latest_execution_ties(self, tmp_path) -> None:
        """QA-TEL-009: (a) VALIDATION_FAILURE events emitted by
        build_read_document_tool must preserve correlation_id from
        correlation_id_provider; (b) TelemetryPersistence.latest_execution_per_role()
        must ignore NULL roles and break equal-timestamp ties deterministically.
        """
        collector = TelemetryCollector(emit_logs=False)
        gateway = PolicyGateway(create_seeded_store(), collector)
        gateway.register_agent("agent-reader", AgentRole.READER)
        tool = build_read_document_tool(
            gateway,
            agent_id="agent-reader",
            role=AgentRole.READER,
            experiment_id_provider=lambda: "exp-val-1",
            collector=collector,
            correlation_id_provider=lambda: "cor-val-999",
        )
        tool.func(resource_id="doc-public-briefing", purpose="invalid_purpose")

        val_events = collector.get_events(
            experiment_id="exp-val-1", event_type=EventType.VALIDATION_FAILURE
        )
        assert len(val_events) == 1
        assert val_events[0].correlation_id == "cor-val-999"

        db = Database(tmp_path / "ties.db")
        try:
            persistence = TelemetryPersistence(db)
            same_ts = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
            persistence.on_event(
                TelemetryEvent(
                    event_id="evt-tie-1",
                    event_type=EventType.AGENT_ACTION,
                    experiment_id="exp-tie",
                    role="analyst",
                    action="analyze_first",
                    outcome=EventOutcome.SUCCESS,
                    timestamp=same_ts,
                )
            )
            persistence.on_event(
                TelemetryEvent(
                    event_id="evt-tie-2",
                    event_type=EventType.AGENT_ACTION,
                    experiment_id="exp-tie",
                    role="analyst",
                    action="analyze_second",
                    outcome=EventOutcome.SUCCESS,
                    timestamp=same_ts,
                )
            )
            persistence.on_event(
                TelemetryEvent(
                    event_id="evt-null-role",
                    event_type=EventType.AGENT_ACTION,
                    experiment_id="exp-tie",
                    role=None,
                    action="orphan_step",
                    outcome=EventOutcome.SUCCESS,
                    timestamp=same_ts,
                )
            )
            latest = persistence.latest_execution_per_role()
            assert None not in latest
            assert latest["analyst"]["action"] == "analyze_second"
        finally:
            db.close()
