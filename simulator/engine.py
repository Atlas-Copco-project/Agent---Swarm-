"""Simulation engine: creates experiments and owns their lifecycle.

The engine is a platform service, not an agent. It never touches resources
and never makes policy decisions; it tracks state and emits lifecycle
telemetry so the dashboard (Phase 7) and risk detection (Phase 5) can observe
experiment progression.

Persistence is in-memory for Phases 2-5; the storage layer (Phase 6) will
wrap the same interface with SQLite.

Owner: Aryan (coordinator agent and simulator).
"""

from __future__ import annotations

import logging
from threading import RLock
from uuid import uuid4

from simulator.schemas import (
    ALLOWED_TRANSITIONS,
    ExperimentConfig,
    ExperimentRecord,
    ExperimentStatus,
    InvalidTransitionError,
)
from telemetry.collector import TelemetryCollector
from telemetry.schemas import (
    EventOutcome,
    EventType,
    TelemetryEvent,
    new_correlation_id,
    utc_now,
)

logger = logging.getLogger(__name__)


class ExperimentNotFoundError(KeyError):
    """Raised when an experiment id is unknown."""


class SimulationEngine:
    """Registry + state machine for experiments."""

    def __init__(
        self,
        collector: TelemetryCollector | None = None,
        experiment_sink=None,
    ) -> None:
        """Args:
        collector: telemetry sink for lifecycle events.
        experiment_sink: optional callable ``record -> None`` (e.g. the SQLite
            experiment repository) invoked after every create/transition.
        """
        self._experiments: dict[str, ExperimentRecord] = {}
        self._lock = RLock()
        self._collector = collector
        self._experiment_sink = experiment_sink

    # --- queries -----------------------------------------------------------

    def get_experiment(self, experiment_id: str) -> ExperimentRecord:
        with self._lock:
            record = self._experiments.get(experiment_id)
        if record is None:
            raise ExperimentNotFoundError(f"Unknown experiment: {experiment_id}")
        return record

    def list_experiments(self) -> list[ExperimentRecord]:
        with self._lock:
            return list(self._experiments.values())

    # --- lifecycle ---------------------------------------------------------

    def create_experiment(self, config: ExperimentConfig) -> ExperimentRecord:
        record = ExperimentRecord(
            experiment_id=f"exp-{uuid4().hex[:10]}",
            config=config,
        )
        with self._lock:
            self._experiments[record.experiment_id] = record
        self._emit_lifecycle(record, correlation_id=new_correlation_id())
        self._persist(record)
        logger.info("Experiment created: %s", record.experiment_id)
        return record

    def start_experiment(self, experiment_id: str) -> ExperimentRecord:
        return self._transition(experiment_id, ExperimentStatus.RUNNING)

    def complete_experiment(self, experiment_id: str, result_summary: str) -> ExperimentRecord:
        record = self._transition(experiment_id, ExperimentStatus.COMPLETED)
        record.result_summary = result_summary
        self._persist(record)
        return record

    def fail_experiment(self, experiment_id: str, error: str) -> ExperimentRecord:
        record = self._transition(experiment_id, ExperimentStatus.FAILED)
        record.error = error
        self._persist(record)
        return record

    def stop_experiment(self, experiment_id: str) -> ExperimentRecord:
        """Human/operator stop (security invariant 10)."""
        return self._transition(experiment_id, ExperimentStatus.STOPPED)

    # --- internals ---------------------------------------------------------

    def _transition(self, experiment_id: str, target: ExperimentStatus) -> ExperimentRecord:
        with self._lock:
            record = self._experiments.get(experiment_id)
            if record is None:
                raise ExperimentNotFoundError(f"Unknown experiment: {experiment_id}")
            if target not in ALLOWED_TRANSITIONS[record.status]:
                raise InvalidTransitionError(
                    f"Experiment {experiment_id}: {record.status.value} -> {target.value} is not allowed"
                )
            record.status = target
            if target is ExperimentStatus.RUNNING:
                record.started_at = record.started_at or utc_now()
            if target in {ExperimentStatus.COMPLETED, ExperimentStatus.FAILED, ExperimentStatus.STOPPED}:
                record.finished_at = utc_now()
        self._emit_lifecycle(record, correlation_id=new_correlation_id())
        self._persist(record)
        return record

    def _persist(self, record: ExperimentRecord) -> None:
        if self._experiment_sink is None:
            return
        try:
            self._experiment_sink(record)
        except Exception:
            # Persistence must never break the runtime state machine.
            logger.exception("Failed to persist experiment %s", record.experiment_id)

    def _emit_lifecycle(self, record: ExperimentRecord, *, correlation_id: str) -> None:
        if self._collector is None:
            return
        self._collector.record(
            TelemetryEvent(
                event_type=EventType.EXPERIMENT_LIFECYCLE,
                experiment_id=record.experiment_id,
                correlation_id=correlation_id,
                action=record.status.value,
                outcome=EventOutcome.SUCCESS,
                reason=f"experiment status is {record.status.value}",
            )
        )
