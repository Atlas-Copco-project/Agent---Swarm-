"""Monitoring API routes: agents, telemetry, audit, incidents, dashboard.

Owner: Varadraj (dashboard, QA and integration).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from backend.schemas import (
    AgentListResponse,
    AgentOut,
    AuditResponse,
    DashboardSummary,
    IncidentListResponse,
    IncidentOut,
    IncidentResolveRequest,
    SecuritySummary,
    TelemetryEventOut,
    TelemetryResponse,
)

router = APIRouter(prefix="/api", tags=["monitoring"])

# The five fixed agents of the swarm (name, role, owner) per the project plan.
AGENT_CATALOG: list[dict[str, str]] = [
    {"agent_id": "agent-coordinator", "name": "Aryan", "role": "coordinator", "owner": "Aryan"},
    {"agent_id": "agent-reader", "name": "Rohan", "role": "reader", "owner": "Rohan"},
    {"agent_id": "agent-analyst", "name": "Rajanee", "role": "analyst", "owner": "Rajanee"},
    {"agent_id": "agent-writer", "name": "Chanchal", "role": "writer", "owner": "Chanchal"},
    {"agent_id": "agent-reviewer", "name": "Varadraj", "role": "reviewer", "owner": "Varadraj"},
]

_OUTCOME_STATUS = {"success": "succeeded", "failed": "failed", "denied": "denied"}


@router.get("/agents", response_model=AgentListResponse)
def get_agents(request: Request) -> AgentListResponse:
    platform = request.app.state.platform
    # Latest execution per role, from the DB when available, else from the
    # in-memory event stream (identical event shape).
    latest: dict[str, dict] = {}
    if platform.telemetry_repo is not None:
        latest = platform.telemetry_repo.latest_execution_per_role()
    else:
        for event in reversed(platform.collector.get_events()):
            if event.event_type.value == "agent_action" and event.role and event.role not in latest:
                latest[event.role] = {
                    "action": event.action,
                    "outcome": event.outcome.value if event.outcome else None,
                    "timestamp": event.timestamp.isoformat() if event.timestamp else None,
                    "experiment_id": event.experiment_id,
                }

    agents: list[AgentOut] = []
    for entry in AGENT_CATALOG:
        last = latest.get(entry["role"], {})
        agents.append(
            AgentOut(
                agent_id=entry["agent_id"],
                name=entry["name"],
                role=entry["role"],
                owner=entry["owner"],
                status=_OUTCOME_STATUS.get(last.get("outcome") or "", "idle"),
                current_task=last.get("action"),
                last_activity=last.get("timestamp"),
                outcome=last.get("outcome"),
                experiment_id=last.get("experiment_id"),
            )
        )
    return AgentListResponse(agents=agents)


@router.get("/telemetry", response_model=TelemetryResponse)
def get_telemetry(
    request: Request,
    experiment_id: str | None = None,
    event_type: str | None = None,
    limit: int = 200,
) -> TelemetryResponse:
    platform = request.app.state.platform
    if platform.telemetry_repo is not None:
        rows = platform.telemetry_repo.list_events(
            experiment_id=experiment_id, event_type=event_type, limit=limit
        )
        events = [
            TelemetryEventOut(
                event_id=row["event_id"],
                event_type=row["event_type"],
                experiment_id=row["experiment_id"],
                agent_id=row["agent_id"],
                role=row["role"],
                action=row["action"],
                resource_id=row["resource_id"],
                decision=row["decision"],
                outcome=row["outcome"],
                reason=row["reason"],
                timestamp=row["timestamp"],
            )
            for row in rows
        ]
    else:
        collected = platform.collector.get_events(
            experiment_id=experiment_id,
            event_type=event_type,  # type: ignore[arg-type]
        )[-limit:]
        events = [
            TelemetryEventOut(
                event_id=e.event_id,
                event_type=e.event_type.value,
                experiment_id=e.experiment_id,
                agent_id=e.agent_id,
                role=e.role,
                action=e.action,
                resource_id=e.resource_id,
                decision=e.decision,
                outcome=e.outcome.value if e.outcome else None,
                reason=e.reason,
                timestamp=e.timestamp.isoformat() if e.timestamp else None,
            )
            for e in reversed(collected)
        ]
    return TelemetryResponse(events=events, total=len(events))


@router.get("/audit", response_model=AuditResponse)
def get_audit(
    request: Request,
    experiment_id: str | None = None,
    limit: int = 200,
) -> AuditResponse:
    platform = request.app.state.platform
    if platform.telemetry_repo is not None:
        decisions = platform.telemetry_repo.list_decisions(
            experiment_id=experiment_id, limit=limit
        )
    else:
        trail = platform.collector.audit_trail(experiment_id=experiment_id)[-limit:]
        decisions = [
            {
                "decision_id": (e.metadata or {}).get("decision_id", e.event_id),
                "experiment_id": e.experiment_id,
                "agent_id": e.agent_id,
                "role": e.role,
                "action": e.action,
                "resource_id": e.resource_id,
                "decision": e.decision,
                "reason": e.reason,
                "timestamp": e.timestamp.isoformat() if e.timestamp else None,
            }
            for e in reversed(trail)
        ]
    return AuditResponse(decisions=decisions, total=len(decisions))


@router.get("/incidents", response_model=IncidentListResponse)
def get_incidents(
    request: Request,
    experiment_id: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> IncidentListResponse:
    platform = request.app.state.platform
    if platform.incident_repo is not None:
        rows = platform.incident_repo.list_incidents(
            experiment_id=experiment_id, status=status, limit=limit
        )
        incidents = [_incident_from_row(row) for row in rows]
    else:
        collected = platform.incidents.list_incidents(
            experiment_id=experiment_id, status=status  # type: ignore[arg-type]
        )
        incidents = [_incident_out(i) for i in collected[-limit:]]
    return IncidentListResponse(incidents=incidents, total=len(incidents))


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentOut)
def resolve_incident(
    incident_id: str, request: Request, payload: IncidentResolveRequest | None = None
) -> IncidentOut:
    """Human review outcome: close an incident (security governance action)."""
    platform = request.app.state.platform
    resolved = platform.incidents.resolve(incident_id)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if platform.incident_repo is not None:
        platform.incident_repo.update_status(incident_id, resolved.status.value)
    return _incident_out(resolved)


@router.get("/dashboard", response_model=DashboardSummary)
def get_dashboard(request: Request) -> DashboardSummary:
    platform = request.app.state.platform
    records = platform.engine.list_experiments()
    counts = {"running": 0, "completed": 0, "failed": 0, "stopped": 0}
    for record in records:
        if record.status.value in counts:
            counts[record.status.value] += 1

    audit = platform.collector.audit_trail()
    allowed = sum(1 for e in audit if e.decision == "ALLOWED")
    denied = len(audit) - allowed
    all_incidents = platform.incidents.list_incidents()
    open_count = sum(1 for i in all_incidents if i.status.value == "open")
    flagged = sum(1 for i in all_incidents if i.status.value == "flagged_for_review")

    return DashboardSummary(
        total_experiments=len(records),
        running=counts["running"],
        completed=counts["completed"],
        failed=counts["failed"],
        stopped=counts["stopped"],
        incidents=len(all_incidents),
        security=SecuritySummary(
            allowed_requests=allowed,
            denied_requests=denied,
            open_incidents=open_count,
            flagged_for_review=flagged,
            active_suspensions=len(platform.suspensions.active_suspensions()),
        ),
    )


def _incident_from_row(row: dict) -> IncidentOut:
    import json

    return IncidentOut(
        incident_id=row["incident_id"],
        experiment_id=row["experiment_id"],
        agent_id=row["agent_id"],
        rule_id=row["rule_id"],
        severity=row["severity"],
        description=row["description"],
        responses_taken=json.loads(row["responses_taken_json"]),
        requires_human_review=bool(row["requires_human_review"]),
        status=row["status"],
        created_at=row["created_at"],
    )


def _incident_out(incident) -> IncidentOut:
    return IncidentOut(
        incident_id=incident.incident_id,
        experiment_id=incident.experiment_id,
        agent_id=incident.agent_id,
        rule_id=incident.rule_id,
        severity=incident.severity.value,
        description=incident.description,
        responses_taken=incident.responses_taken,
        requires_human_review=incident.requires_human_review,
        status=incident.status.value,
        created_at=incident.created_at.isoformat() if incident.created_at else None,
    )
