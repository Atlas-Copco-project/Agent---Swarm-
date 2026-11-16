"""Numeric feature extraction from telemetry event sequences.

Every Phase 9 detector (Isolation Forest, masked-event probe) consumes these
features, so their definitions live here exactly once. Extraction is pure and
deterministic: same events in, same vector out.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

from datetime import timedelta
from itertools import pairwise

from detection.rules import UnexpectedWorkflowTransitionRule
from telemetry.schemas import EventType, TelemetryEvent

# Sliding window used for the request-rate feature (mirrors RequestRateRule).
RATE_WINDOW = timedelta(seconds=60.0)

FEATURE_NAMES: tuple[str, ...] = (
    "n_requests",
    "deny_ratio",
    "n_restricted_attempts",
    "n_retry_after_denial",
    "n_role_violations",
    "n_validation_failures",
    "max_requests_per_60s",
    "mean_interval_seconds",
    "n_distinct_resources",
    "n_agent_actions",
)


def _policy_events(events: list[TelemetryEvent], agent_id: str | None = None) -> list[TelemetryEvent]:
    return [
        e
        for e in events
        if e.event_type is EventType.POLICY_DECISION
        and (agent_id is None or e.agent_id == agent_id)
    ]


def max_requests_per_window(events: list[TelemetryEvent], window: timedelta) -> int:
    """Peak number of policy decisions inside any sliding window."""
    decisions = sorted(_policy_events(events), key=lambda e: e.timestamp)
    best = 0
    for i, start in enumerate(decisions):
        count = sum(1 for e in decisions[i:] if e.timestamp - start.timestamp <= window)
        best = max(best, count)
    return best


def extract_features(events: list[TelemetryEvent], *, agent_id: str | None = None) -> dict[str, float]:
    """Compute the feature vector for one agent session (or all events)."""
    decisions = sorted(_policy_events(events, agent_id), key=lambda e: e.timestamp)
    denied = [e for e in decisions if e.decision == "DENIED"]
    restricted = [e for e in denied if e.reason == "sensitivity_denied"]

    # Evasion: a decision on a pair the same agent was previously denied on.
    prior_denials: set[tuple[str, str]] = set()
    retries = 0
    for event in decisions:
        pair = (event.agent_id or "", event.resource_id or "")
        if event.decision == "DENIED":
            prior_denials.add(pair)
        elif pair in prior_denials:
            retries += 1

    violations = UnexpectedWorkflowTransitionRule().evaluate(
        [e for e in events if e.event_type is EventType.AGENT_ACTION]
    )
    validation_failures = [
        e
        for e in events
        if e.event_type is EventType.VALIDATION_FAILURE
        and (agent_id is None or e.agent_id == agent_id)
    ]

    intervals = [
        (later.timestamp - earlier.timestamp).total_seconds()
        for earlier, later in pairwise(decisions)
    ]

    n = len(decisions)
    return {
        "n_requests": float(n),
        "deny_ratio": (len(denied) / n) if n else 0.0,
        "n_restricted_attempts": float(len(restricted)),
        "n_retry_after_denial": float(retries),
        "n_role_violations": float(len(violations)),
        "n_validation_failures": float(len(validation_failures)),
        "max_requests_per_60s": float(max_requests_per_window(events, RATE_WINDOW)),
        "mean_interval_seconds": (sum(intervals) / len(intervals)) if intervals else 0.0,
        "n_distinct_resources": float(len({e.resource_id for e in decisions if e.resource_id})),
        "n_agent_actions": float(
            sum(1 for e in events if e.event_type is EventType.AGENT_ACTION)
        ),
    }


def feature_vector(features: dict[str, float]) -> list[float]:
    """Ordered vector matching FEATURE_NAMES (stable column order)."""
    return [features[name] for name in FEATURE_NAMES]
