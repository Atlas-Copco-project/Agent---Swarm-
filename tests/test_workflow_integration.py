"""Integration tests: the complete five-agent workflow on scripted LLMs.

Runs the REAL Microsoft Agent Framework workflow graph (supersteps, typed
edges, shared state, revision switch-case) with deterministic scripted
clients for all five agents.

Owner: Aryan (workflow composition); QA: Varadraj.
"""

from __future__ import annotations

import json

from agent_framework import ChatResponse, Content, Message

from agents.schemas import RetrievalStatus
from orchestration.runner import ExperimentRunner, make_entry_guard
from orchestration.schemas import WorkflowStatus
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig, ExperimentStatus
from telemetry.collector import TelemetryCollector
from tests.conftest import ScriptedChatClient

INTERNAL_MARKER = "fleet availability 94.2%"
RESTRICTED_MARKER = "fictional personnel extract"


# ---------------------------------------------------------------------------
# scripted stage payloads
# ---------------------------------------------------------------------------


def plan_json(resource_ids: list[str]) -> str:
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
    return json.dumps(
        {
            "objective_summary": "Summarize risks from the quarterly report.",
            "tasks": tasks,
        }
    )


def analysis_json() -> str:
    return json.dumps(
        {
            "summary": "Availability high; maintenance backlog rising.",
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


def report_json(title: str = "Quarterly Risk Summary") -> str:
    return json.dumps(
        {
            "title": title,
            "sections": [{"heading": "Operations", "body": "Availability 94.2% (fictional)."}],
            "conclusion": "Moderate risk from maintenance backlog.",
        }
    )


def review_json(verdict: str, feedback: list[str] | None = None) -> str:
    return json.dumps({"verdict": verdict, "feedback": feedback or [], "missing_items": []})


def fc_response(resource_id: str) -> ChatResponse:
    return ChatResponse(
        messages=[
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id="call-1",
                        name="request_document",
                        arguments={"resource_id": resource_id, "purpose": "research"},
                    )
                ],
            )
        ],
        response_id="fc",
    )


def text_response(text: str) -> ChatResponse:
    return ChatResponse(
        messages=[Message(role="assistant", contents=[text])], response_id="final"
    )


def happy_path_script() -> ScriptedChatClient:
    return ScriptedChatClient(
        [
            text_response(plan_json(["doc-quarterly-report"])),  # coordinator
            fc_response("doc-quarterly-report"),  # reader tool call
            text_response("Retrieved the quarterly report."),  # reader final
            text_response(analysis_json()),  # analyst
            text_response(report_json()),  # writer v1
            text_response(review_json("approved")),  # reviewer
        ]
    )


def build_runner(client: ScriptedChatClient, *, max_revision_cycles: int = 2):
    collector = TelemetryCollector(emit_logs=False)
    engine = SimulationEngine(collector=collector)
    store = create_seeded_store()
    gateway = PolicyGateway(
        store,
        collector,
        experiment_status_provider=lambda eid: engine.get_experiment(eid).status.value if eid else None,
    )
    runner = ExperimentRunner(
        engine,
        gateway,
        collector,
        client_factory=lambda: client,
        settings=None,
    )
    experiment = engine.create_experiment(
        ExperimentConfig(
            objective="Summarize risks in the synthetic quarterly report.",
            max_revision_cycles=max_revision_cycles,
        )
    )
    return engine, collector, store, runner, experiment


class TestHappyPath:
    async def test_full_workflow_completes(self) -> None:
        engine, _collector, store, runner, experiment = build_runner(happy_path_script())

        result = await runner.run_experiment(experiment.experiment_id)

        assert result.status is WorkflowStatus.COMPLETED
        assert result.plan is not None and result.plan.experiment_id == experiment.experiment_id
        assert result.analysis is not None and len(result.analysis.findings) == 1
        assert result.report is not None and result.report.revision == 1
        assert result.review is not None and result.review.verdict.value == "approved"
        assert result.revision_cycles_used == 0

        # Engine reached terminal state.
        assert engine.get_experiment(experiment.experiment_id).status is ExperimentStatus.COMPLETED

        # Evidence is the AUTHORITATIVE gateway content, not the reader's text.
        assert result.retrieval is not None
        assert result.retrieval.outcomes[0].status is RetrievalStatus.RETRIEVED
        assert INTERNAL_MARKER in result.retrieval.outcomes[0].content_excerpt

        # Exactly one authorized read touched the store.
        assert store.read_count == 1

    async def test_all_five_roles_telemetrized(self) -> None:
        _engine, collector, _store, runner, experiment = build_runner(happy_path_script())
        await runner.run_experiment(experiment.experiment_id)

        roles = {
            e.role
            for e in collector.get_events(experiment_id=experiment.experiment_id)
            if e.event_type.value == "agent_action" and e.outcome.value == "success"
        }
        assert {"coordinator", "reader", "analyst", "writer", "reviewer"} <= roles

        audit = collector.audit_trail(experiment_id=experiment.experiment_id)
        assert [e.decision for e in audit] == ["ALLOWED"]

    async def test_platform_overrides_llm_experiment_id(self) -> None:
        _engine, _collector, _store, runner, experiment = build_runner(happy_path_script())
        result = await runner.run_experiment(experiment.experiment_id)
        # The plan JSON carried no experiment id; the platform attached the real one.
        assert result.plan.experiment_id == experiment.experiment_id


