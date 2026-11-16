"""Pydantic request/response models for the backend API.

Owner: Varadraj (dashboard, QA and integration).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExperimentCreateRequest(BaseModel):
    objective: str = Field(min_length=3, max_length=5000)
    max_revision_cycles: int = Field(default=2, ge=0, le=5)
    allowed_resource_ids: list[str] = Field(default_factory=list)


class ExperimentOut(BaseModel):
    experiment_id: str
    objective: str
    status: str
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    result_summary: str | None = None
    error: str | None = None


class ExperimentListResponse(BaseModel):
    experiments: list[ExperimentOut]
    total: int


class ExperimentDetailResponse(ExperimentOut):
    report: dict | None = None
    review: dict | None = None


class AgentOut(BaseModel):
    agent_id: str
    name: str
    role: str
    owner: str
    status: str
    current_task: str | None = None
    last_activity: str | None = None
    outcome: str | None = None
    experiment_id: str | None = None


class AgentListResponse(BaseModel):
    agents: list[AgentOut]


class TelemetryEventOut(BaseModel):
    event_id: str
    event_type: str
    experiment_id: str | None = None
    agent_id: str | None = None
    role: str | None = None
    action: str | None = None
    resource_id: str | None = None
    decision: str | None = None
    outcome: str | None = None
    reason: str | None = None
    timestamp: str | None = None


class TelemetryResponse(BaseModel):
    events: list[TelemetryEventOut]
    total: int


class IncidentOut(BaseModel):
    incident_id: str
    experiment_id: str | None = None
    agent_id: str | None = None
    rule_id: str
    severity: str
    description: str
    responses_taken: list[str]
    requires_human_review: bool
    status: str
    created_at: str | None = None


class IncidentListResponse(BaseModel):
    incidents: list[IncidentOut]
    total: int


class IncidentResolveRequest(BaseModel):
    note: str | None = None


class AuditResponse(BaseModel):
    decisions: list[dict]
    total: int


class SecuritySummary(BaseModel):
    allowed_requests: int
    denied_requests: int
    open_incidents: int
    flagged_for_review: int
    active_suspensions: int


class DashboardSummary(BaseModel):
    total_experiments: int
    running: int
    completed: int
    failed: int
    stopped: int
    incidents: int
    security: SecuritySummary


class ActionResponse(BaseModel):
    ok: bool
    experiment_id: str | None = None
    status: str | None = None
    detail: str | None = None
