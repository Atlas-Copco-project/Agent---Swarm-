"""Phase 9 research demo: rule-based vs ML-based detection comparison.

Requires no LLM key and no network. Trains on benign sessions only and
evaluates on labeled synthetic sessions produced through the REAL Policy
Gateway. Prints:

    1. In-distribution metrics (precision/recall/F1/false-positive rate)
    2. Leave-one-attack-profile-out recall (baseline with its rule disabled —
       simulating an attack shape no rule encodes)
    3. Ensemble (union) results — defense in depth

Run:  python scripts/phase9_demo.py
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from detection.evaluation import (
    LOPO_DISABLED_RULES,
    _rule_predicts,
    _rules_without,
    _split,
    classification_metrics,
    evaluate_detection,
)
from detection.jepa_probe import MaskedEventProbe
from detection.ml_detector import IsolationForestDetector
from detection.rules import default_rules
from detection.synthetic import BENIGN, SessionGenerator

SEED = 42


def main() -> int:
    report = evaluate_detection(seed=SEED)
    print(f"AgentSwarm detection research evaluation (seed={SEED})")
    print(
        f"dataset: {report.n_sessions} sessions "
        f"({report.n_benign} benign / {report.n_attack} attack, 5 attack profiles)"
    )

    print("\n=== In-distribution (held-out test split) ===")
    header = f"{'method':<22} {'precision':>9} {'recall':>8} {'f1':>7} {'fp-rate':>8}"
    print(header)
    for name, m in report.in_distribution.items():
        print(
            f"{name:<22} {m.precision:>9.3f} {m.recall:>8.3f} "
            f"{m.f1:>7.3f} {m.false_positive_rate:>8.3f}"
        )

    print("\n=== Leave-one-attack-profile-out (recall on the held-out profile) ===")
    print("baseline runs with its own rule(s) for the profile disabled.")
    for profile, recalls in report.lopo.items():
        cells = "  ".join(f"{k}={v:.2f}" for k, v in recalls.items())
        print(f"{profile:<22} {cells}")

    # Ensemble: any detector firing flags the session.
    rng = random.Random(SEED)
    sessions = SessionGenerator(seed=SEED).generate_dataset(
        n_benign=120, n_attacks_per_profile=25
    )
    train, test = _split(sessions, 0.3, rng)
    benign_train = [s.events for s in train if s.label == BENIGN]
    iforest = IsolationForestDetector(random_state=SEED).fit(benign_train)
    probe = MaskedEventProbe(random_state=SEED).fit(benign_train)
    probe_scores = sorted(probe.score(events) for events in benign_train)
    probe_threshold = probe_scores[int(0.99 * (len(probe_scores) - 1))]
    rules = default_rules()

    y_true = [s.label for s in test]
    y_ensemble = [
        _rule_predicts(rules, s.events)
        or iforest.predict(s.events)
        or probe.score(s.events) > probe_threshold
        for s in test
    ]
    ensemble = classification_metrics(y_true, y_ensemble, "ensemble-union")
    print("\n=== Ensemble (union of all three) ===")
    print(
        f"precision={ensemble.precision:.3f} recall={ensemble.recall:.3f} "
        f"f1={ensemble.f1:.3f} fp-rate={ensemble.false_positive_rate:.3f}"
    )

    print("\n=== LOPO recall with ML support (rules for the profile disabled) ===")
    for profile, disabled in LOPO_DISABLED_RULES.items():
        profile_sessions = [s for s in test if s.profile == profile]
        recall = sum(
            1
            for s in profile_sessions
            if _rule_predicts(_rules_without(disabled), s.events)
            or iforest.predict(s.events)
            or probe.score(s.events) > probe_threshold
        ) / len(profile_sessions)
        print(f"{profile:<22} ensemble-recall={recall:.2f}")

    print("\nPHASE 9 DEMO PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