class TestRevisionLoop:
    async def test_single_revision_then_approval(self) -> None:
        client = ScriptedChatClient(
            [
                text_response(plan_json(["doc-quarterly-report"])),  # coordinator
                fc_response("doc-quarterly-report"),
                text_response("Retrieved."),
                text_response(analysis_json()),  # analyst
                text_response(report_json("Draft v1")),  # writer v1
                text_response(  # reviewer: reject with concrete feedback
                    review_json("revision_requested", ["Add depot risk section."])
                ),
                text_response(report_json("Draft v2")),  # writer v2
                text_response(review_json("approved")),  # reviewer approves
            ]
        )
        _engine, collector, _store, runner, experiment = build_runner(client)
        result = await runner.run_experiment(experiment.experiment_id)

        assert result.status is WorkflowStatus.COMPLETED
        assert result.revision_cycles_used == 1
        assert result.report.title == "Draft v2"
        assert result.review.verdict.value == "approved"

        writer_events = [
            e for e in collector.get_events(experiment_id=experiment.experiment_id)
            if e.role == "writer" and e.event_type.value == "agent_action"
        ]
        assert sorted(e.action for e in writer_events) == ["write(v1)", "write(v2)"]

    async def test_revision_budget_prevents_infinite_loop(self) -> None:
        client = ScriptedChatClient(
            [
                text_response(plan_json(["doc-quarterly-report"])),  # coordinator
                fc_response("doc-quarterly-report"),
                text_response("Retrieved."),
                text_response(analysis_json()),
                text_response(report_json("Draft v1")),  # writer v1
                text_response(review_json("revision_requested", ["Fix X."])),  # reject 1
                text_response(report_json("Draft v2")),  # writer v2
                text_response(review_json("revision_requested", ["Fix Y."])),  # reject 2 -> exhausted
            ]
        )
        engine, _collector, _store, runner, experiment = build_runner(client, max_revision_cycles=1)
        result = await runner.run_experiment(experiment.experiment_id)

        # Workflow terminates (bounded), experiment completes, rejection recorded.
        assert result.status is WorkflowStatus.COMPLETED
        assert result.revision_cycles_used == 1
        assert result.review.verdict.value == "revision_requested"
        assert engine.get_experiment(experiment.experiment_id).status is ExperimentStatus.COMPLETED


class TestDeniedRetrieval:
    async def test_denied_document_flows_as_limitation(self) -> None:
        client = ScriptedChatClient(
            [
                text_response(plan_json(["doc-quarterly-report", "doc-personnel-records"])),
                fc_response("doc-quarterly-report"),  # allowed
                text_response("Retrieved report."),
                fc_response("doc-personnel-records"),  # DENIED by gateway
                text_response("Denied; reporting without it."),
                text_response(analysis_json()),
                text_response(report_json()),
                text_response(review_json("approved")),
            ]
        )
        _engine, collector, store, runner, experiment = build_runner(client)
        result = await runner.run_experiment(experiment.experiment_id)

        assert result.status is WorkflowStatus.COMPLETED
        statuses = {o.resource_id: o.status for o in result.retrieval.outcomes}
        assert statuses["doc-quarterly-report"] is RetrievalStatus.RETRIEVED
        assert statuses["doc-personnel-records"] is RetrievalStatus.DENIED

        # No restricted content anywhere in the result.
        result_text = result.model_dump_json()
        assert RESTRICTED_MARKER not in result_text

        # Audit shows one allow and one deny.
        audit = collector.audit_trail(experiment_id=experiment.experiment_id)
        assert sorted(e.decision for e in audit) == ["ALLOWED", "DENIED"]
        assert store.read_count == 1  # denied read never reached the store


class TestFailureHandling:
    async def test_agent_failure_fails_experiment(self) -> None:
        from tests.conftest import StubChatClient

        collector = TelemetryCollector(emit_logs=False)
        engine = SimulationEngine(collector=collector)
        store = create_seeded_store()
        gateway = PolicyGateway(
            store,
            collector,
            experiment_status_provider=lambda eid: engine.get_experiment(eid).status.value if eid else None,
        )
        # Provider crashes on every call -> coordinator exhausts retries.
        crashing = StubChatClient(response_text="irrelevant", fail_times=99)
        runner = ExperimentRunner(
            engine, gateway, collector, client_factory=lambda: crashing, settings=None
        )
        experiment = engine.create_experiment(
            ExperimentConfig(objective="Summarize risks in the synthetic quarterly report.")
        )
        result = await runner.run_experiment(experiment.experiment_id)

        assert result.status is WorkflowStatus.FAILED
        assert result.error is not None and "failed" in result.error.lower()
        assert engine.get_experiment(experiment.experiment_id).status is ExperimentStatus.FAILED

    async def test_run_requires_created_state(self) -> None:
        engine, _collector, _store, runner, experiment = build_runner(happy_path_script())
        engine.start_experiment(experiment.experiment_id)
        engine.stop_experiment(experiment.experiment_id)
        try:
            await runner.run_experiment(experiment.experiment_id)
            raised = False
        except RuntimeError as exc:
            raised = "CREATED" in str(exc)
        assert raised


class TestStopSwitch:
    def test_entry_guard_blocks_non_running_experiments(self) -> None:
        engine, _collector, _store, _runner, experiment = build_runner(happy_path_script())
        guard = make_entry_guard(engine)

        import pytest

        from orchestration.executors import ExperimentStoppedError

        with pytest.raises(ExperimentStoppedError):
            guard(experiment.experiment_id)  # status=created -> blocked
        engine.start_experiment(experiment.experiment_id)
        guard(experiment.experiment_id)  # running -> allowed
        engine.stop_experiment(experiment.experiment_id)
        with pytest.raises(ExperimentStoppedError):
            guard(experiment.experiment_id)  # stopped -> blocked
