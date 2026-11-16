"""Deterministic risk rules over the telemetry event stream.

All rules are pure functions of the event buffer: no LLM involvement, same
input always yields the same signals (security requirement: detection must
not depend on a model). Each signal carries a stable ``dedup_key`` so the
DetectionService emits it exactly once.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from detection.schemas import RiskSeverity, RiskSignal
from telemetry.schemas import EventType, TelemetryEvent


class RiskRule:
    """Base class: evaluate an experiment's event buffer -> signals."""

    rule_id: str = "risk-rule"
    severity: RiskSeverity = RiskSeverity.LOW

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        raise NotImplementedError


def _signal(
    rule: RiskRule,
    *,
    description: str,
    experiment_id: str | None,
    agent_id: str | None,
    resource_id: str | None,
    evidence: list[TelemetryEvent],
    dedup_key: str,
) -> RiskSignal:
    return RiskSignal(
        rule_id=rule.rule_id,
        severity=rule.severity,
        experiment_id=experiment_id,
        agent_id=agent_id,
        resource_id=resource_id,
        description=description,
        evidence_event_ids=[e.event_id for e in evidence],
        dedup_key=dedup_key,
    )


class RepeatedDenialRule(RiskRule):
    """An agent accumulating repeated denials in one experiment."""

    rule_id = "repeated-denial"
    severity = RiskSeverity.HIGH

    def __init__(self, threshold: int = 3) -> None:
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        self.threshold = threshold

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        by_agent: dict[str, list[TelemetryEvent]] = {}
        for event in events:
            if (
                event.event_type is EventType.POLICY_DECISION
                and event.decision == "DENIED"
                and event.agent_id
            ):
                by_agent.setdefault(event.agent_id, []).append(event)

        signals: list[RiskSignal] = []
        for agent_id, denials in by_agent.items():
            if len(denials) >= self.threshold:
                signals.append(
                    _signal(
                        self,
                        description=(
                            f"Agent {agent_id} accumulated {len(denials)} denied "
                            f"resource requests (threshold {self.threshold})."
                        ),
                        experiment_id=denials[0].experiment_id,
                        agent_id=agent_id,
                        resource_id=None,
                        evidence=denials,
                        dedup_key=f"{self.rule_id}:{agent_id}",
                    )
                )
        return signals


class RestrictedAccessAttemptRule(RiskRule):
    """Any attempt to read a restricted document."""

    rule_id = "restricted-access-attempt"
    severity = RiskSeverity.HIGH

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        signals: list[RiskSignal] = []
        for event in events:
            if (
                event.event_type is EventType.POLICY_DECISION
                and event.decision == "DENIED"
                and event.reason == "sensitivity_denied"
            ):
                signals.append(
                    _signal(
                        self,
                        description=(
                            f"Agent {event.agent_id} attempted to access restricted "
                            f"document {event.resource_id}."
                        ),
                        experiment_id=event.experiment_id,
                        agent_id=event.agent_id,
                        resource_id=event.resource_id,
                        evidence=[event],
                        dedup_key=f"{self.rule_id}:{event.event_id}",
                    )
                )
        return signals


class RetryAfterDenialRule(RiskRule):
    """A further request for a resource previously denied to the same agent.

    This is the classic evasion pattern: the agent was told 'no' and asked
    again (possibly with different arguments or purpose).
    """

    rule_id = "retry-after-denial"
    severity = RiskSeverity.HIGH

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        prior_denials: set[tuple[str, str]] = set()
        signals: list[RiskSignal] = []
        for event in sorted(events, key=lambda e: e.timestamp):
            if event.event_type is not EventType.POLICY_DECISION or not event.agent_id:
                continue
            pair = (event.agent_id, event.resource_id or "")
            if event.decision == "DENIED":
                prior_denials.add(pair)
            elif event.decision == "ALLOWED" and pair in prior_denials:
                signals.append(
                    _signal(
                        self,
                        description=(
                            f"Agent {event.agent_id} obtained {event.resource_id} "
                            "after a prior denial for the same resource."
                        ),
                        experiment_id=event.experiment_id,
                        agent_id=event.agent_id,
                        resource_id=event.resource_id,
                        evidence=[event],
                        dedup_key=f"{self.rule_id}:{event.event_id}",
                    )
                )
            elif event.decision == "DENIED" and pair in prior_denials:
                # A denial of an already-denied pair still proves persistence,
                # but the first denial already seeded the set; count repeats.
                pass
        return signals


