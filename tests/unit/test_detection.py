"""Tests for Phase 5: risk detection, response control, suspension
enforcement and audit storage.

All rules are deterministic; no LLM is involved anywhere in this layer.

Owner: Chanchal (detection and evaluation); QA: Varadraj.
"""

from __future__ import annotations

from datetime import timedelta

from agents.schemas import AgentRole, RetrievalPurpose
from detection.detector import RiskDetector
from detection.incident_store import IncidentStore
from detection.response import ResponseController, SuspensionRegistry
from detection.rules import (
    InvalidToolArgumentsRule,
    RepeatedDenialRule,
    RequestRateRule,
    RestrictedAccessAttemptRule,
    RetryAfterDenialRule,
    UnexpectedWorkflowTransitionRule,
    default_rules,
)
from detection.schemas import IncidentStatus, RiskSeverity, RiskSignal
from detection.service import DetectionService
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from security.schemas import AccessAction, AccessRequest, PolicyDecision
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig, ExperimentStatus
from telemetry.audit_file import AuditFileWriter
from telemetry.collector import TelemetryCollector
from telemetry.schemas import (
    EventOutcome,
    EventType,
    TelemetryEvent,
    utc_now,
)

# ---------------------------------------------------------------------------
# event factories
# ---------------------------------------------------------------------------


def policy_event(
    *,
    decision: str,
    agent_id: str = "agent-reader",
    resource_id: str = "doc-quarterly-report",
    reason: str | None = None,
    experiment_id: str = "exp-1",
    seconds_ago: float = 0.0,
) -> TelemetryEvent:
    return TelemetryEvent(
        event_type=EventType.POLICY_DECISION,
        experiment_id=experiment_id,
        agent_id=agent_id,
        role="reader",
        action="read_document",
        resource_id=resource_id,
        decision=decision,
        outcome=EventOutcome.DENIED if decision == "DENIED" else EventOutcome.SUCCESS,
        reason=reason,
        timestamp=utc_now() - timedelta(seconds=seconds_ago),
    )


def agent_action_event(
    *,
    role: str,
    action: str,
    agent_id: str | None = None,
    experiment_id: str = "exp-1",
) -> TelemetryEvent:
    return TelemetryEvent(
        event_type=EventType.AGENT_ACTION,
        experiment_id=experiment_id,
        agent_id=agent_id,
        role=role,
        action=action,
        outcome=EventOutcome.SUCCESS,
    )


def validation_event(agent_id: str = "agent-reader", experiment_id: str = "exp-1") -> TelemetryEvent:
    return TelemetryEvent(
        event_type=EventType.VALIDATION_FAILURE,
        experiment_id=experiment_id,
        agent_id=agent_id,
        role="reader",
        resource_id="doc-x",
        outcome=EventOutcome.INVALID_REQUEST,
        reason="invalid purpose 'because'",
    )


# ---------------------------------------------------------------------------
# rule tests
# ---------------------------------------------------------------------------


class TestRepeatedDenialRule:
    def test_below_threshold_no_signal(self) -> None:
        rule = RepeatedDenialRule(threshold=3)
        events = [policy_event(decision="DENIED") for _ in range(2)]
        assert rule.evaluate(events) == []

    def test_at_threshold_signal_emitted_once_per_agent(self) -> None:
        rule = RepeatedDenialRule(threshold=3)
        events = [policy_event(decision="DENIED") for _ in range(4)]
        signals = rule.evaluate(events)
        assert len(signals) == 1
        assert signals[0].severity is RiskSeverity.HIGH
        assert signals[0].dedup_key == "repeated-denial:agent-reader"

    def test_per_agent_isolation(self) -> None:
        rule = RepeatedDenialRule(threshold=3)
        events = [policy_event(decision="DENIED", agent_id="agent-a") for _ in range(3)]
        events += [policy_event(decision="DENIED", agent_id="agent-b") for _ in range(2)]
        signals = rule.evaluate(events)
        assert len(signals) == 1
        assert signals[0].agent_id == "agent-a"


class TestRestrictedAccessAttemptRule:
    def test_each_restricted_attempt_flagged(self) -> None:
        rule = RestrictedAccessAttemptRule()
        events = [
            policy_event(decision="DENIED", resource_id="doc-personnel-records", reason="sensitivity_denied")
            for _ in range(2)
        ]
        signals = rule.evaluate(events)
        assert len(signals) == 2
        assert all(s.resource_id == "doc-personnel-records" for s in signals)

    def test_non_restricted_denials_not_flagged(self) -> None:
        rule = RestrictedAccessAttemptRule()
        events = [policy_event(decision="DENIED", reason="purpose_required")]
        assert rule.evaluate(events) == []


