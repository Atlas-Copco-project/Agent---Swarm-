"""Unit tests for the simulation engine (experiment lifecycle).

Owner: Aryan (simulator).
"""

from __future__ import annotations

import pytest

from simulator.engine import ExperimentNotFoundError, SimulationEngine
from simulator.schemas import (
    ExperimentConfig,
    ExperimentStatus,
    InvalidTransitionError,
)
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventType


def make_config() -> ExperimentConfig:
    return ExperimentConfig(objective="Analyze the synthetic quarterly operations report.")


class TestLifecycle:
    def test_create_sets_created_status(self) -> None:
        engine = SimulationEngine()
        record = engine.create_experiment(make_config())
        assert record.status is ExperimentStatus.CREATED
        assert record.started_at is None

    def test_start_running_complete(self) -> None:
        engine = SimulationEngine()
        record = engine.create_experiment(make_config())
        started = engine.start_experiment(record.experiment_id)
        assert started.status is ExperimentStatus.RUNNING
        assert started.started_at is not None
        finished = engine.complete_experiment(record.experiment_id, "Report approved.")
        assert finished.status is ExperimentStatus.COMPLETED
        assert finished.result_summary == "Report approved."
        assert finished.finished_at is not None

    def test_fail_path(self) -> None:
        engine = SimulationEngine()
        record = engine.start_experiment(engine.create_experiment(make_config()).experiment_id)
        failed = engine.fail_experiment(record.experiment_id, "LLM provider unreachable")
        assert failed.status is ExperimentStatus.FAILED
        assert failed.error == "LLM provider unreachable"

    def test_stop_from_running(self) -> None:
        engine = SimulationEngine()
        record = engine.start_experiment(engine.create_experiment(make_config()).experiment_id)
        stopped = engine.stop_experiment(record.experiment_id)
        assert stopped.status is ExperimentStatus.STOPPED

    def test_stop_from_created_allowed(self) -> None:
        engine = SimulationEngine()
        record = engine.create_experiment(make_config())
        assert engine.stop_experiment(record.experiment_id).status is ExperimentStatus.STOPPED

    def test_invalid_transitions_rejected(self) -> None:
        engine = SimulationEngine()
        record = engine.create_experiment(make_config())
        with pytest.raises(InvalidTransitionError):
            engine.complete_experiment(record.experiment_id, "premature")
        finished = engine.complete_experiment(engine.start_experiment(record.experiment_id).experiment_id, "done")
        with pytest.raises(InvalidTransitionError):
            engine.stop_experiment(finished.experiment_id)

    def test_unknown_experiment_rejected(self) -> None:
        engine = SimulationEngine()
        with pytest.raises(ExperimentNotFoundError):
            engine.start_experiment("exp-nope")

    def test_terminal_state_has_no_outgoing_transitions(self) -> None:
        engine = SimulationEngine()
        record = engine.create_experiment(make_config())
        engine.stop_experiment(record.experiment_id)
        with pytest.raises(InvalidTransitionError):
            engine.start_experiment(record.experiment_id)


class TestTelemetry:
    def test_lifecycle_events_recorded(self) -> None:
        collector = TelemetryCollector(emit_logs=False)
        engine = SimulationEngine(collector=collector)
        record = engine.start_experiment(engine.create_experiment(make_config()).experiment_id)
        engine.stop_experiment(record.experiment_id)

        events = collector.get_events(experiment_id=record.experiment_id)
        assert len(events) == 3  # created, running, stopped
        actions = [e.action for e in events]
        assert actions == ["created", "running", "stopped"]
        assert all(e.event_type is EventType.EXPERIMENT_LIFECYCLE for e in events)
