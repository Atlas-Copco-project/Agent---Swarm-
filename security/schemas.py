"""Security-layer schemas: access requests, decisions and denial reasons.

The gateway evaluates :class:`AccessRequest` values and returns
:class:`AccessResult` values. On denial, ``content`` and ``document_title``
are guaranteed ``None`` — no protected metadata may leak (invariant 5).

Owner: Rohan (Reader agent and Policy Gateway).
"""

from __future__ import annotations

from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from agents.schemas import AgentRole, RetrievalPurpose


class AccessAction(str, Enum):
    """Operations an agent can request against a resource."""

    READ_DOCUMENT = "read_document"


class PolicyDecision(str, Enum):
    ALLOWED = "ALLOWED"
    DENIED = "DENIED"


class DenyReason(str, Enum):
    """Fixed vocabulary so risk detection (Phase 5) can pattern-match denials."""

    UNKNOWN_AGENT = "unknown_agent"
    ROLE_MISMATCH = "role_mismatch"
    UNKNOWN_RESOURCE = "unknown_resource"
    SENSITIVITY_DENIED = "sensitivity_denied"
    PURPOSE_REQUIRED = "purpose_required"
    ROLE_NOT_PERMITTED = "role_not_permitted"
    EXPERIMENT_STOPPED = "experiment_stopped"
    AGENT_SUSPENDED = "agent_suspended"
    NOT_IN_EXPERIMENT_SCOPE = "not_in_experiment_scope"


class AccessRequest(BaseModel):
    """A single resource-access request, always constructed by platform code.

    ``role`` is re-validated against the gateway's agent registry; agents
    cannot self-assign roles (invariant: no LLM can authorize access).
    """

    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=3)
    role: AgentRole
    action: AccessAction = AccessAction.READ_DOCUMENT
    resource_id: str = Field(min_length=1)
    purpose: RetrievalPurpose | None = None
    experiment_id: str | None = None
    correlation_id: str | None = None


class AccessResult(BaseModel):
    """Outcome of one authorization + (maybe) execution."""

    model_config = ConfigDict(extra="forbid")

    decision: PolicyDecision
    reason: str | None = None
    decision_id: str = Field(default_factory=lambda: f"dec-{uuid4().hex[:12]}")
    resource_id: str
    document_title: str | None = None
    content: str | None = None
