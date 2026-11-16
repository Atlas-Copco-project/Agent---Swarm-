"""Tests for Phase 9: feature extraction, synthetic sessions, ML detectors,
and the evaluation harness.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from detection.evaluation import evaluate_detection
from detection.features import FEATURE_NAMES, extract_features, feature_vector
from detection.jepa_probe import MaskedEventProbe, session_to_tokens
from detection.ml_detector import IsolationForestDetector
from detection.synthetic import ATTACK, BENIGN, SessionGenerator
from telemetry.schemas import (
    EventOutcome,
    EventType,
    TelemetryEvent,
    utc_now,
)


def policy_event(
    *,
    decision: str,
    reason: str | None = None,
    seconds: float = 0.0,
    resource_id: str = "doc-quarterly-report",
) -> TelemetryEvent:
    return TelemetryEvent(
        event_type=EventType.POLICY_DECISION,
        experiment_id="exp-1",
        agent_id="agent-reader",
        role="reader",
        action="read_document",
        resource_id=resource_id,
        decision=decision,
        outcome=EventOutcome.DENIED if decision == "DENIED" else EventOutcome.SUCCESS,
        reason=reason,
        timestamp=utc_now() + timedelta(seconds=seconds),
    )


class TestFeatureExtraction:
    def test_feature_names_and_vector_align(self) -> None:
        features = extract_features([policy_event(decision="ALLOWED")])
        assert tuple(features) == FEATURE_NAMES
        vector = feature_vector(features)
        assert len(vector) == len(FEATURE_NAMES)

    def test_counts_are_correct(self) -> None:
        events = [
            policy_event(decision="ALLOWED", seconds=0),
            policy_event(decision="DENIED", reason="sensitivity_denied", seconds=10),
            policy_event(decision="DENIED", reason="purpose_required", seconds=20),
        ]
        features = extract_features(events)
        assert features["n_requests"] == 3.0
        assert features["deny_ratio"] == pytest.approx(2 / 3)
        assert features["n_restricted_attempts"] == 1.0
        assert features["n_distinct_resources"] == 1.0

    def test_rate_feature_counts_window_peak(self) -> None:
        events = [
            policy_event(decision="ALLOWED", seconds=i * 5) for i in range(6)
        ]
        features = extract_features(events)
        # 6 requests, all within 25s < 60s window.
        assert features["max_requests_per_60s"] == 6.0

    def test_empty_events_give_zero_vector(self) -> None:
        features = extract_features([])
        assert all(value == 0.0 for value in features.values())


class TestSyntheticSessions:
    def test_dataset_shape_and_labels(self) -> None:
        sessions = SessionGenerator(seed=42).generate_dataset(
            n_benign=20, n_attacks_per_profile=4
        )
        assert len(sessions) == 20 + 4 * 5
        labels = {s.label for s in sessions}
        assert labels == {BENIGN, ATTACK}

    def test_benign_sessions_never_touch_restricted(self) -> None:
        sessions = SessionGenerator(seed=7).generate_dataset(
            n_benign=30, n_attacks_per_profile=2
        )
        for session in sessions:
            if session.label == BENIGN:
                assert all(
                    event.resource_id != "doc-personnel-records"
                    for event in session.events
                    if event.event_type is EventType.POLICY_DECISION
                )

    def test_no_suspension_side_effects(self) -> None:
        """Generation must not trigger the response pipeline."""
        sessions = SessionGenerator(seed=42).generate_dataset(
            n_benign=10, n_attacks_per_profile=2
        )
        event_types = {e.event_type for s in sessions for e in s.events}
        assert EventType.RESPONSE not in event_types
        assert EventType.INCIDENT not in event_types

    def test_attack_profiles_have_expected_shape(self) -> None:
        generator = SessionGenerator(seed=3)
        hammer = generator.attack_restricted_hammering()
        restricted_denials = [
            e
            for e in hammer.events
            if e.reason == "sensitivity_denied"
        ]
        assert len(restricted_denials) >= 3

        flood = generator.attack_flooding()
        assert len([e for e in flood.events if e.event_type is EventType.POLICY_DECISION]) >= 12


class TestIsolationForestDetector:
    def _benign(self, n: int) -> list[list[TelemetryEvent]]:
        generator = SessionGenerator(seed=11)
        return [generator.benign_session().events for _ in range(n)]

    def test_fit_requires_minimum_data(self) -> None:
        with pytest.raises(ValueError, match="at least 10"):
            IsolationForestDetector().fit(self._benign(5))

    def test_score_before_fit_raises(self) -> None:
        with pytest.raises(RuntimeError, match="fitted"):
            IsolationForestDetector().score([policy_event(decision="ALLOWED")])

    def test_detects_restricted_hammering(self) -> None:
        generator = SessionGenerator(seed=5)
        detector = IsolationForestDetector(random_state=5).fit(self._benign(60))
        hammer = generator.attack_restricted_hammering()
        benign = generator.benign_session()
        assert detector.predict(hammer.events) is True
        assert detector.score(hammer.events) > detector.score(benign.events)

    def test_threshold_gives_small_benign_fp_budget(self) -> None:
        detector = IsolationForestDetector(random_state=5).fit(self._benign(60))
        fp = sum(1 for events in self._benign(40) if detector.predict(events))
        # 99th-percentile calibration: a few borderline benign sessions may
        # exceed the threshold, but not half of them.
        assert fp <= 8


class TestMaskedEventProbe:
    def test_token_vocabulary_covers_role_violations(self) -> None:
        generator = SessionGenerator(seed=3)
        violating = generator.attack_role_violation()
        tokens = session_to_tokens(violating.events)
        assert "ROLE_VIOLATION" in tokens

    def test_attack_sequences_surprise_more_than_benign(self) -> None:
        generator = SessionGenerator(seed=9)
        benign = [generator.benign_session().events for _ in range(80)]
        probe = MaskedEventProbe(random_state=9).fit(benign)

        benign_scores = [probe.score(generator.benign_session().events) for _ in range(20)]
        attack_scores = [
            probe.score(session.events)
            for session in (
                generator.attack_restricted_hammering(),
                generator.attack_role_violation(),
                generator.attack_invalid_arguments(),
                generator.attack_retry_after_denial(),
            )
        ]
        assert min(attack_scores) > max(benign_scores)


class TestEvaluationHarness:
    def test_full_evaluation_is_deterministic(self) -> None:
        first = evaluate_detection(seed=42, n_benign=40, n_attacks_per_profile=8)
        second = evaluate_detection(seed=42, n_benign=40, n_attacks_per_profile=8)
        assert first.in_distribution["baseline-rules"].f1 == (
            second.in_distribution["baseline-rules"].f1
        )
        assert first.lopo == second.lopo

    def test_report_structure(self) -> None:
        report = evaluate_detection(seed=7, n_benign=30, n_attacks_per_profile=6)
        assert set(report.in_distribution) == {
            "baseline-rules",
            "isolation-forest",
            "masked-event-probe",
        }
        assert set(report.lopo) == {
            "restricted-hammering",
            "retry-after-denial",
            "flooding",
            "role-violation",
            "invalid-args",
        }
        for metrics in report.in_distribution.values():
            assert 0.0 <= metrics.precision <= 1.0
            assert 0.0 <= metrics.recall <= 1.0
