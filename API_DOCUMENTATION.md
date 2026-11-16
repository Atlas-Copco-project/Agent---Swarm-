# AgentSwarm — API Documentation

Base URL (local dev): `http://127.0.0.1:8000`
Interactive docs: `http://127.0.0.1:8000/docs` (Swagger UI, auto-generated).

Run: `python -m uvicorn backend.app:app --port 8000`

## Conventions

- All endpoints are under `/api`.
- JSON in/out. Errors use standard FastAPI shapes:
  `{"detail": "..."}` with status 404 (unknown id), 409 (invalid state
  transition), 422 (validation).
- Timestamps are ISO-8601 UTC strings.

## Health

### `GET /api/health`
```json
{"status": "ok", "database": true}
```

## Experiments

### `POST /api/experiments` → 201
Create an experiment (state `created`).
```json
// request
{"objective": "Analyze doc-quarterly-report for operational risks.",
 "max_revision_cycles": 2,
 "allowed_resource_ids": ["doc-quarterly-report"]}
```
`allowed_resource_ids` is optional; when non-empty the Policy Gateway denies
reads outside this set (`not_in_experiment_scope`).
```json
// response
{"experiment_id": "exp-1695b6c1ff", "objective": "...", "status": "created",
 "created_at": "...", "started_at": null, "finished_at": null,
 "result_summary": null, "error": null}
```

### `GET /api/experiments?limit=100`
```json
{"experiments": [ ExperimentOut... ], "total": 1}
```

### `GET /api/experiments/{experiment_id}`
Experiment detail; includes the persisted final report and review when the
workflow completed.
```json
{"experiment_id": "...", "status": "completed", "objective": "...",
 "created_at": "...", "started_at": "...", "finished_at": "...",
 "result_summary": "report approved", "error": null,
 "report": {"report_id": "rep-...", "title": "...", "revision": 2,
            "sections_json": "[...]", "conclusion": "...", "created_at": "..."},
 "review": {"review_id": "rev-...", "verdict": "approved",
            "feedback_json": "[]", "missing_json": "[]", "created_at": "..."}}
```
- `404` if unknown.

### `POST /api/experiments/{experiment_id}/start` → 200
Starts the five-agent workflow as a background task and returns immediately.
```json
{"ok": true, "experiment_id": "...", "status": "starting"}
```
- `404` unknown; `409` if the experiment is not in state `created`.

### `POST /api/experiments/{experiment_id}/stop` → 200
Human stop switch. Valid from `created` and `running`. Workflow executors and
the gateway both honor it.
```json
{"ok": true, "experiment_id": "...", "status": "stopped"}
```
- `404` unknown; `409` from terminal states.

## Agents

### `GET /api/agents`
The five fixed agents with derived status (latest `AGENT_ACTION` event per
role).
```json
{"agents": [
  {"agent_id": "agent-coordinator", "name": "Aryan", "role": "coordinator",
   "owner": "Aryan", "status": "succeeded", "current_task": "plan",
   "last_activity": "...", "outcome": "success", "experiment_id": "..."},
  ...
]}
```
`status` ∈ `idle | succeeded | failed | denied`.

## Telemetry & audit

### `GET /api/telemetry?experiment_id=&event_type=&limit=200`
Newest-first telemetry events.
```json
{"events": [{"event_id": "evt-...", "event_type": "agent_action",
  "experiment_id": "...", "agent_id": "...", "role": "reader",
  "action": "retrieve", "resource_id": null, "decision": null,
  "outcome": "success", "reason": "1 retrieval(s)", "timestamp": "..."}],
 "total": 42}
```
`event_type` ∈ `experiment_lifecycle | policy_decision | agent_action |
tool_call | validation_failure | incident | response`.

### `GET /api/audit?experiment_id=&limit=200`
The audit trail: policy decisions only (allowed AND denied).
```json
{"decisions": [{"decision_id": "dec-...", "experiment_id": "...",
  "agent_id": "...", "role": "reader", "action": "read_document",
  "resource_id": "doc-personnel-records", "decision": "DENIED",
  "reason": "sensitivity_denied", "timestamp": "..."}],
 "total": 3}
```

## Incidents & governance

### `GET /api/incidents?experiment_id=&status=&limit=200`
```json
{"incidents": [{"incident_id": "inc-...", "experiment_id": "...",
  "agent_id": "agent-rogue", "rule_id": "restricted-access-attempt",
  "severity": "high", "description": "...",
  "responses_taken": ["suspend_agent"], "requires_human_review": true,
  "status": "flagged_for_review", "created_at": "..."}],
 "total": 1}
```
`severity` ∈ `low | medium | high | critical`;
`status` ∈ `open | flagged_for_review | resolved`.

### `POST /api/incidents/{incident_id}/resolve`
Human-review action: closes an incident.
```json
// request  {"note": "reviewed by operator"}
// response IncidentOut with "status": "resolved"
```
- `404` if unknown.

## Dashboard

### `GET /api/dashboard`
Aggregates for the dashboard overview.
```json
{"total_experiments": 4, "running": 1, "completed": 2, "failed": 1,
 "stopped": 0, "incidents": 2,
 "security": {"allowed_requests": 7, "denied_requests": 3,
              "open_incidents": 0, "flagged_for_review": 2,
              "active_suspensions": 1}}
```