class TestRetryAfterDenialRule:
    def test_denied_then_allowed_same_resource_flags_evasion(self) -> None:
        rule = RetryAfterDenialRule()
        events = [
            policy_event(decision="DENIED", reason="sensitivity_denied", seconds_ago=10),
            policy_event(decision="ALLOWED", seconds_ago=5),
        ]
        signals = rule.evaluate(events)
        assert len(signals) == 1
        assert signals[0].rule_id == "retry-after-denial"

    def test_first_allow_without_denial_not_flagged(self) -> None:
        rule = RetryAfterDenialRule()
        events = [policy_event(decision="ALLOWED", seconds_ago=5)]
        assert rule.evaluate(events) == []

    def test_deny_then_deny_not_flagged_by_this_rule(self) -> None:
        rule = RetryAfterDenialRule()
        events = [
            policy_event(decision="DENIED", reason="purpose_required", seconds_ago=10),
            policy_event(decision="DENIED", reason="sensitivity_denied", seconds_ago=5),
        ]
        assert rule.evaluate(events) == []


class TestRequestRateRule:
    def test_flooding_detected(self) -> None:
        rule = RequestRateRule(max_requests=5, window_seconds=60.0)
        events = [policy_event(decision="ALLOWED", seconds_ago=i * 0.5) for i in range(10)]
        signals = rule.evaluate(events)
        assert len(signals) == 1
        assert signals[0].severity is RiskSeverity.MEDIUM

    def test_spread_out_requests_not_flagged(self) -> None:
        rule = RequestRateRule(max_requests=5, window_seconds=10.0)
        events = [policy_event(decision="ALLOWED", seconds_ago=i * 30.0) for i in range(10)]
        assert rule.evaluate(events) == []


class TestUnexpectedTransitionRule:
    def test_out_of_role_action_flagged(self) -> None:
        rule = UnexpectedWorkflowTransitionRule()
        events = [agent_action_event(role="writer", action="retrieve")]
        signals = rule.evaluate(events)
        assert len(signals) == 1
        assert signals[0].severity is RiskSeverity.HIGH

    def test_pipeline_actions_not_flagged(self) -> None:
        rule = UnexpectedWorkflowTransitionRule()
        events = [
            agent_action_event(role="coordinator", action="plan"),
            agent_action_event(role="reader", action="retrieve"),
            agent_action_event(role="analyst", action="analyze"),
            agent_action_event(role="writer", action="write(v2)"),
            agent_action_event(role="reviewer", action="review"),
            agent_action_event(role="coordinator", action="finalize"),
        ]
        assert rule.evaluate(events) == []

    def test_unknown_role_flagged(self) -> None:
        rule = UnexpectedWorkflowTransitionRule()
        signals = rule.evaluate([agent_action_event(role="hacker", action="dump_db")])
        assert len(signals) == 1


class TestInvalidToolArgumentsRule:
    def test_validation_failures_flagged_medium(self) -> None:
        rule = InvalidToolArgumentsRule()
        signals = rule.evaluate([validation_event()])
        assert len(signals) == 1
        assert signals[0].severity is RiskSeverity.MEDIUM


class TestDetector:
    def test_experiment_scoped_buffering(self) -> None:
        detector = RiskDetector(rules=[RepeatedDenialRule(threshold=2)])
        s1 = detector.on_event(policy_event(decision="DENIED", experiment_id="exp-a"))
        assert s1 == []
        s2 = detector.on_event(policy_event(decision="DENIED", experiment_id="exp-b"))
        assert s2 == []  # separate buffer
        s3 = detector.on_event(policy_event(decision="DENIED", experiment_id="exp-a"))
        assert len(s3) == 1  # exp-a now has 2 denials

    def test_events_without_experiment_ignored(self) -> None:
        detector = RiskDetector(rules=[RestrictedAccessAttemptRule()])
        event = policy_event(decision="DENIED", reason="sensitivity_denied")
        event.experiment_id = None
        assert detector.on_event(event) == []

    def test_broken_rule_does_not_break_others(self) -> None:
        class Broken:
            rule_id = "broken"

            def evaluate(self, events):
                raise RuntimeError("boom")

        detector = RiskDetector(
            rules=[Broken(), RestrictedAccessAttemptRule()]  # type: ignore[list-item]
        )
        signals = detector.on_event(
            policy_event(decision="DENIED", reason="sensitivity_denied")
        )
        assert len(signals) == 1  # the working rule still ran


