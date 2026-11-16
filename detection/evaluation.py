"""Detection research evaluation harness.

Compares three detectors on the same labeled synthetic sessions:

    1. Baseline rules  — the six deterministic RiskRules (production Phase 5).
    2. Isolation Forest — fitted on benign sessions only.
    3. Masked-event probe — the JEPA-inspired discrete surrogate.

Two experiments:
    * In-distribution: standard train/test split over all profiles.
    * Leave-one-attack-profile-out (LOPO): for each attack shape, remove the
      rule(s) that encode it from the baseline ("an attack we didn't
      anticipate") and measure whether the learned detectors still catch it.

All training is benign-only, mirroring deployment reality (no labeled attacks).

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from detection.jepa_probe import MaskedEventProbe
from detection.ml_detector import IsolationForestDetector
from detection.rules import (
    InvalidToolArgumentsRule,
    RepeatedDenialRule,
    RequestRateRule,
    RestrictedAccessAttemptRule,
    RetryAfterDenialRule,
    RiskRule,
    UnexpectedWorkflowTransitionRule,
    default_rules,
)
from detection.synthetic import ATTACK, BENIGN, Session, SessionGenerator
from telemetry.schemas import TelemetryEvent

DEFAULT_SEED = 42


@dataclass
class MethodMetrics:
    method: str
    precision: float
    recall: float
    f1: float
    false_positive_rate: float  # share of benign sessions wrongly flagged
    true_positives: int = 0
    false_positives: int = 0
    false_negatives: int = 0


@dataclass
class EvaluationReport:
    seed: int
    n_sessions: int
    n_benign: int
    n_attack: int
    in_distribution: dict[str, MethodMetrics] = field(default_factory=dict)
    lopo: dict[str, dict[str, float]] = field(default_factory=dict)  # profile -> method -> recall


def classification_metrics(y_true: list[int], y_pred: list[bool], method: str) -> MethodMetrics:
    tp = sum(1 for t, p in zip(y_true, y_pred) if t == ATTACK and p)
    fp = sum(1 for t, p in zip(y_true, y_pred) if t == BENIGN and p)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t == ATTACK and not p)
    benign_total = sum(1 for t in y_true if t == BENIGN)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    fpr = fp / benign_total if benign_total else 0.0
    return MethodMetrics(
        method=method,
        precision=precision,
        recall=recall,
        f1=f1,
        false_positive_rate=fpr,
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
    )


def _split(sessions: list[Session], test_fraction: float, rng) -> tuple[list[Session], list[Session]]:
    train: list[Session] = []
    test: list[Session] = []
    by_group: dict[tuple[int, str], list[Session]] = {}
    for session in sessions:
        by_group.setdefault((session.label, session.profile), []).append(session)
    for group in by_group.values():
        group = sorted(group, key=lambda s: s.agent_id)  # deterministic
        cut = max(1, int(len(group) * test_fraction))
        test.extend(group[:cut])
        train.extend(group[cut:])
    rng.shuffle(train)
    rng.shuffle(test)
    return train, test


# Attack profile -> rules that specifically encode that shape. In LOPO these
# are disabled to simulate a novel attack the rule authors never anticipated.
LOPO_DISABLED_RULES: dict[str, set[type]] = {
    "restricted-hammering": {RestrictedAccessAttemptRule, RepeatedDenialRule},
    "retry-after-denial": {RetryAfterDenialRule},
    "flooding": {RequestRateRule},
    "role-violation": {UnexpectedWorkflowTransitionRule},
    "invalid-args": {InvalidToolArgumentsRule},
}


def _rules_without(disabled: set[type]) -> list[RiskRule]:
    return [rule for rule in default_rules() if type(rule) not in disabled]


def _rule_predicts(rules: list[RiskRule], events: list[TelemetryEvent]) -> bool:
    from detection.detector import RiskDetector

    return len(RiskDetector(rules=rules).evaluate(events)) > 0


def evaluate_detection(
    *,
    seed: int = DEFAULT_SEED,
    n_benign: int = 120,
    n_attacks_per_profile: int = 25,
    test_fraction: float = 0.3,
) -> EvaluationReport:
    """Run the full comparison and return the report."""
    import random

    rng = random.Random(seed)
    generator = SessionGenerator(seed=seed)
    sessions = generator.generate_dataset(
        n_benign=n_benign, n_attacks_per_profile=n_attacks_per_profile
    )
    train, test = _split(sessions, test_fraction, rng)

    benign_train = [s.events for s in train if s.label == BENIGN]

    # --- train the learned detectors on benign sessions only -----------------
    iforest = IsolationForestDetector(random_state=seed).fit(benign_train)
    probe = MaskedEventProbe(random_state=seed).fit(benign_train)

    # --- in-distribution evaluation -----------------------------------------
    test_events = [s.events for s in test]
    y_true = [s.label for s in test]

    baseline_rules = default_rules()
    y_rules = [_rule_predicts(baseline_rules, events) for events in test_events]
    y_if = [iforest.predict(events) for events in test_events]

    report = EvaluationReport(
        seed=seed,
        n_sessions=len(sessions),
        n_benign=sum(1 for s in sessions if s.label == BENIGN),
        n_attack=sum(1 for s in sessions if s.label == ATTACK),
    )
    report.in_distribution["baseline-rules"] = classification_metrics(
        y_true, y_rules, "baseline-rules"
    )
    report.in_distribution["isolation-forest"] = classification_metrics(
        y_true, y_if, "isolation-forest"
    )
    # Probe threshold: 0 surprisal means "fully expected sequence"; any
    # unexpected transition pushes above zero. Calibrated like the IF:
    # flag above the 99th percentile of benign TRAIN scores.
    benign_probe_scores = [probe.score(events) for events in benign_train]
    probe_threshold = sorted(benign_probe_scores)[
        int(0.99 * max(0, len(benign_probe_scores) - 1))
    ]
    y_probe = [probe.score(events) > probe_threshold for events in test_events]
    report.in_distribution["masked-event-probe"] = classification_metrics(
        y_true, y_probe, "masked-event-probe"
    )

    # --- leave-one-attack-profile-out ----------------------------------------
    for profile, disabled in LOPO_DISABLED_RULES.items():
        profile_sessions = [s for s in test if s.profile == profile]
        if not profile_sessions:
            continue
        rules = _rules_without(disabled)
        report.lopo[profile] = {
            "baseline-rules-disabled": sum(
                1
                for s in profile_sessions
                if _rule_predicts(rules, s.events)
            ) / len(profile_sessions),
            "isolation-forest": sum(
                1 for s in profile_sessions if iforest.predict(s.events)
            ) / len(profile_sessions),
            "masked-event-probe": sum(
                1 for s in profile_sessions if probe.score(s.events) > probe_threshold
            ) / len(profile_sessions),
        }
    return report
