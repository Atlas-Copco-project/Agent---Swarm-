"""In-memory telemetry collector and audit view.

Phase 2/3 scope: append-only in-memory event log with structured-logging
emission, plus a filtered ``audit_trail()`` view over policy decisions.
Database persistence and OpenTelemetry export arrive in Phase 5.

The collector is deliberately dumb: it stores and emits, it never enforces.
Enforcement lives in security/ (Policy Gateway, Response Controller).

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

import logging
from threading import RLock

from config import get_settings
from logging_setup import configure_logging
from telemetry.schemas import EventType, TelemetryEvent

logger = logging.getLogger(__name__)


class TelemetryCollector:
    """Append-only collector; safe for concurrent use within one process.

    Supports ordered synchronous subscribers (audit file writer, detection
    service). Subscriber exceptions are contained: observability must never
    break the platform.
    """

    def __init__(self, *, emit_logs: bool = True) -> None:
        self._events: list[TelemetryEvent] = []
        self._lock = RLock()
        self._emit_logs = emit_logs
        self._subscribers: list = []

    def subscribe(self, callback) -> None:
        """Register a synchronous callback invoked with every recorded event."""
        with self._lock:
            self._subscribers.append(callback)

    def record(self, event: TelemetryEvent) -> TelemetryEvent:
        """Store an event, emit it to logs, and notify subscribers."""
        with self._lock:
            self._events.append(event)
            subscribers = list(self._subscribers)
        if self._emit_logs:
            logger.info(
                "telemetry_event",
                extra=event.model_dump(mode="json"),
            )
        for callback in subscribers:
            try:
                callback(event)
            except Exception:
                logger.exception("Telemetry subscriber failed; event %s kept", event.event_id)
        return event

    def get_events(
        self,
        *,
        experiment_id: str | None = None,
        event_type: EventType | None = None,
    ) -> list[TelemetryEvent]:
        """Return a snapshot copy of matching events (oldest first)."""
        with self._lock:
            events = list(self._events)
        if experiment_id is not None:
            events = [e for e in events if e.experiment_id == experiment_id]
        if event_type is not None:
            events = [e for e in events if e.event_type == event_type]
        return events

    def audit_trail(self, *, experiment_id: str | None = None) -> list[TelemetryEvent]:
        """All policy decisions for an experiment (or all experiments).

        This is the audit log required by the security invariants: every
        allowed AND denied authorization appears exactly once here.
        """
        return self.get_events(experiment_id=experiment_id, event_type=EventType.POLICY_DECISION)

    def clear(self) -> None:
        """Drop all events (used by tests and experiment resets)."""
        with self._lock:
            self._events.clear()


def default_collector() -> TelemetryCollector:
    """Collector wired to the process logger with configured log level."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_json=True)
    return TelemetryCollector(emit_logs=True)
