"""Detection-layer schemas: risk signals and security incidents.

Security invariant (master prompt #9): risk signals never grant permissions.
They only inform the Response Controller, which can revoke access, stop
experiments, or flag incidents. Authorization itself stays in the gateway.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from telemetry.schemas import utc_now


class RiskSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, Enum):
    OPEN = "open"
    FLAGGED_FOR_REVIEW = "flagged_for_review"
    RESOLVED = "resolved"


class RiskSignal(BaseModel):
    """One deterministic rule match over the telemetry stream."""

    model_config = ConfigDict(extra="forbid")

    signal_id: str = Field(default_factory=lambda: f"sig-{uuid4().hex[:12]}")
    rule_id: str
    severity: RiskSeverity
    experiment_id: str | None = None
    agent_id: str | None = None
    resource_id: str | None = None
    description: str
    evidence_event_ids: list[str] = Field(default_factory=list)
    detected_at: datetime = Field(default_factory=utc_now)
    dedup_key: str = Field(
        description="Stable identity for at-most-once emission by the DetectionService"
    )


class SecurityIncident(BaseModel):
    """Recorded security incident with the responses taken for it."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str = Field(default_factory=lambda: f"inc-{uuid4().hex[:12]}")
    created_at: datetime = Field(default_factory=utc_now)
    experiment_id: str | None = None
    agent_id: str | None = None
    rule_id: str
    severity: RiskSeverity
    description: str
    evidence_event_ids: list[str] = Field(default_factory=list)
    responses_taken: list[str] = Field(default_factory=list)
    requires_human_review: bool = False
    status: IncidentStatus = IncidentStatus.OPEN
