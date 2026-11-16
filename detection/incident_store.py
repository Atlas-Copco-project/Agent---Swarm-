"""Incident store: append-only registry of security incidents.

Phase 5 scope: in-memory with JSON-serializable records (the database
persistence layer in Phase 6 will implement the same interface).

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from threading import RLock

from detection.schemas import IncidentStatus, SecurityIncident

logger = logging.getLogger(__name__)


class IncidentStore:
    """In-memory incident registry with optional JSONL persistence."""

    def __init__(self, *, persist_path: Path | None = None, sink=None) -> None:
        self._incidents: dict[str, SecurityIncident] = {}
        self._lock = RLock()
        self._persist_path = persist_path
        self._sink = sink
        if persist_path is not None:
            persist_path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, incident: SecurityIncident) -> SecurityIncident:
        with self._lock:
            self._incidents[incident.incident_id] = incident
        self._append_jsonl(incident)
        self._push_to_sink(incident)
        logger.info("Incident recorded: %s (%s)", incident.incident_id, incident.rule_id)
        return incident

    def get(self, incident_id: str) -> SecurityIncident | None:
        with self._lock:
            return self._incidents.get(incident_id)

    def list_incidents(
        self,
        *,
        experiment_id: str | None = None,
        status: IncidentStatus | None = None,
    ) -> list[SecurityIncident]:
        with self._lock:
            incidents = list(self._incidents.values())
        if experiment_id is not None:
            incidents = [i for i in incidents if i.experiment_id == experiment_id]
        if status is not None:
            incidents = [i for i in incidents if i.status is status]
        return incidents

    def resolve(self, incident_id: str) -> SecurityIncident | None:
        """Human review outcome: mark an incident resolved."""
        with self._lock:
            incident = self._incidents.get(incident_id)
            if incident is not None:
                incident.status = IncidentStatus.RESOLVED
                incident.requires_human_review = False
            return incident

    def _push_to_sink(self, incident: SecurityIncident) -> None:
        if self._sink is None:
            return
        try:
            self._sink(incident)
        except Exception:
            logger.exception("Failed to persist incident %s", incident.incident_id)

    def _append_jsonl(self, incident: SecurityIncident) -> None:
        if self._persist_path is None:
            return
        try:
            with self._persist_path.open("a", encoding="utf-8") as handle:
                handle.write(incident.model_dump_json() + "\n")
        except OSError:
            logger.exception("Failed to persist incident to %s", self._persist_path)


def export_incidents_json(incidents: list[SecurityIncident], path: Path) -> None:
    """Bulk export helper for reports and later dashboard seeding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "\n".join(json.dumps(i.model_dump(mode="json"), default=str) for i in incidents)
    path.write_text(payload + "\n", encoding="utf-8")
