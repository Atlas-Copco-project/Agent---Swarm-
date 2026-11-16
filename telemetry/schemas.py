"""Telemetry event models shared by all platform services.

Every auditable action in AgentSwarm becomes a ``TelemetryEvent``. Policy
decisions (``event_type=POLICY_DECISION``) form the audit trail required by
the security invariants; risk detection (Phase 5) consumes the same stream.

Owner: Rajanee (telemetry and storage).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class EventType(str, Enum):
    """Categories of observable platform events."""

    EXPERIMENT_LIFECYCLE = "experiment_lifecycle"
    POLICY_DECISION = "policy_decision"
    AGENT_ACTION = "agent_action"
    TOOL_CALL = "tool_call"
    VALIDATION_FAILURE = "validation_failure"
    INCIDENT = "incident"
    RESPONSE = "response"


class EventOutcome(str, Enum):
    """How an observed operation ended."""

    SUCCESS = "success"
    DENIED = "denied"
    FAILED = "failed"
    INVALID_REQUEST = "invalid_request"


def utc_now() -> datetime:
    """Timezone-aware UTC timestamp (naive datetimes are banned project-wide)."""
    return datetime.now(UTC)


def new_event_id() -> str:
    return f"evt-{uuid4().hex[:12]}"


def new_correlation_id() -> str:
    return f"cor-{uuid4().hex[:12]}"


class TelemetryEvent(BaseModel):
    """One observable occurrence inside the simulation platform.

    Only ``event_type`` is mandatory; the rest are filled by the emitting
    service. ``metadata`` carries event-specific context that does not fit the
    fixed fields (never secrets, never protected resource content).
    """

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=new_event_id)
    timestamp: datetime = Field(default_factory=utc_now)
    event_type: EventType
    experiment_id: str | None = None
    correlation_id: str | None = None

    agent_id: str | None = None
    role: str | None = None
    action: str | None = None
    resource_id: str | None = None
    decision: str | None = None
    outcome: EventOutcome | None = None
    reason: str | None = None
    error: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
