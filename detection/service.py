"""Detection service: glues the telemetry stream to detection and response.

Subscribes to the TelemetryCollector, buffers events per experiment, runs
the RiskDetector, deduplicates signals, and hands each new signal to the
ResponseController exactly once.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import logging
from threading import RLock

from detection.detector import RiskDetector
from detection.response import ResponseController
from telemetry.schemas import EventType, TelemetryEvent

logger = logging.getLogger(__name__)

# Event types that carry security signal value; everything else is noise.
_SIGNAL_EVENT_TYPES = {
    EventType.POLICY_DECISION,
    EventType.AGENT_ACTION,
    EventType.VALIDATION_FAILURE,
}


class DetectionService:
    """Collector subscriber: event in -> (maybe) signal -> response."""

    def __init__(self, detector: RiskDetector, controller: ResponseController) -> None:
        self._detector = detector
        self._controller = controller
        self._emitted_keys: set[str] = set()
        self._lock = RLock()

    def on_event(self, event: TelemetryEvent) -> None:
        """Collector callback: evaluate and respond to new risk signals."""
        if event.event_type not in _SIGNAL_EVENT_TYPES:
            return
        # Never re-enter detection for events produced by responses.
        if event.event_type is EventType.AGENT_ACTION and event.action in {
            "suspend_agent",
            "stop_experiment",
            "record_incident",
        }:
            return
        signals = self._detector.on_event(event)
        for signal in signals:
            with self._lock:
                if signal.dedup_key in self._emitted_keys:
                    continue
                self._emitted_keys.add(signal.dedup_key)
            logger.info(
                "Risk signal %s (%s) for agent %s",
                signal.rule_id,
                signal.severity.value,
                signal.agent_id,
            )
            self._controller.handle_signal(signal)

    def emitted_signal_count(self) -> int:
        with self._lock:
            return len(self._emitted_keys)