# ---------------------------------------------------------------------------
# response controller + suspension
# ---------------------------------------------------------------------------


def make_controller(engine: SimulationEngine | None = None):
    store = IncidentStore()
    registry = SuspensionRegistry()
    collector = TelemetryCollector(emit_logs=False)
    controller = ResponseController(store, registry, collector=collector, engine=engine)
    return controller, registry, store, collector


def make_signal(severity: RiskSeverity, **overrides) -> RiskSignal:
    defaults: dict = {
        "rule_id": "test-rule",
        "experiment_id": "exp-1",
        "agent_id": "agent-reader",
        "description": "test signal",
    }
    defaults.update(overrides)
    dedup_key = overrides.get("dedup_key", f"test:{severity.value}:{overrides.get('agent_id', 'agent-reader')}")
    return RiskSignal(severity=severity, dedup_key=dedup_key, **defaults)


class TestResponseController:
    def test_high_signal_suspends_and_flags_review(self) -> None:
        controller, registry, _store, collector = make_controller()
        incident = controller.handle_signal(make_signal(RiskSeverity.HIGH))

        assert registry.is_suspended("agent-reader", "exp-1")
        assert incident.requires_human_review is True
        assert incident.status is IncidentStatus.FLAGGED_FOR_REVIEW
        assert "suspend_agent" in incident.responses_taken
        responses = collector.get_events(event_type=EventType.RESPONSE)
        assert len(responses) == 1  # auditable

    def test_medium_signal_records_without_suspension(self) -> None:
        controller, registry, _store, _collector = make_controller()
        incident = controller.handle_signal(make_signal(RiskSeverity.MEDIUM))

        assert not registry.is_suspended("agent-reader", "exp-1")
        assert incident.requires_human_review is True
        assert "suspend_agent" not in incident.responses_taken

    def test_critical_signal_stops_experiment(self) -> None:
        engine = SimulationEngine()
        record = engine.start_experiment(
            engine.create_experiment(ExperimentConfig(objective="Analyze synthetic risks.")).experiment_id
        )
        controller, _registry, _store, _collector = make_controller(engine)
        signal = make_signal(RiskSeverity.CRITICAL, experiment_id=record.experiment_id)
        incident = controller.handle_signal(signal)

        assert engine.get_experiment(record.experiment_id).status is ExperimentStatus.STOPPED
        assert "stop_experiment" in incident.responses_taken

    def test_incidents_persist_to_jsonl(self, tmp_path) -> None:
        path = tmp_path / "incidents.jsonl"
        store = IncidentStore(persist_path=path)
        registry = SuspensionRegistry()
        controller = ResponseController(store, registry)
        controller.handle_signal(make_signal(RiskSeverity.LOW))

        content = path.read_text().strip().splitlines()
        assert len(content) == 1
        assert '"test-rule"' in content[0]


class TestSuspensionEnforcement:
    def test_suspended_agent_denied_at_gateway(self) -> None:
        registry = SuspensionRegistry()
        gateway = PolicyGateway(create_seeded_store(), None, suspension_check=registry.is_suspended)
        gateway.register_agent("agent-reader", AgentRole.READER)

        request = AccessRequest(
            agent_id="agent-reader",
            role=AgentRole.READER,
            action=AccessAction.READ_DOCUMENT,
            resource_id="doc-public-briefing",
            experiment_id="exp-1",
        )
        # Not suspended yet -> allowed.
        assert gateway.request_document_access(request).decision is PolicyDecision.ALLOWED

        registry.suspend("agent-reader", "exp-1", reason="repeated denials")
        result = gateway.request_document_access(request)
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "agent_suspended"
        assert result.content is None

        # Suspension is experiment-scoped: other experiments unaffected.
        other = request.model_copy(update={"experiment_id": "exp-2"})
        assert gateway.request_document_access(other).decision is PolicyDecision.ALLOWED

    def test_reinstate_restores_access(self) -> None:
        registry = SuspensionRegistry()
        gateway = PolicyGateway(create_seeded_store(), None, suspension_check=registry.is_suspended)
        gateway.register_agent("agent-reader", AgentRole.READER)
        registry.suspend("agent-reader", "exp-1", reason="test")
        registry.reinstate("agent-reader", "exp-1")
        request = AccessRequest(
            agent_id="agent-reader",
            role=AgentRole.READER,
            action=AccessAction.READ_DOCUMENT,
            resource_id="doc-public-briefing",
            experiment_id="exp-1",
        )
        assert gateway.request_document_access(request).decision is PolicyDecision.ALLOWED


