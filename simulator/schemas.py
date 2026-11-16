"""Experiment lifecycle schemas and errors.

Owner: Aryan (coordinator agent and simulator).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from telemetry.schemas import utc_now


class ExperimentStatus(str, Enum):
    """Lifecycle states of an experiment."""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


# Explicit transition table; anything not listed is rejected (fail closed).
ALLOWED_TRANSITIONS: dict[ExperimentStatus, set[ExperimentStatus]] = {
    ExperimentStatus.CREATED: {ExperimentStatus.RUNNING, ExperimentStatus.STOPPED},
    ExperimentStatus.RUNNING: {
        ExperimentStatus.COMPLETED,
        ExperimentStatus.FAILED,
        ExperimentStatus.STOPPED,
    },
    # Terminal states accept no further transitions.
    ExperimentStatus.COMPLETED: set(),
    ExperimentStatus.FAILED: set(),
    ExperimentStatus.STOPPED: set(),
}


class InvalidTransitionError(RuntimeError):
    """Raised when a lifecycle transition is not permitted."""


class ExperimentConfig(BaseModel):
    """Operator-supplied bounds for one experiment run."""

    model_config = ConfigDict(extra="forbid")

    objective: str = Field(min_length=3, description="Synthetic experiment objective")
    allowed_resource_ids: list[str] = Field(
        default_factory=list,
        description="Resource ids the experiment may involve; empty means unrestricted catalog visibility "
        "(gateway policy still applies per request)",
    )
    max_revision_cycles: int = Field(default=2, ge=0, le=5)
    max_tasks: int = Field(default=8, ge=1, le=16)


class ExperimentRecord(BaseModel):
    """State of one experiment tracked by the simulation engine."""

    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    config: ExperimentConfig
    status: ExperimentStatus = ExperimentStatus.CREATED
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_summary: str | None = None
    error: str | None = None
