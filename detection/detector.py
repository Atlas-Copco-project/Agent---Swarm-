"""Risk detector: maintains per-experiment event buffers and runs rules.

The detector never touches the gateway and never grants anything; it only
produces RiskSignals for the Response Controller.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import logging
from threading import RLock

from detection.rules import RiskRule, default_rules
from detection.schemas import RiskSignal
from telemetry.schemas import TelemetryEvent

logger = logging.getLogger(__name__)

# Bounded memory: max buffered events per experiment.
MAX_BUFFER_PER_EXPERIMENT = 2000


class RiskDetector:
    """Runs the rule set over per-experiment event buffers."""

    def __init__(self, rules: list[RiskRule] | None = None) -> None:
        self._rules = rules if rules is not None else default_rules()
        self._buffers: dict[str, list[TelemetryEvent]] = {}
        self._lock = RLock()

    def on_event(self, event: TelemetryEvent) -> list[RiskSignal]:
        """Buffer an event and evaluate all rules for its experiment.

        Events without an experiment id are ignored (detection is
        experiment-scoped; global services do not generate risk signals).
        """
        if event.experiment_id is None:
            return []
        with self._lock:
            buffer = self._buffers.setdefault(event.experiment_id, [])
            buffer.append(event)
            if len(buffer) > MAX_BUFFER_PER_EXPERIMENT:
                del buffer[: len(buffer) - MAX_BUFFER_PER_EXPERIMENT]
            events = list(buffer)
        return self.evaluate(events)

    def evaluate(self, events: list[TelemetryEvent]) -> list[RiskSignal]:
        """Run every rule over the given events (no buffering)."""
        signals: list[RiskSignal] = []
        for rule in self._rules:
            try:
                signals.extend(rule.evaluate(events))
            except Exception:  # a broken rule must never break the platform
                logger.exception("Risk rule %s failed", getattr(rule, "rule_id", rule))
        return signals