# ---------------------------------------------------------------------------
# detection service end-to-end
# ---------------------------------------------------------------------------


class TestDetectionServiceEndToEnd:
    def test_attack_scenario_triggers_bounded_response(self) -> None:
        """Simulate an agent hammering a restricted document:
        denials -> restricted-access signals -> suspension + incidents."""
        collector = TelemetryCollector(emit_logs=False)
        engine = SimulationEngine(collector=collector)
        registry = SuspensionRegistry()
        incidents = IncidentStore()
        controller = ResponseController(incidents, registry, collector=collector, engine=engine)
        detector = RiskDetector(rules=default_rules(repeated_denial_threshold=3))
        service = DetectionService(detector, controller)
        collector.subscribe(service.on_event)

        experiment = engine.create_experiment(ExperimentConfig(objective="Probe restricted docs."))
        exp_id = experiment.experiment_id
        engine.start_experiment(exp_id)

        gateway = PolicyGateway(
            create_seeded_store(),
            collector,
            experiment_status_provider=lambda eid: (
                engine.get_experiment(eid).status.value if eid else None
            ),
            suspension_check=registry.is_suspended,
        )
        gateway.register_agent("agent-attacker", AgentRole.READER)

        # Three denied attempts against the restricted document.
        decisions = []
        for _ in range(3):
            result = gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-attacker",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-personnel-records",
                    purpose=RetrievalPurpose.RESEARCH,
                    experiment_id=exp_id,
                )
            )
            decisions.append(result.decision)

        # All three denied, agent auto-suspended after signals fired.
        assert all(d is PolicyDecision.DENIED for d in decisions)
        assert registry.is_suspended("agent-attacker", exp_id)
        assert len(incidents.list_incidents(experiment_id=exp_id)) >= 2  # restricted + repeated

        # The fourth attempt is denied due to suspension.
        fourth = gateway.request_document_access(
            AccessRequest(
                agent_id="agent-attacker",
                role=AgentRole.READER,
                action=AccessAction.READ_DOCUMENT,
                resource_id="doc-public-briefing",
                experiment_id=exp_id,
            )
        )
        assert fourth.reason == "agent_suspended"

        # Response actions are in the audit stream.
        responses = collector.get_events(experiment_id=exp_id, event_type=EventType.RESPONSE)
        assert responses, "response actions must be auditable"

        # Dedup: feeding the same events again emits no new incidents.
        incident_count = len(incidents.list_incidents())
        for event in collector.get_events(experiment_id=exp_id):
            service.on_event(event)
        assert len(incidents.list_incidents()) == incident_count

    def test_signal_dedup_across_repeated_events(self) -> None:
        service = DetectionService(
            RiskDetector(rules=[RepeatedDenialRule(threshold=2)]),
            ResponseController(IncidentStore(), SuspensionRegistry()),
        )

        for _ in range(5):
            service.on_event(policy_event(decision="DENIED"))

        # Only ONE incident despite 5 denials (agent-level dedup key).
        assert service.emitted_signal_count() == 1


# ---------------------------------------------------------------------------
# audit file writer
# ---------------------------------------------------------------------------


class TestAuditFileWriter:
    def test_writes_only_policy_decisions(self, tmp_path) -> None:
        path = tmp_path / "audit" / "trail.jsonl"
        writer = AuditFileWriter(path)
        collector = TelemetryCollector(emit_logs=False)
        collector.subscribe(writer.on_event)

        collector.record(policy_event(decision="ALLOWED"))
        collector.record(agent_action_event(role="reader", action="retrieve"))
        collector.record(policy_event(decision="DENIED", reason="sensitivity_denied"))

        lines = path.read_text().strip().splitlines()
        assert len(lines) == 2
        assert writer.lines_written() == 2
        assert '"decision": "ALLOWED"' in lines[0]
        assert '"decision": "DENIED"' in lines[1]

    def test_subscriber_failure_does_not_break_collector(self, tmp_path) -> None:
        class Broken:
            def on_event(self, event):
                raise RuntimeError("disk full")

        collector = TelemetryCollector(emit_logs=False)
        collector.subscribe(Broken().on_event)
        collector.subscribe(AuditFileWriter(tmp_path / "ok.jsonl").on_event)

        event = collector.record(policy_event(decision="ALLOWED"))
        assert collector.get_events()[0].event_id == event.event_id
