# AgentSwarm — Database Schema

SQLite (WAL mode) — file from `DATABASE_URL` (default `./agentswarm.db`).
Schema is created idempotently at startup (`storage/database.py`); `schema_meta`
stores the schema version. PostgreSQL migration = reimplement the repositories
in `storage/repositories.py`; no call-site changes.

Entity relationships:

```
experiments 1─* telemetry_events ──1:1── policy_decisions (subset)
     │                 └── agent_executions (subset)
     ├─* incidents
     ├─1 reports
     └─1 reviews
```

## `experiments`
Upserted by the engine's experiment sink on every create/transition.

| Column | Type | Notes |
|---|---|---|
| experiment_id | TEXT PK | `exp-…` |
| objective | TEXT NOT NULL | from config |
| status | TEXT NOT NULL | created/running/completed/failed/stopped |
| config_json | TEXT NOT NULL | full ExperimentConfig |
| created_at / started_at / finished_at | TEXT | ISO-8601 |
| result_summary | TEXT | set on completion |
| error | TEXT | set on failure |

## `telemetry_events`
Written by the `TelemetryPersistence` collector subscriber (every event).

| Column | Type | Notes |
|---|---|---|
| event_id | TEXT PK | `evt-…` |
| event_type | TEXT NOT NULL | see EventType enum |
| experiment_id | TEXT | nullable (platform-level events) |
| correlation_id | TEXT | per workflow run |
| agent_id / role / action / resource_id | TEXT | event context |
| decision | TEXT | ALLOWED/DENIED for policy events |
| outcome | TEXT | success/denied/failed/invalid_request |
| reason / error | TEXT | human-readable detail |
| metadata_json | TEXT | e.g. decision_id, duration_ms |
| timestamp | TEXT NOT NULL | ISO-8601 |

Indexes: `(experiment_id, timestamp)`, `(event_type, timestamp)`.

## `policy_decisions`
The durable **audit trail** — one row per authorization decision.

| Column | Type | Notes |
|---|---|---|
| decision_id | TEXT PK | `dec-…` (from event metadata) |
| event_id | TEXT NOT NULL | source telemetry event |
| experiment_id / agent_id / role / action / resource_id | TEXT | who/what |
| decision | TEXT NOT NULL | ALLOWED / DENIED |
| reason | TEXT | deny reason vocabulary (e.g. sensitivity_denied, agent_suspended, not_in_experiment_scope) |
| correlation_id | TEXT | run linkage |
| timestamp | TEXT NOT NULL | |

Index: `(experiment_id, timestamp)`.

## `agent_executions`
One row per `AGENT_ACTION` event (workflow executor steps).

| Column | Type | Notes |
|---|---|---|
| execution_id | TEXT PK | = event_id |
| experiment_id / agent_id / role | TEXT | who |
| action | TEXT | plan, retrieve, analyze, write(v1), write(v2), review, finalize |
| outcome | TEXT | success / failed |
| reason | TEXT | e.g. "1 retrieval(s)", verdict |
| correlation_id | TEXT | |
| duration_ms | INTEGER | executor step duration |
| timestamp | TEXT NOT NULL | |

## `incidents`
Security incidents recorded by the Response Controller.

| Column | Type | Notes |
|---|---|---|
| incident_id | TEXT PK | `inc-…` |
| experiment_id / agent_id | TEXT | scope |
| rule_id | TEXT NOT NULL | e.g. restricted-access-attempt |
| severity | TEXT NOT NULL | low/medium/high/critical |
| description | TEXT NOT NULL | signal description |
| evidence_event_ids_json | TEXT NOT NULL | JSON array |
| responses_taken_json | TEXT NOT NULL | JSON array (suspend_agent, stop_experiment, …) |
| requires_human_review | INTEGER NOT NULL | 0/1 |
| status | TEXT NOT NULL | open/flagged_for_review/resolved |
| created_at | TEXT NOT NULL | |

## `reports` / `reviews`
Written by the runner's result recorder when a workflow completes.

`reports`: report_id (`rep-…`) PK, experiment_id, title, revision,
sections_json, conclusion, created_at.

`reviews`: review_id (`rev-…`) PK, experiment_id, verdict
(approved/revision_requested), feedback_json, missing_json, created_at.

## Operational notes

- WAL mode + `foreign_keys=ON`; single connection guarded by `RLock`
  (`check_same_thread=False`) — safe across FastAPI threadpool + event loop.
- All inserts use `INSERT OR IGNORE` / upserts: replaying events is safe.
- Text timestamps are ISO-8601 UTC; the API returns the same format.