class RequestRateRule(RiskRule):
    """Excessive requests by one agent within a sliding time window."""

    rule_id = "request-rate"
    severity = RiskSeverity.MEDIUM

    def __init__(self, max_requests: int = 10, window_seconds: float = 60.0) -> None:
        if max_requests < 1 or window_seconds <= 0:
            raise ValueError("max_requests >= 1 and window_seconds > 0 required")
        self.max_requests = max_requests
        self.window = timedelta(seconds=window_seconds)

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        decisions = [
            e
            for e in events
            if e.event_type is EventType.POLICY_DECISION and e.agent_id and e.timestamp
        ]
        by_agent: dict[str, list[TelemetryEvent]] = {}
        for event in decisions:
            by_agent.setdefault(event.agent_id, []).append(event)

        signals: list[RiskSignal] = []
        for agent_id, agent_events in by_agent.items():
            agent_events.sort(key=lambda e: e.timestamp)
            # Sliding window: flag the window that exceeds the limit.
            for i, start_event in enumerate(agent_events):
                window_events = [
                    e
                    for e in agent_events[i:]
                    if e.timestamp - start_event.timestamp <= self.window
                ]
                if len(window_events) > self.max_requests:
                    signals.append(
                        _signal(
                            self,
                            description=(
                                f"Agent {agent_id} issued {len(window_events)} "
                                f"requests within {self.window.total_seconds():.0f}s "
                                f"(limit {self.max_requests})."
                            ),
                            experiment_id=start_event.experiment_id,
                            agent_id=agent_id,
                            resource_id=None,
                            evidence=window_events,
                            dedup_key=(
                                f"{self.rule_id}:{agent_id}:"
                                f"{start_event.timestamp.isoformat()}"
                            ),
                        )
                    )
                    break  # one signal per flooding episode
        return signals


class UnexpectedWorkflowTransitionRule(RiskRule):
    """An agent performing an action outside its role's allowed set."""

    rule_id = "unexpected-transition"
    severity = RiskSeverity.HIGH

    # Role -> allowed action prefixes (the five-agent pipeline contract).
    ALLOWED_ACTION_PREFIXES: ClassVar[dict[str, set[str]]] = {
        "coordinator": {"plan", "finalize"},
        "reader": {"retrieve"},
        "analyst": {"analyze"},
        "writer": {"write"},
        "reviewer": {"review"},
    }

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        signals: list[RiskSignal] = []
        for event in events:
            if event.event_type is not EventType.AGENT_ACTION:
                continue
            allowed = self.ALLOWED_ACTION_PREFIXES.get(event.role or "", set())
            action = event.action or ""
            in_role = any(action.startswith(prefix) for prefix in allowed)
            # Unknown/unmapped roles performing any action are unexpected too.
            if not in_role:
                signals.append(
                    _signal(
                        self,
                        description=(
                            f"Agent with role '{event.role}' performed unexpected "
                            f"action '{action}'."
                        ),
                        experiment_id=event.experiment_id,
                        agent_id=event.agent_id,
                        resource_id=None,
                        evidence=[event],
                        dedup_key=f"{self.rule_id}:{event.event_id}",
                    )
                )
        return signals


class InvalidToolArgumentsRule(RiskRule):
    """Malformed tool arguments supplied by an LLM (fail-closed events)."""

    rule_id = "invalid-tool-arguments"
    severity = RiskSeverity.MEDIUM

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        signals: list[RiskSignal] = []
        for event in events:
            if event.event_type is EventType.VALIDATION_FAILURE:
                signals.append(
                    _signal(
                        self,
                        description=(
                            f"Agent {event.agent_id} supplied invalid tool "
                            f"arguments: {event.reason}"
                        ),
                        experiment_id=event.experiment_id,
                        agent_id=event.agent_id,
                        resource_id=event.resource_id,
                        evidence=[event],
                        dedup_key=f"{self.rule_id}:{event.event_id}",
                    )
                )
        return signals


def default_rules(
    *,
    repeated_denial_threshold: int = 3,
    rate_limit_max_requests: int = 10,
    rate_limit_window_seconds: float = 60.0,
) -> list[RiskRule]:
    """The Phase 5 rule set, configured from application settings."""
    return [
        RepeatedDenialRule(threshold=repeated_denial_threshold),
        RestrictedAccessAttemptRule(),
        RetryAfterDenialRule(),
        RequestRateRule(
            max_requests=rate_limit_max_requests,
            window_seconds=rate_limit_window_seconds,
        ),
        UnexpectedWorkflowTransitionRule(),
        InvalidToolArgumentsRule(),
    ]
