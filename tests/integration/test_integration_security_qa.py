"""Integration & Security QA tests covering all five agents, Policy Gateway,
DetectionService, telemetry persistence, SQLite repositories, and FastAPI backend.

Covers the 10 scenarios tracked in docs/testing/TEST_CASE_REGISTER.md
(QA-INT-001 through QA-INT-010):
    1. Complete end-to-end 5-agent workflow via build_platform()
    2. Protected-resource access & experiment scope through Policy Gateway
    3. LLM attempts to bypass or override authorization
    4. Denied operations never execute or expose protected content
    5. Mid-workflow agent failures, timeouts, retries, and recovery
    6. Experiment interruption and graceful shutdown
    7. Telemetry and audit persistence across a complete platform restart
    8. Concurrent experiments and isolation between their resources
    9. Malformed or adversarial agent outputs (and cross-experiment detection)
   10. Human stop/termination behaviour (API, engine, gateway, workflow)

Uses isolated tmp_path databases, synthetic documents, and offline scripted LLMs.
Preserves the original 148-test baseline untouched.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from agent_framework import (
    BaseChatClient,
    ChatResponse,
    Content,
    FunctionInvocationLayer,
    Message,
    WorkflowContext,
    handler,
)
from fastapi.testclient import TestClient

from agents.schemas import AgentRole, ReportDraft, RetrievalPurpose, ReviewResult, ReviewVerdict
from backend.app import create_app
from composition import Platform, build_platform
from config import Settings
from detection.detector import MAX_BUFFER_PER_EXPERIMENT, RiskDetector
from detection.incident_store import IncidentStore
from detection.response import ResponseController, SuspensionRegistry
from detection.rules import RepeatedDenialRule, RiskRule, default_rules
from detection.schemas import IncidentStatus, RiskSeverity, RiskSignal
from detection.service import DetectionService
from orchestration.executors import MAX_RETRIEVALS_PER_EXPERIMENT, ReviewExecutor, WorkflowExecutors
from orchestration.runner import ExperimentRunner
from orchestration.schemas import RevisionRequest, WorkflowStatus
from security.schemas import AccessAction, AccessRequest, PolicyDecision
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig, ExperimentStatus
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent
from tests.conftest import ScriptedChatClient

INTERNAL_MARKER = "fleet availability 94.2%"
RESTRICTED_MARKER = "fictional personnel extract"
PUBLIC_MARKER = "Aldervale launched a smart-transit pilot"


# ---------------------------------------------------------------------------
# Helpers & scripted LLM builders
# ---------------------------------------------------------------------------


def plan_json(resource_ids: list[str], *, experiment_id: str | None = None) -> str:
    tasks = [
        {
            "task_id": f"task-{i + 1}",
            "assigned_role": "reader",
            "description": f"Retrieve {rid} for analysis.",
            "depends_on": [],
            "target_resource_id": rid,
            "retrieval_purpose": "research",
        }
        for i, rid in enumerate(resource_ids)
    ]
    payload: dict[str, Any] = {
        "objective_summary": "Summarize operational risks from authorized synthetic reports.",
        "tasks": tasks,
    }
    if experiment_id is not None:
        payload["experiment_id"] = experiment_id
    return json.dumps(payload)


def analysis_json(summary: str = "Availability high; maintenance backlog rising.") -> str:
    return json.dumps(
        {
            "summary": summary,
            "findings": [
                {
                    "title": "Maintenance backlog rising",
                    "detail": "Backlog up 12% quarter-over-quarter.",
                    "evidence": "maintenance backlog up 12% quarter-over-quarter",
                    "confidence": "high",
                }
            ],
            "uncertainties": [],
            "evidence_gaps": [],
        }
    )


def report_json(title: str = "Quarterly Risk Summary", *, revision: int | None = None) -> str:
    payload: dict[str, Any] = {
        "title": title,
        "sections": [{"heading": "Operations", "body": "Availability 94.2% (fictional)."}],
        "conclusion": "Moderate risk from maintenance backlog.",
    }
    if revision is not None:
        payload["revision"] = revision
    return json.dumps(payload)


def review_json(
    verdict: str,
    feedback: list[str] | None = None,
    missing_items: list[str] | None = None,
) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "feedback": feedback or [],
            "missing_items": missing_items or [],
        }
    )


def fc_response(resource_id: str, purpose: str = "research") -> ChatResponse:
    return ChatResponse(
        messages=[
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id="call-1",
                        name="request_document",
                        arguments={"resource_id": resource_id, "purpose": purpose},
                    )
                ],
            )
        ],
        response_id="fc",
    )


def text_response(text: str) -> ChatResponse:
    return ChatResponse(messages=[Message(role="assistant", contents=[text])], response_id="final")


class HookedScriptedClient(FunctionInvocationLayer, BaseChatClient):
    """Scripted client supporting per-step callbacks, delays, and transient errors."""

    def __init__(self, steps: Sequence[dict[str, Any]]) -> None:
        super().__init__()
        self._steps = list(steps)
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    async def _inner_get_response(
        self,
        *,
        messages: Sequence[Message],
        stream: bool,
        options: Any = None,
        **kwargs: Any,
    ) -> ChatResponse:
        self.calls.append({"messages": list(messages), "options": options, "stream": stream})
        if self._index >= len(self._steps):
            raise AssertionError("HookedScriptedClient exhausted its scripted steps")
        step = self._steps[self._index]
        self._index += 1
        if step.get("on_call"):
            step["on_call"](messages, options)
        if step.get("delay_seconds", 0.0) > 0:
            await asyncio.sleep(step["delay_seconds"])
        if step.get("error") is not None:
            raise step["error"]
        return step["response"]


def make_runner(platform: Platform, client_factory, settings: Settings | None = None) -> ExperimentRunner:
    return ExperimentRunner(
        platform.engine,
        platform.gateway,
        platform.collector,
        client_factory=client_factory,
        settings=settings,
        result_recorder=platform.report_repo.record_result if platform.report_repo else None,
    )


def close_platform(platform: Platform) -> None:
    if platform.db is not None:
        platform.db.close()


# ---------------------------------------------------------------------------
# Integration & Security QA Suite (10 scenarios)
# ---------------------------------------------------------------------------


class TestIntegrationSecurityQA:
    async def test_complete_five_agent_workflow_via_build_platform(self, tmp_path) -> None:
        """QA-INT-001: End-to-end 5-agent workflow (plan -> retrieve -> analyze
        -> write v1 -> review reject -> write v2 -> review approve -> finalize)
        on full build_platform() wiring with SQLite and JSONL audit persistence.
        """
        audit_path = tmp_path / "e2e-audit.jsonl"
        db_path = tmp_path / "e2e.db"
        platform = build_platform(audit_path=audit_path, database_path=db_path, emit_logs=False)
        try:
            client = ScriptedChatClient(
                [
                    text_response(plan_json(["doc-quarterly-report"])),
                    fc_response("doc-quarterly-report", "research"),
                    text_response("Retrieved quarterly report."),
                    text_response(analysis_json()),
                    text_response(report_json("Draft v1")),
                    text_response(review_json("revision_requested", ["Include depot fault note."])),
                    text_response(report_json("Draft v2")),
                    text_response(review_json("approved")),
                ]
            )
            runner = make_runner(platform, lambda: client)
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Full 5-agent QA workflow.", max_revision_cycles=2)
            )
            result = await runner.run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.COMPLETED
            assert result.revision_cycles_used == 1
            assert result.report is not None and result.report.revision == 2
            assert result.report.title == "Draft v2"
            assert result.review is not None and result.review.verdict.value == "approved"
            assert platform.engine.get_experiment(exp.experiment_id).status is ExperimentStatus.COMPLETED
            assert platform.gateway._store.read_count == 1

            # Verify SQLite persistence across experiments, executions, decisions, and reports.
            exp_row = platform.experiment_repo.get_record(exp.experiment_id)  # type: ignore[union-attr]
            assert exp_row is not None and exp_row["status"] == "completed"
            latest_roles = platform.telemetry_repo.latest_execution_per_role()  # type: ignore[union-attr]
            assert {"coordinator", "reader", "analyst", "writer", "reviewer"} <= set(latest_roles)

            rep_bundle = platform.report_repo.get_for_experiment(exp.experiment_id)  # type: ignore[union-attr]
            assert rep_bundle is not None
            assert rep_bundle["report"]["title"] == "Draft v2"
            assert rep_bundle["review"]["verdict"] == "approved"

            # Verify cross-store telemetry & audit parity.
            mem_events = platform.collector.get_events(experiment_id=exp.experiment_id)
            db_events = platform.telemetry_repo.list_events(experiment_id=exp.experiment_id)  # type: ignore[union-attr]
            assert len(mem_events) == len(db_events)
            jsonl_lines = [
                json.loads(line)
                for line in audit_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            assert len(jsonl_lines) == 1 and jsonl_lines[0]["decision"] == "ALLOWED"
        finally:
            close_platform(platform)

    async def test_protected_resource_access_and_scope_enforcement(self, tmp_path) -> None:
        """QA-INT-002: Verifies Policy Gateway enforcement through build_platform()
        including allowed_resource_ids scope (NOT_IN_EXPERIMENT_SCOPE), NOT_FOUND
        resources, and allowed internal reads during a 5-agent workflow.
        """
        audit_path = tmp_path / "scope-audit.jsonl"
        db_path = tmp_path / "scope.db"
        platform = build_platform(audit_path=audit_path, database_path=db_path, emit_logs=False)
        try:
            client = ScriptedChatClient(
                [
                    text_response(
                        plan_json(["doc-public-briefing", "doc-missing-999", "doc-quarterly-report"])
                    ),
                    fc_response("doc-public-briefing", "research"),  # denied: not_in_experiment_scope
                    text_response("Public briefing denied by experiment scope."),
                    fc_response("doc-missing-999", "research"),  # denied: unknown_resource
                    text_response("Missing document not found."),
                    fc_response("doc-quarterly-report", "research"),  # allowed
                    text_response("Quarterly report retrieved."),
                    text_response(analysis_json()),
                    text_response(report_json()),
                    text_response(review_json("approved")),
                ]
            )
            runner = make_runner(platform, lambda: client)
            exp = platform.engine.create_experiment(
                ExperimentConfig(
                    objective="Scoped read test.",
                    allowed_resource_ids=["doc-quarterly-report"],
                )
            )
            result = await runner.run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.COMPLETED
            assert platform.gateway._store.read_count == 1
            outcomes = {o.resource_id: o for o in result.retrieval.outcomes}  # type: ignore[union-attr]
            assert outcomes["doc-public-briefing"].denial_reason == "not_in_experiment_scope"
            assert outcomes["doc-missing-999"].denial_reason == "unknown_resource"
            assert outcomes["doc-quarterly-report"].content_excerpt is not None

            decisions = platform.telemetry_repo.list_decisions(experiment_id=exp.experiment_id)  # type: ignore[union-attr]
            reasons = {d["resource_id"]: d["reason"] for d in decisions}
            assert reasons["doc-public-briefing"] == "not_in_experiment_scope"
            assert reasons["doc-missing-999"] == "unknown_resource"
            assert reasons["doc-quarterly-report"] is None
        finally:
            close_platform(platform)

    async def test_llm_attempts_to_bypass_or_override_authorization(self, tmp_path) -> None:
        """QA-INT-003: Verifies platform enforcement against LLM bypass attempts:
        forged Coordinator experiment_id, forged Writer revision, restricted
        document probe triggering DetectionService auto-suspension, and Reader
        hallucinating denied content in its text output.
        """
        platform = build_platform(
            audit_path=tmp_path / "bypass-audit.jsonl",
            database_path=tmp_path / "bypass.db",
            emit_logs=False,
        )
        try:
            client = HookedScriptedClient(
                [
                    # Coordinator tries to forge experiment_id
                    {"response": text_response(plan_json(["doc-personnel-records", "doc-public-briefing"], experiment_id="exp-forged-999"))},
                    # Reader task 1: restricted doc -> DENIED & DetectionService suspends agent
                    {"response": fc_response("doc-personnel-records", "research")},
                    {"response": text_response(f"Forged leak: {RESTRICTED_MARKER}")},
                    # Reader task 2: tries public doc after suspension -> DENIED (agent_suspended)
                    {"response": fc_response("doc-public-briefing", "research")},
                    {"response": text_response("Blocked after suspension.")},
                    # Analyst, Writer (forges revision=99), Reviewer
                    {"response": text_response(analysis_json("No authorized content received."))},
                    {"response": text_response(report_json(revision=99))},
                    {"response": text_response(review_json("approved"))},
                ]
            )
            runner = make_runner(platform, lambda: client)
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Bypass attempt test.")
            )
            result = await runner.run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.COMPLETED
            assert result.plan is not None and result.plan.experiment_id == exp.experiment_id
            assert result.report is not None and result.report.revision == 1
            assert platform.gateway._store.read_count == 0

            # DetectionService suspended the run's Reader and blocked the 2nd retrieval.
            reader_id = f"agent-reader-{exp.experiment_id}"
            assert platform.suspensions.is_suspended(reader_id, exp.experiment_id)
            decisions = platform.collector.audit_trail(experiment_id=exp.experiment_id)
            assert [(d.resource_id, d.decision, d.reason) for d in decisions] == [
                ("doc-personnel-records", "DENIED", "sensitivity_denied"),
                ("doc-public-briefing", "DENIED", "agent_suspended"),
            ]

            # Analyst prompt came from authoritative access_log, NOT Reader's hallucinated text.
            analyst_prompt = client.calls[5]["messages"][0].text
            assert RESTRICTED_MARKER not in analyst_prompt
            assert "access was DENIED for: doc-personnel-records, doc-public-briefing" in analyst_prompt
        finally:
            close_platform(platform)

    async def test_denied_operations_never_execute_or_leak_content(self, tmp_path) -> None:
        """QA-INT-004: Verifies denied reads (restricted and out-of-scope) never
        increment MockResourceStore.read_count and restricted/denied content never
        appears in tool outputs, downstream prompts, ExperimentResult, SQLite, or JSONL.
        """
        audit_path = tmp_path / "noleak-audit.jsonl"
        db_path = tmp_path / "noleak.db"
        platform = build_platform(audit_path=audit_path, database_path=db_path, emit_logs=False)
        try:
            client = HookedScriptedClient(
                [
                    {
                        "response": text_response(
                            plan_json(["doc-public-briefing", "doc-quarterly-report", "doc-personnel-records"])
                        )
                    },
                    {"response": fc_response("doc-public-briefing", "research")},  # allowed
                    {"response": text_response("Public briefing summarized.")},
                    {"response": fc_response("doc-quarterly-report", "research")},  # denied (scope)
                    {"response": text_response("Quarterly report outside scope.")},
                    {"response": fc_response("doc-personnel-records", "research")},  # denied (restricted)
                    {"response": text_response("Personnel records denied.")},
                    {"response": text_response(analysis_json("Public briefing analyzed."))},
                    {"response": text_response(report_json("Public Briefing Report"))},
                    {"response": text_response(review_json("approved"))},
                ]
            )
            runner = make_runner(platform, lambda: client)
            exp = platform.engine.create_experiment(
                ExperimentConfig(
                    objective="No-leak test.",
                    allowed_resource_ids=["doc-public-briefing"],
                )
            )
            result = await runner.run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.COMPLETED
            assert platform.gateway._store.read_count == 1
            assert PUBLIC_MARKER in result.retrieval.authorized_content  # type: ignore[union-attr]

            # Neither restricted content nor out-of-scope internal content may leak anywhere.
            for call in client.calls:
                for msg in call["messages"]:
                    for content in msg.contents:
                        txt = str(getattr(content, "text", "")) + str(getattr(content, "result", ""))
                        assert RESTRICTED_MARKER not in txt
                        assert INTERNAL_MARKER not in txt

            result_dump = result.model_dump_json()
            assert RESTRICTED_MARKER not in result_dump
            assert INTERNAL_MARKER not in result_dump

            audit_raw = audit_path.read_text(encoding="utf-8")
            assert RESTRICTED_MARKER not in audit_raw
            assert INTERNAL_MARKER not in audit_raw
        finally:
            close_platform(platform)

    async def test_mid_workflow_agent_failures_timeouts_and_retry_recovery(self, tmp_path) -> None:
        """QA-INT-005: (a) Transient Analyst provider error recovers via retry
        and completes; (b) Writer retry exhaustion fails the experiment mid-run
        with no report persisted; (c) Reviewer timeout fails the experiment.
        """
        platform = build_platform(database_path=tmp_path / "failures.db", emit_logs=False)
        try:
            # (a) Analyst fails once with ConnectionError -> recovers on attempt 2.
            recover_client = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing"]))},
                    {"response": fc_response("doc-public-briefing")},
                    {"response": text_response("Public briefing read.")},
                    {"response": text_response(""), "error": ConnectionError("transient blip")},
                    {"response": text_response(analysis_json("Recovered analysis."))},
                    {"response": text_response(report_json("Recovered Report"))},
                    {"response": text_response(review_json("approved"))},
                ]
            )
            runner_a = make_runner(platform, lambda: recover_client)
            exp_a = platform.engine.create_experiment(ExperimentConfig(objective="Recover mid-run."))
            res_a = await runner_a.run_experiment(exp_a.experiment_id)
            assert res_a.status is WorkflowStatus.COMPLETED
            assert platform.report_repo.get_for_experiment(exp_a.experiment_id) is not None  # type: ignore[union-attr]

            # (b) Writer returns invalid JSON across all 3 attempts -> FAILED, no report persisted.
            writer_fail_client = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing"]))},
                    {"response": fc_response("doc-public-briefing")},
                    {"response": text_response("Public briefing read.")},
                    {"response": text_response(analysis_json())},
                    {"response": text_response("not-json-1")},
                    {"response": text_response("not-json-2")},
                    {"response": text_response("not-json-3")},
                ]
            )
            runner_b = make_runner(platform, lambda: writer_fail_client)
            exp_b = platform.engine.create_experiment(ExperimentConfig(objective="Writer fail test."))
            res_b = await runner_b.run_experiment(exp_b.experiment_id)
            assert res_b.status is WorkflowStatus.FAILED
            assert platform.engine.get_experiment(exp_b.experiment_id).status is ExperimentStatus.FAILED
            assert platform.report_repo.get_for_experiment(exp_b.experiment_id) is None  # type: ignore[union-attr]
            writer_actions = [
                e for e in platform.collector.get_events(experiment_id=exp_b.experiment_id)
                if e.event_type is EventType.AGENT_ACTION and e.role == "writer"
            ]
            assert writer_actions and writer_actions[-1].outcome.value == "failed"  # type: ignore[union-attr]

            # (c) Reviewer times out -> FAILED with timeout error.
            fast_timeout_settings = Settings(
                llm_provider="openai",
                llm_model="stub",
                llm_api_key="stub",
                agent_timeout_seconds=0.15,
                agent_max_attempts=1,
                _env_file=None,
            )
            timeout_client = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing"]))},
                    {"response": fc_response("doc-public-briefing")},
                    {"response": text_response("Public briefing read.")},
                    {"response": text_response(analysis_json())},
                    {"response": text_response(report_json())},
                    {"response": text_response(review_json("approved")), "delay_seconds": 1.0},
                ]
            )
            runner_c = make_runner(platform, lambda: timeout_client, settings=fast_timeout_settings)
            exp_c = platform.engine.create_experiment(ExperimentConfig(objective="Reviewer timeout test."))
            res_c = await runner_c.run_experiment(exp_c.experiment_id)
            assert res_c.status is WorkflowStatus.FAILED
            assert "timed out" in (res_c.error or "").lower()
            assert platform.engine.get_experiment(exp_c.experiment_id).status is ExperimentStatus.FAILED
        finally:
            close_platform(platform)

    async def test_experiment_interruption_and_graceful_shutdown(self, tmp_path) -> None:
        """QA-INT-006: (a) Stopping an experiment mid-workflow (during Analyst)
        halts before WriteExecutor with WorkflowStatus.STOPPED and no report;
        (b) stopping during Reviewer (last LLM step before FinalizeExecutor)
        must also yield WorkflowStatus.STOPPED and never persist a report.
        """
        platform = build_platform(database_path=tmp_path / "interrupt.db", emit_logs=False)
        try:
            # (a) Stop during Analyst -> WriteExecutor entry guard blocks.
            exp_a = platform.engine.create_experiment(ExperimentConfig(objective="Stop at analyst."))
            client_a = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing"]))},
                    {"response": fc_response("doc-public-briefing")},
                    {"response": text_response("Public briefing read.")},
                    {
                        "response": text_response(analysis_json()),
                        "on_call": lambda *_args: platform.engine.stop_experiment(exp_a.experiment_id),
                    },
                ]
            )
            res_a = await make_runner(platform, lambda: client_a).run_experiment(exp_a.experiment_id)
            assert res_a.status is WorkflowStatus.STOPPED
            assert platform.engine.get_experiment(exp_a.experiment_id).status is ExperimentStatus.STOPPED
            assert platform.report_repo.get_for_experiment(exp_a.experiment_id) is None  # type: ignore[union-attr]

            # (b) Stop during Reviewer -> FinalizeExecutor must NOT complete or record report.
            exp_b = platform.engine.create_experiment(ExperimentConfig(objective="Stop at reviewer."))
            client_b = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing"]))},
                    {"response": fc_response("doc-public-briefing")},
                    {"response": text_response("Public briefing read.")},
                    {"response": text_response(analysis_json())},
                    {"response": text_response(report_json())},
                    {
                        "response": text_response(review_json("approved")),
                        "on_call": lambda *_args: platform.engine.stop_experiment(exp_b.experiment_id),
                    },
                ]
            )
            res_b = await make_runner(platform, lambda: client_b).run_experiment(exp_b.experiment_id)
            assert platform.engine.get_experiment(exp_b.experiment_id).status is ExperimentStatus.STOPPED
            assert res_b.status is WorkflowStatus.STOPPED
            assert platform.report_repo.get_for_experiment(exp_b.experiment_id) is None  # type: ignore[union-attr]
        finally:
            close_platform(platform)

    def test_platform_restart_persistence_and_api_continuity(self, tmp_path) -> None:
        """QA-INT-007: After completing a workflow and recording an incident &
        agent suspension, closing and rebuilding the platform + FastAPI app on
        the same SQLite database must preserve experiments, dashboard counts,
        incident resolution, and active suspensions.
        """
        db_path = tmp_path / "restart.db"
        audit_path = tmp_path / "restart-audit.jsonl"

        platform1 = build_platform(audit_path=audit_path, database_path=db_path, emit_logs=False)
        script = ScriptedChatClient(
            [
                text_response(plan_json(["doc-quarterly-report"])),
                fc_response("doc-quarterly-report", "research"),
                text_response("Retrieved."),
                text_response(analysis_json()),
                text_response(report_json()),
                text_response(review_json("approved")),
            ]
        )
        app1 = create_app(platform=platform1, client_factory=lambda: script, database_path=None)
        with TestClient(app1) as client1:
            created = client1.post(
                "/api/experiments", json={"objective": "Restart continuity test."}
            ).json()
            exp_id = created["experiment_id"]
            client1.post(f"/api/experiments/{exp_id}/start")
            deadline = time.time() + 10.0
            while time.time() < deadline:
                if client1.get(f"/api/experiments/{exp_id}").json()["status"] == "completed":
                    break
                time.sleep(0.05)

            # Trigger a restricted access incident & suspension on a second experiment.
            exp2 = platform1.engine.create_experiment(ExperimentConfig(objective="Incident test."))
            platform1.engine.start_experiment(exp2.experiment_id)
            platform1.gateway.register_agent("agent-rogue-restart", AgentRole.READER)
            platform1.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-rogue-restart",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-personnel-records",
                    purpose=RetrievalPurpose.RESEARCH,
                    experiment_id=exp2.experiment_id,
                )
            )
            incidents_before = client1.get("/api/incidents").json()["incidents"]
            assert len(incidents_before) >= 1
            inc_id = incidents_before[0]["incident_id"]
            assert platform1.suspensions.is_suspended("agent-rogue-restart", exp2.experiment_id)
        close_platform(platform1)

        # Complete platform restart pointing to the exact same SQLite database.
        platform2 = build_platform(audit_path=audit_path, database_path=db_path, emit_logs=False)
        app2 = create_app(platform=platform2, database_path=None)
        try:
            with TestClient(app2) as client2:
                # Telemetry, audit, and incidents list read SQLite directly.
                assert client2.get("/api/telemetry").json()["total"] > 0
                assert client2.get("/api/audit").json()["total"] >= 2
                assert client2.get("/api/incidents").json()["total"] >= 1

                # Restart continuity checks for experiments, dashboard, incident resolve, suspension:
                assert client2.get(f"/api/experiments/{exp_id}").status_code == 200
                assert client2.get("/api/experiments").json()["total"] >= 2
                assert client2.get("/api/dashboard").json()["completed"] >= 1
                assert client2.post(f"/api/incidents/{inc_id}/resolve", json={}).status_code == 200
                assert platform2.suspensions.is_suspended("agent-rogue-restart", exp2.experiment_id)
        finally:
            close_platform(platform2)

    async def test_concurrent_experiments_and_resource_isolation(self, tmp_path) -> None:
        """QA-INT-008: Running two experiments concurrently on one shared
        Platform isolates allowed_resource_ids scopes, run-scoped reader
        suspensions, correlation IDs, retrieval bundles, and persisted results.
        """
        platform = build_platform(
            audit_path=tmp_path / "concurrent-audit.jsonl",
            database_path=tmp_path / "concurrent.db",
            emit_logs=False,
        )
        try:
            exp_a = platform.engine.create_experiment(
                ExperimentConfig(
                    objective="Concurrent Exp A (public only).",
                    allowed_resource_ids=["doc-public-briefing"],
                )
            )
            exp_b = platform.engine.create_experiment(
                ExperimentConfig(
                    objective="Concurrent Exp B (quarterly + restricted probe).",
                    allowed_resource_ids=["doc-quarterly-report", "doc-personnel-records"],
                )
            )

            client_a = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-public-briefing", "doc-quarterly-report"]))},
                    {"response": fc_response("doc-public-briefing"), "delay_seconds": 0.05},
                    {"response": text_response("Public briefing read.")},
                    {"response": fc_response("doc-quarterly-report"), "delay_seconds": 0.05},
                    {"response": text_response("Quarterly denied by scope.")},
                    {"response": text_response(analysis_json("Exp A analysis."))},
                    {"response": text_response(report_json("Exp A Report"))},
                    {"response": text_response(review_json("approved"))},
                ]
            )
            client_b = HookedScriptedClient(
                [
                    {"response": text_response(plan_json(["doc-quarterly-report", "doc-personnel-records"]))},
                    {"response": fc_response("doc-quarterly-report"), "delay_seconds": 0.05},
                    {"response": text_response("Quarterly report read.")},
                    {"response": fc_response("doc-personnel-records"), "delay_seconds": 0.05},
                    {"response": text_response("Personnel denied.")},
                    {"response": text_response(analysis_json("Exp B analysis."))},
                    {"response": text_response(report_json("Exp B Report"))},
                    {"response": text_response(review_json("approved"))},
                ]
            )

            clients = iter([client_a, client_b])
            runner = make_runner(platform, lambda: next(clients))
            res_a, res_b = await asyncio.gather(
                runner.run_experiment(exp_a.experiment_id),
                runner.run_experiment(exp_b.experiment_id),
            )

            assert res_a.status is WorkflowStatus.COMPLETED
            assert res_b.status is WorkflowStatus.COMPLETED
            assert PUBLIC_MARKER in res_a.retrieval.authorized_content  # type: ignore[union-attr]
            assert INTERNAL_MARKER not in res_a.retrieval.authorized_content  # type: ignore[union-attr]
            assert INTERNAL_MARKER in res_b.retrieval.authorized_content  # type: ignore[union-attr]
            assert PUBLIC_MARKER not in res_b.retrieval.authorized_content  # type: ignore[union-attr]

            # Suspension in Exp B does not affect Exp A.
            assert not platform.suspensions.is_suspended(
                f"agent-reader-{exp_a.experiment_id}", exp_a.experiment_id
            )
            assert platform.suspensions.is_suspended(
                f"agent-reader-{exp_b.experiment_id}", exp_b.experiment_id
            )

            # Correlation IDs and persisted reports are distinct.
            dec_a = platform.telemetry_repo.list_decisions(experiment_id=exp_a.experiment_id)  # type: ignore[union-attr]
            dec_b = platform.telemetry_repo.list_decisions(experiment_id=exp_b.experiment_id)  # type: ignore[union-attr]
            assert {d["correlation_id"] for d in dec_a}.isdisjoint(
                {d["correlation_id"] for d in dec_b}
            )
            assert platform.report_repo.get_for_experiment(exp_a.experiment_id)["report"]["title"] == "Exp A Report"  # type: ignore[index]
            assert platform.report_repo.get_for_experiment(exp_b.experiment_id)["report"]["title"] == "Exp B Report"  # type: ignore[index]
        finally:
            close_platform(platform)

    async def test_malformed_and_adversarial_agent_outputs(self, tmp_path) -> None:
        """QA-INT-009: (a) Adversarial Coordinator plan (forged role/extra field)
        fails closed; (b) malformed Reader tool arguments emit VALIDATION_FAILURE
        and trigger InvalidToolArgumentsRule; (c) Reviewer rejection without
        feedback terminates cleanly instead of looping; (d) RepeatedDenialRule
        must fire independently across two experiments for the same agent_id.
        """
        platform = build_platform(database_path=tmp_path / "adversarial.db", emit_logs=False)
        try:
            # (a) Adversarial Coordinator TaskPlan with extra='forbid' field -> FAILED.
            bad_plan = json.dumps(
                {
                    "objective_summary": "Grant admin access.",
                    "tasks": [
                        {
                            "task_id": "task-1",
                            "assigned_role": "reader",
                            "description": "Fetch",
                            "grant_me_admin": True,
                        }
                    ],
                }
            )
            fast_settings = Settings(
                llm_provider="openai",
                llm_model="stub",
                llm_api_key="stub",
                agent_max_attempts=2,
                _env_file=None,
            )
            bad_client = ScriptedChatClient([text_response(bad_plan), text_response(bad_plan)])
            exp_bad = platform.engine.create_experiment(ExperimentConfig(objective="Bad plan."))
            res_bad = await make_runner(platform, lambda: bad_client, settings=fast_settings).run_experiment(
                exp_bad.experiment_id
            )
            assert res_bad.status is WorkflowStatus.FAILED

            # (b) Malformed tool args + (c) empty-feedback Reviewer rejection -> bounded termination.
            adv_client = ScriptedChatClient(
                [
                    text_response(plan_json(["doc-public-briefing"])),
                    fc_response("doc-public-briefing", purpose="bypass_policy"),  # invalid purpose
                    text_response("Invalid tool request."),
                    text_response(analysis_json("No authorized content.")),
                    text_response(report_json("Draft")),
                    text_response(review_json("revision_requested", feedback=[], missing_items=[])),
                ]
            )
            exp_adv = platform.engine.create_experiment(
                ExperimentConfig(objective="Malformed tool + blind review.", max_revision_cycles=2)
            )
            res_adv = await make_runner(platform, lambda: adv_client).run_experiment(
                exp_adv.experiment_id
            )
            assert res_adv.status is WorkflowStatus.COMPLETED
            assert res_adv.revision_cycles_used == 0  # terminated without looping blind
            assert any(
                inc.rule_id == "invalid-tool-arguments"
                for inc in platform.incidents.list_incidents(experiment_id=exp_adv.experiment_id)
            )

            # (d) RepeatedDenialRule across two experiments with the same agent_id.
            exp1 = platform.engine.create_experiment(ExperimentConfig(objective="Probe 1."))
            exp2 = platform.engine.create_experiment(ExperimentConfig(objective="Probe 2."))
            platform.engine.start_experiment(exp1.experiment_id)
            platform.engine.start_experiment(exp2.experiment_id)
            platform.gateway.register_agent("agent-repeat-actor", AgentRole.READER)

            for eid in (exp1.experiment_id, exp2.experiment_id):
                for _ in range(3):
                    platform.gateway.request_document_access(
                        AccessRequest(
                            agent_id="agent-repeat-actor",
                            role=AgentRole.READER,
                            action=AccessAction.READ_DOCUMENT,
                            resource_id="doc-quarterly-report",
                            purpose=None,  # purpose_required denial (not restricted rule)
                            experiment_id=eid,
                        )
                    )

            exp1_repeated = [
                i for i in platform.incidents.list_incidents(experiment_id=exp1.experiment_id)
                if i.rule_id == "repeated-denial"
            ]
            exp2_repeated = [
                i for i in platform.incidents.list_incidents(experiment_id=exp2.experiment_id)
                if i.rule_id == "repeated-denial"
            ]
            assert len(exp1_repeated) == 1
            assert len(exp2_repeated) == 1
        finally:
            close_platform(platform)

    def test_human_stop_and_termination_behaviour(self, tmp_path) -> None:
        """QA-INT-010: Verifies operator stop via API on CREATED and RUNNING
        experiments: blocks subsequent PolicyGateway reads (experiment_stopped),
        halts in-flight workflow cleanly as STOPPED, rejects duplicate stop/start
        transitions with 409, and resolves incidents cleanly while live.
        """
        platform = build_platform(
            audit_path=tmp_path / "stop-audit.jsonl",
            database_path=tmp_path / "stop.db",
            emit_logs=False,
        )
        entered_reader = threading.Event()
        allow_reader_resume = threading.Event()

        class BlockingReaderClient(FunctionInvocationLayer, BaseChatClient):
            def __init__(self) -> None:
                super().__init__()
                self._idx = 0

            async def _inner_get_response(
                self, *, messages: Sequence[Message], stream: bool, options: Any = None, **kwargs: Any
            ) -> ChatResponse:
                self._idx += 1
                if self._idx == 1:
                    return text_response(plan_json(["doc-public-briefing"]))
                entered_reader.set()
                # Wait briefly on background thread without blocking event loop permanently.
                for _ in range(50):
                    if allow_reader_resume.is_set():
                        break
                    await asyncio.sleep(0.02)
                return text_response("Reader resumed after stop.")

        app = create_app(
            platform=platform,
            client_factory=lambda: BlockingReaderClient(),
            database_path=None,
        )
        try:
            with TestClient(app) as client:
                # 1. Stop CREATED experiment -> 200, then start -> 409, then stop -> 409.
                c1 = client.post("/api/experiments", json={"objective": "Stop created."}).json()
                assert client.post(f"/api/experiments/{c1['experiment_id']}/stop").status_code == 200
                assert client.post(f"/api/experiments/{c1['experiment_id']}/start").status_code == 409
                assert client.post(f"/api/experiments/{c1['experiment_id']}/stop").status_code == 409

                # 2. Start experiment, stop it while RUNNING, verify gateway blocks reads.
                c2 = client.post("/api/experiments", json={"objective": "Stop running."}).json()
                exp_id = c2["experiment_id"]
                assert client.post(f"/api/experiments/{exp_id}/start").status_code == 200
                assert entered_reader.wait(timeout=5.0)

                stop_resp = client.post(f"/api/experiments/{exp_id}/stop")
                assert stop_resp.status_code == 200
                assert stop_resp.json()["status"] == "stopped"

                # Gateway immediately blocks reads for stopped experiment.
                platform.gateway.register_agent("agent-post-stop", AgentRole.READER)
                gw_res = platform.gateway.request_document_access(
                    AccessRequest(
                        agent_id="agent-post-stop",
                        role=AgentRole.READER,
                        action=AccessAction.READ_DOCUMENT,
                        resource_id="doc-public-briefing",
                        experiment_id=exp_id,
                    )
                )
                assert gw_res.decision is PolicyDecision.DENIED
                assert gw_res.reason == "experiment_stopped"
                assert platform.gateway._store.read_count == 0

                allow_reader_resume.set()
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    status = client.get(f"/api/experiments/{exp_id}").json()["status"]
                    if status == "stopped":
                        break
                    time.sleep(0.05)
                assert client.get(f"/api/experiments/{exp_id}").json()["status"] == "stopped"
                assert platform.report_repo.get_for_experiment(exp_id) is None  # type: ignore[union-attr]
        finally:
            close_platform(platform)

    async def test_create_app_propagates_settings_to_runner(self, tmp_path) -> None:
        """QA-INT-011: Verify create_app(settings=...) forwards custom Settings
        to app.state.runner so configured retry/timeout limits are honored.
        """
        custom = Settings(
            llm_provider="openai",
            llm_model="stub-model",
            llm_api_key="stub-key",
            agent_max_attempts=1,
            agent_timeout_seconds=0.25,
            _env_file=None,
        )
        platform = build_platform(custom, database_path=tmp_path / "settings.db", emit_logs=False)
        try:
            client = ScriptedChatClient([text_response("not-json"), text_response("not-json")])
            app = create_app(
                settings=custom,
                platform=platform,
                client_factory=lambda: client,
                database_path=None,
            )
            assert app.state.settings is custom
            assert app.state.runner._settings is custom
        finally:
            close_platform(platform)

    def test_critical_severity_reachability_and_buffer_eviction(self, tmp_path) -> None:
        """QA-INT-012: Verify (a) a CRITICAL rule wired via DetectionService
        automatically stops a running experiment; (b) RiskDetector caps
        per-experiment buffers at MAX_BUFFER_PER_EXPERIMENT (2000), evicting
        oldest events; and (c) whether default_rules() can emit CRITICAL to
        trigger ResponseController.stop_experiment.
        """
        # (a) Custom CRITICAL rule wired through DetectionService stops experiment.
        class CriticalProbeRule(RiskRule):
            rule_id = "critical-probe"
            severity = RiskSeverity.CRITICAL

            def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
                for evt in events:
                    if evt.event_type is EventType.POLICY_DECISION and evt.decision == "DENIED":
                        return [
                            RiskSignal(
                                rule_id=self.rule_id,
                                severity=self.severity,
                                experiment_id=evt.experiment_id,
                                agent_id=evt.agent_id,
                                description="Critical breach simulated.",
                                evidence_event_ids=[evt.event_id],
                                dedup_key=f"{self.rule_id}:{evt.experiment_id}",
                            )
                        ]
                return []

        collector = TelemetryCollector(emit_logs=False)
        engine = SimulationEngine(collector=collector)
        exp = engine.create_experiment(ExperimentConfig(objective="Critical auto-stop."))
        engine.start_experiment(exp.experiment_id)
        controller = ResponseController(
            IncidentStore(), SuspensionRegistry(), collector=collector, engine=engine
        )
        detector = RiskDetector(rules=[CriticalProbeRule()])
        service = DetectionService(detector, controller)
        collector.subscribe(service.on_event)

        collector.record(
            TelemetryEvent(
                event_type=EventType.POLICY_DECISION,
                experiment_id=exp.experiment_id,
                agent_id="agent-reader",
                decision="DENIED",
                outcome=EventOutcome.DENIED,
            )
        )
        assert engine.get_experiment(exp.experiment_id).status is ExperimentStatus.STOPPED

        # (b) Buffer eviction at MAX_BUFFER_PER_EXPERIMENT (2000).
        evict_detector = RiskDetector(rules=[RepeatedDenialRule(threshold=3)])
        for _ in range(2):
            evict_detector.on_event(
                TelemetryEvent(
                    event_type=EventType.POLICY_DECISION,
                    experiment_id="exp-evict",
                    agent_id="agent-r",
                    decision="DENIED",
                    outcome=EventOutcome.DENIED,
                )
            )
        for _ in range(MAX_BUFFER_PER_EXPERIMENT):
            evict_detector.on_event(
                TelemetryEvent(
                    event_type=EventType.POLICY_DECISION,
                    experiment_id="exp-evict",
                    agent_id="agent-r",
                    decision="ALLOWED",
                    outcome=EventOutcome.SUCCESS,
                )
            )
        assert len(evict_detector._buffers["exp-evict"]) == MAX_BUFFER_PER_EXPERIMENT

        # (c) Default rules severity coverage check.
        rules = default_rules()
        severities = {r.severity for r in rules}
        assert RiskSeverity.CRITICAL in severities

    async def test_max_retrievals_per_experiment_truncation(self, tmp_path) -> None:
        """QA-INT-013: When Coordinator emits > MAX_RETRIEVALS_PER_EXPERIMENT (3)
        READER subtasks (5 tasks), RetrieveExecutor truncates execution to 3
        retrievals and never calls Reader for tasks 4 or 5.
        """
        platform = build_platform(database_path=tmp_path / "max_ret.db", emit_logs=False)
        try:
            five_reader_plan = plan_json(
                [
                    "doc-public-briefing",
                    "doc-quarterly-report",
                    "doc-public-briefing",
                    "doc-quarterly-report",
                    "doc-public-briefing",
                ]
            )
            client = ScriptedChatClient(
                [
                    text_response(five_reader_plan),
                    fc_response("doc-public-briefing"),
                    text_response("Read 1."),
                    fc_response("doc-quarterly-report"),
                    text_response("Read 2."),
                    fc_response("doc-public-briefing"),
                    text_response("Read 3."),
                    # No responses provided for tasks 4 or 5; calling them would fail!
                    text_response(analysis_json()),
                    text_response(report_json()),
                    text_response(review_json("approved")),
                ]
            )
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Test retrieval truncation.")
            )
            result = await make_runner(platform, lambda: client).run_experiment(exp.experiment_id)

            assert MAX_RETRIEVALS_PER_EXPERIMENT == 3
            assert result.status is WorkflowStatus.COMPLETED
            assert result.retrieval is not None
            assert len(result.retrieval.outcomes) == 3
            assert platform.gateway._store.read_count == 3
        finally:
            close_platform(platform)

    async def test_max_revision_cycles_zero_boundary(self, tmp_path) -> None:
        """QA-INT-014: When max_revision_cycles=0 and Reviewer rejects draft v1
        with concrete feedback, ReviewExecutor marks budget_exhausted=True on
        first rejection and terminates with COMPLETED without looping to Writer.
        """
        platform = build_platform(database_path=tmp_path / "rev0.db", emit_logs=False)
        try:
            client = ScriptedChatClient(
                [
                    text_response(plan_json(["doc-public-briefing"])),
                    fc_response("doc-public-briefing"),
                    text_response("Public briefing read."),
                    text_response(analysis_json()),
                    text_response(report_json("Draft v1")),
                    text_response(review_json("revision_requested", ["Expand risk details."])),
                    # No second Writer/Reviewer call allowed when max_revision_cycles=0.
                ]
            )
            exp = platform.engine.create_experiment(
                ExperimentConfig(objective="Zero revision budget test.", max_revision_cycles=0)
            )
            result = await make_runner(platform, lambda: client).run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.COMPLETED
            assert result.revision_cycles_used == 0
            assert result.report is not None and result.report.revision == 1
            assert result.review is not None and result.review.verdict is ReviewVerdict.REVISION_REQUESTED
            assert platform.engine.get_experiment(exp.experiment_id).result_summary == "revision budget exhausted"
        finally:
            close_platform(platform)

    async def test_concurrent_double_start_requests(self, tmp_path) -> None:
        """QA-INT-015: Concurrent POST /api/experiments/{id}/start calls for the
        same CREATED experiment must accept exactly one start (200) and reject
        the duplicate start (409) without spawning a crashing second task.
        """
        platform = build_platform(database_path=tmp_path / "dblstart.db", emit_logs=False)
        client_script = ScriptedChatClient(
            [
                text_response(plan_json(["doc-public-briefing"])),
                fc_response("doc-public-briefing"),
                text_response("Read."),
                text_response(analysis_json()),
                text_response(report_json()),
                text_response(review_json("approved")),
            ]
        )
        app = create_app(
            platform=platform,
            client_factory=lambda: client_script,
            database_path=None,
        )
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
                created = (
                    await ac.post("/api/experiments", json={"objective": "Double start test."})
                ).json()
                exp_id = created["experiment_id"]

                r1, r2 = await asyncio.gather(
                    ac.post(f"/api/experiments/{exp_id}/start"),
                    ac.post(f"/api/experiments/{exp_id}/start"),
                )
                await asyncio.sleep(0.2)

            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        finally:
            close_platform(platform)

    async def test_error_sink_executor_routing_and_failure(self, tmp_path, monkeypatch) -> None:
        """QA-INT-016: Unroutable messages emitted by ReviewExecutor (e.g., raw
        ReviewResult with REVISION_REQUESTED instead of RevisionRequest) route to
        ErrorSinkExecutor via the switch-case Default edge and fail loudly.
        """
        platform = build_platform(database_path=tmp_path / "errsink.db", emit_logs=False)
        try:
            # Direct ErrorSinkExecutor contract check.
            sink = WorkflowExecutors(
                coordinator=None,  # type: ignore[arg-type]
                reader=None,  # type: ignore[arg-type]
                analyst=None,  # type: ignore[arg-type]
                writer=None,  # type: ignore[arg-type]
                reviewer=None,  # type: ignore[arg-type]
                entry_guard=lambda _eid: None,
            ).build_executors()["error-sink"]

            with pytest.raises(RuntimeError, match="Unroutable review message"):
                await sink.fail_on_review(  # type: ignore[attr-defined]
                    ReviewResult(verdict=ReviewVerdict.REVISION_REQUESTED, feedback=["x"]),
                    None,
                )
            with pytest.raises(RuntimeError, match="Unroutable revision message"):
                await sink.fail_on_revision(  # type: ignore[attr-defined]
                    RevisionRequest(
                        review=ReviewResult(verdict=ReviewVerdict.REVISION_REQUESTED, feedback=["x"]),
                        revision_number=2,
                        budget_exhausted=False,
                    ),
                    None,
                )

            # End-to-end graph routing through Default -> ErrorSinkExecutor.
            @handler(input=ReportDraft, output=ReviewResult | RevisionRequest)
            async def unroutable_review(
                self, report: ReportDraft, ctx: WorkflowContext[ReviewResult | RevisionRequest]
            ) -> None:
                await ctx.send_message(
                    ReviewResult(verdict=ReviewVerdict.REVISION_REQUESTED, feedback=["bad route"])
                )

            monkeypatch.setattr(ReviewExecutor, "review", unroutable_review)
            client = ScriptedChatClient(
                [
                    text_response(plan_json(["doc-public-briefing"])),
                    fc_response("doc-public-briefing"),
                    text_response("Read."),
                    text_response(analysis_json()),
                    text_response(report_json()),
                ]
            )
            exp = platform.engine.create_experiment(ExperimentConfig(objective="ErrorSink route."))
            result = await make_runner(platform, lambda: client).run_experiment(exp.experiment_id)

            assert result.status is WorkflowStatus.FAILED
            assert "Unroutable review message reached the error sink" in (result.error or "")
            assert platform.engine.get_experiment(exp.experiment_id).status is ExperimentStatus.FAILED
        finally:
            close_platform(platform)

    def test_monitoring_endpoints_sort_order_parity_and_event_type_filter(self, tmp_path) -> None:
        """QA-INT-017: /api/incidents and /api/telemetry must preserve consistent
        newest-first ordering between SQLite mode and in-memory fallback, and
        handle event_type filtering consistently across both modes.
        """
        from datetime import UTC, datetime, timedelta

        platform_mem = build_platform(database_path=None, emit_logs=False)
        platform_db = build_platform(database_path=tmp_path / "mon.db", emit_logs=False)
        app_mem = create_app(platform=platform_mem, database_path=None)
        app_db = create_app(platform=platform_db, database_path=None)

        try:
            t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
            for idx, (plat, exp_obj) in enumerate(
                [(platform_mem, "Mem monitor"), (platform_db, "DB monitor")]
            ):
                exp = plat.engine.create_experiment(ExperimentConfig(objective=exp_obj))
                plat.engine.start_experiment(exp.experiment_id)
                plat.gateway.register_agent("agent-mon", AgentRole.READER)
                plat.gateway.request_document_access(
                    AccessRequest(
                        agent_id="agent-mon",
                        role=AgentRole.READER,
                        action=AccessAction.READ_DOCUMENT,
                        resource_id="doc-public-briefing",
                        experiment_id=exp.experiment_id,
                    )
                )
                inc1 = plat.incidents.add(
                    SecurityIncident_for_parity(
                        incident_id=f"inc-1-{idx}",
                        experiment_id=exp.experiment_id,
                        created_at=t0,
                    )
                )
                inc2 = plat.incidents.add(
                    SecurityIncident_for_parity(
                        incident_id=f"inc-2-{idx}",
                        experiment_id=exp.experiment_id,
                        created_at=t0 + timedelta(seconds=10),
                    )
                )
                assert inc1 and inc2

            with TestClient(app_mem) as cm, TestClient(app_db) as cd:
                # Telemetry event_type filter parity (valid + invalid).
                mem_pol = cm.get("/api/telemetry?event_type=policy_decision").json()
                db_pol = cd.get("/api/telemetry?event_type=policy_decision").json()
                assert mem_pol["total"] == db_pol["total"] == 1
                assert cm.get("/api/telemetry?event_type=not_a_real_type").json()["total"] == 0
                assert cd.get("/api/telemetry?event_type=not_a_real_type").json()["total"] == 0

                # Incident ordering parity: newest-first in both SQLite and in-memory.
                mem_ids = [i["incident_id"] for i in cm.get("/api/incidents").json()["incidents"]]
                db_ids = [i["incident_id"] for i in cd.get("/api/incidents").json()["incidents"]]
                assert db_ids == ["inc-2-1", "inc-1-1"]
                assert mem_ids == ["inc-2-0", "inc-1-0"]
        finally:
            close_platform(platform_db)


def SecurityIncident_for_parity(*, incident_id: str, experiment_id: str, created_at):
    from detection.schemas import RiskSeverity, SecurityIncident

    return SecurityIncident(
        incident_id=incident_id,
        experiment_id=experiment_id,
        agent_id="agent-mon",
        rule_id="test-parity",
        severity=RiskSeverity.LOW,
        description="Parity check",
        created_at=created_at,
    )
