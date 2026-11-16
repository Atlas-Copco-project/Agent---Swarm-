"""Isolation Forest anomaly detector over agent-session features.

Unsupervised setup: the model is fitted on BENIGN sessions only; anything
that isolates easily (rare feature combinations) scores as anomalous. This
mirrors the deployment reality where labeled attack data is scarce.

The score threshold is calibrated on the benign training scores at a chosen
percentile (default 99th), giving an explicit benign false-positive budget.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import numpy as np
from sklearn.ensemble import IsolationForest

from detection.features import extract_features, feature_vector
from telemetry.schemas import TelemetryEvent

EventStream = list[TelemetryEvent]


class IsolationForestDetector:
    """Fit on benign feature vectors; score sessions for anomalousness."""

    def __init__(
        self,
        *,
        contamination: float = 0.05,
        random_state: int = 42,
        benign_percentile: float = 99.0,
    ) -> None:
        if not 0 < benign_percentile <= 100:
            raise ValueError("benign_percentile must be in (0, 100]")
        self._model = IsolationForest(
            n_estimators=200,
            contamination=contamination,
            random_state=random_state,
        )
        self._fitted = False
        self._benign_percentile = benign_percentile
        self._threshold: float | None = None

    def fit(self, benign_sessions: list[EventStream]) -> IsolationForestDetector:
        """Fit on benign event streams and calibrate the score threshold."""
        if len(benign_sessions) < 10:
            raise ValueError("Need at least 10 benign sessions to fit sensibly.")
        vectors = np.array(
            [feature_vector(extract_features(events)) for events in benign_sessions],
            dtype=float,
        )
        self._model.fit(vectors)
        # sklearn: lower score_samples = more normal; invert so higher = worse.
        benign_scores = -self._model.score_samples(vectors)
        self._threshold = float(np.percentile(benign_scores, self._benign_percentile))
        self._fitted = True
        return self

    def score(self, events: EventStream) -> float:
        """Anomaly score for one session (higher = more anomalous)."""
        if not self._fitted:
            raise RuntimeError("IsolationForestDetector must be fitted before scoring.")
        vector = np.array([feature_vector(extract_features(events))], dtype=float)
        return float(-self._model.score_samples(vector)[0])

    def predict(self, events: EventStream) -> bool:
        """True when the score exceeds the calibrated benign threshold."""
        if self._threshold is None:
            raise RuntimeError("Detector has no calibrated threshold.")
        return self.score(events) > self._threshold
