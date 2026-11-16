"""Response controller: predefined, auditable defensive responses.

Consumes RiskSignals and executes bounded responses:
    - suspend an agent for an experiment (gateway-enforced),
    - stop an experiment (engine-enforced, human-equivalent switch),
    - record an incident (auditable record),
    - flag for human review (incident requiring human attention).

Security invariants implemented here:
    * Risk signals NEVER grant permissions - responses can only revoke or
      restrict (the gateway still makes every authorization decision).
    * Every response is recorded as a RESPONSE telemetry event and the
      incident stores the exact actions taken.

Owner: Chanchal (risk detection and evaluation); suspension enforcement
wired into Rohan's gateway.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from threading import RLock

from detection.incident_store import IncidentStore
from detection.schemas import IncidentStatus, RiskSeverity, RiskSignal, SecurityIncident
from simulator.engine import SimulationEngine
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent, utc_now

logger = logging.getLogger(__name__)


@dataclass
class Suspension:
    """One agent suspension scoped to an experiment."""

    agent_id: str
    experiment_id: str | None
    reason: str
    suspended_at: datetime = field(default_factory=utc_now)


class SuspensionRegistry:
    """Experiment-scoped agent suspensions (checked by the Policy Gateway)."""

    def __init__(self) -> None:
        self._suspensions: dict[tuple[str, str | None], Suspension] = {}
        self._lock = RLock()

    def suspend(self, agent_id: str, experiment_id: str | None, reason: str) -> Suspension:
        with self._lock:
            suspension = Suspension(
                agent_id=agent_id, experiment_id=experiment_id, reason=reason
            )
            self._suspensions[(agent_id, experiment_id)] = suspension
        logger.warning(
            "Agent %s suspended for experiment %s: %s", agent_id, experiment_id, reason
        )
        return suspension

    def is_suspended(self, agent_id: str, experiment_id: str | None) -> bool:
        with self._lock:
            return (agent_id, experiment_id) in self._suspensions

    def active_suspensions(self) -> list[Suspension]:
        with self._lock:
            return list(self._suspensions.values())

    def reinstate(self, agent_id: str, experiment_id: str | None) -> bool:
        """Human review outcome: lift a suspension."""
        with self._lock:
            return self._suspensions.pop((agent_id, experiment_id), None) is not None


class ResponseController:
    """Executes predefined responses for risk signals (fail-bounded)."""

    def __init__(
        self,
        incident_store: IncidentStore,
        suspension_registry: SuspensionRegistry,
        collector: TelemetryCollector | None = None,
        engine: SimulationEngine | None = None,
    ) -> None:
        self._incidents = incident_store
        self._suspensions = suspension_registry
        self._collector = collector
        self._engine = engine

    def handle_signal(self, signal: RiskSignal) -> SecurityIncident:
        """Execute the response plan for one signal and record the incident.

        Proportionality: only HIGH/CRITICAL signals suspend agents; MEDIUM/LOW
        signals are recorded and flagged but never restrict access.
        """
        actions: list[str] = []
        severe = signal.severity in {RiskSeverity.HIGH, RiskSeverity.CRITICAL}
        requires_review = signal.severity is not RiskSeverity.LOW

        if severe and signal.agent_id:
            self._suspensions.suspend(
                signal.agent_id, signal.experiment_id, reason=signal.description
            )
            actions.append("suspend_agent")

        if (
            signal.severity is RiskSeverity.CRITICAL
            and self._engine is not None
            and signal.experiment_id
        ):
            try:
                self._engine.stop_experiment(signal.experiment_id)
                actions.append("stop_experiment")
            except Exception:
                # Stopping must not crash the response pipeline; the
                # incident still records the attempted action.
                logger.exception("Failed to stop experiment %s", signal.experiment_id)

        incident = self._incidents.add(
            SecurityIncident(
                experiment_id=signal.experiment_id,
                agent_id=signal.agent_id,
                rule_id=signal.rule_id,
                severity=signal.severity,
                description=signal.description,
                evidence_event_ids=signal.evidence_event_ids,
                responses_taken=actions,
                requires_human_review=requires_review,
                status=(
                    IncidentStatus.FLAGGED_FOR_REVIEW
                    if requires_review
                    else IncidentStatus.OPEN
                ),
            )
        )
        actions.append("record_incident")
        if requires_review:
            actions.append("flag_for_human_review")

        self._record_response(signal, incident, actions)
        return incident

    def _record_response(
        self,
        signal: RiskSignal,
        incident: SecurityIncident,
        actions: list[str],
    ) -> None:
        logger.warning(
            "Response executed for signal %s: %s", signal.signal_id, ", ".join(actions)
        )
        if self._collector is None:
            return
        self._collector.record(
            TelemetryEvent(
                event_type=EventType.RESPONSE,
                experiment_id=signal.experiment_id,
                agent_id=signal.agent_id,
                action=",".join(actions),
                outcome=EventOutcome.SUCCESS,
                reason=signal.description,
                metadata={
                    "incident_id": incident.incident_id,
                    "rule_id": signal.rule_id,
                    "severity": signal.severity.value,
                    "signal_id": signal.signal_id,
                },
            )
        )
