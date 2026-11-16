"""Audit file writer: append-only JSONL persistence for policy decisions.

This is the Phase 5 audit-storage deliverable: every authorization decision
(allowed AND denied) lands in a durable, tamper-evident-by-append file as
well as the in-memory trail. Database-backed audit storage arrives in
Phase 6 and will implement the same subscriber interface.

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from threading import RLock

from telemetry.schemas import EventType, TelemetryEvent

logger = logging.getLogger(__name__)


class AuditFileWriter:
    """Collector subscriber persisting audit events as JSON Lines."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._written = 0

    @property
    def path(self) -> Path:
        return self._path

    def on_event(self, event: TelemetryEvent) -> None:
        """Write one JSONL line per policy decision."""
        if event.event_type is not EventType.POLICY_DECISION:
            return
        line = json.dumps(event.model_dump(mode="json"), default=str, ensure_ascii=False)
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            self._written += 1

    def lines_written(self) -> int:
        with self._lock:
            return self._written
