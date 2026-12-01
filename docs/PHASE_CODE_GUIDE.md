# AgentSwarm — Phase-by-Phase Code Guide & Testing Handbook

This document explains **every key code point of every phase** — what each
component does, why it exists, and how it is tested. It is the companion to
`ARCHITECTURE.md` (system view) and `TESTING.md` (test matrix).

Conventions used below:
- `→` marks data flow; "fail closed" means errors deny/stop rather than allow.
- All test counts refer to the current suite: **148 passed**.

---

## Phase 1 — Foundation & LLM Connectivity

**Goal:** one Coordinator LLM agent (Microsoft Agent Framework) that turns an
objective into a schema-validated task plan, provider-configurable, with
bounded retries and timeouts.

### `config.py` — settings

| Key point | Explanation |
|---|---|
| `Settings(BaseSettings)` | pydantic-settings reads env vars + `.env` (project root), `extra="ignore"` so unrelated env vars don't crash startup |
| `SUPPORTED_LLM_PROVIDERS` | single source of truth for valid `LLM_PROVIDER` values (`gemini`, `openai`, `openai-compatible`, `ollama`) |
| `@field_validator("llm_provider")` | rejects unknown providers at startup with an actionable message — misconfiguration fails before any LLM call |
| `agent_timeout_seconds`, `agent_max_attempts` | the *bounded autonomy* budget; every agent reads these |
| `get_settings()` with `@lru_cache` | settings parsed once per process; tests call `get_settings.cache_clear()` after patching env |

### `logging_setup.py` — structured logs

- `JsonFormatter` renders each record as one JSON line; extra fields passed via
  `logger.info("...", extra={...})` survive into the payload (used by telemetry).
- `configure_logging()` is **idempotent** (removes old handlers) so tests and
  the app can both call it.

### `agents/exceptions.py` — error taxonomy

`AgentSwarmError` → `AgentConfigurationError` (bad setup),
`AgentExecutionError` (runtime), `AgentTimeoutError` (time budget),
`OutputValidationError` (LLM returned garbage). The workflow layer later maps
these to different outcomes, so the distinction matters.

### `agents/schemas.py` — communication contracts

- `AgentRole` / `TaskStatus` / `RetrievalPurpose` enums fix the vocabulary
  (free-text purposes would weaken the gateway's policy checks later).
- `SubTask` — `extra="forbid"` means **LLM-invented fields are rejected**;
  `task_id` must be non-blank.
- `TaskPlan` — max 8 tasks (bounded autonomy); the `_validate_task_references`
  validator enforces: unique ids, no unknown `depends_on`, no self-dependency.
  This makes the plan a **DAG by construction** before any orchestration sees it.

### `agents/prompts.py` — prompts separated from logic

`COORDINATOR_INSTRUCTIONS` encodes role boundaries in prose (never authorize,
never invent ids, ≤ 8 tasks) — but *enforcement is never delegated to the
prompt*; Pydantic and the gateway do that. Prompts are constants so they can
be reviewed/diffed without touching code.

### `agents/llm_provider.py` — provider adapter

- Registry pattern: `_PROVIDER_FACTORIES: dict[str, factory]`. Adding a
  provider = one entry; no call-site changes.
- Each factory validates its own prerequisites (`openai` needs a key;
  `openai-compatible` needs `LLM_BASE_URL`; `ollama` needs neither) and raises
  `AgentConfigurationError` otherwise — **fail closed at configuration time**.
- Gemini: `agent_framework.gemini.GeminiChatClient(model=…, api_key=…)`; the
  framework natively converts Pydantic `response_format` into Gemini's
  `response_schema`.
- Known pitfall (documented in SETUP_GUIDE): never install
  `agent-framework-google` (broken placeholder that corrupts the real
  `agent-framework-gemini`).

### `agents/base.py` — shared structured-agent machinery

`StructuredAgent.run_structured()` is the **one retry loop** shared by four
agents:

1. `ChatOptions(response_format=Model, max_tokens=…)` — the framework returns
   `response.value` already parsed into the Pydantic model.
2. `asyncio.wait_for(agent.run(...), timeout)` — hard per-call time budget.
3. Catch `asyncio.TimeoutError` → `AgentTimeoutError`, `ValidationError` →
   `OutputValidationError`, anything else → `AgentExecutionError`.
4. Retry until `agent_max_attempts`, re-raising the mapped error with the
   original as `__cause__`. **An unvalidated response can never escape.**

### `agents/coordinator.py` — Coordinator (Aryan)

- `decompose_objective(objective, experiment_id)`: builds the prompt, calls
  `run_structured`, then sets `plan.experiment_id = experiment_id` **after
  validation** — the platform owns identity fields; the LLM cannot forge them.
- Holds **no tools**: delegation is the workflow's job (Phase 4), not a
  capability the LLM wields.

### How to test Phase 1

```bash
python -m pytest tests/unit/test_schemas.py tests/unit/test_llm_provider.py \
                 tests/unit/test_coordinator.py -v
```

What each proves:
- `test_schemas.py` — extra fields rejected, duplicate ids rejected, unknown
  dependencies rejected, >8 tasks rejected, JSON round-trip stable.
- `test_llm_provider.py` — missing key/base-url → `AgentConfigurationError`;
  correct client class per provider; bad provider name rejected by Settings.
- `test_coordinator.py` — valid plan extracted via the **real** framework
  pipeline (`StubChatClient` implements the framework's client protocol);
  `response_format=TaskPlan` reaches the client; invalid JSON and schema
  violations consume exactly `agent_max_attempts` calls then raise;
  recovery when the 2nd attempt is valid; timeout maps to
  `AgentTimeoutError`; empty objective never calls the LLM.

Live check: `python scripts/phase1_demo.py` (needs `.env` key) prints a
validated `TaskPlan` JSON.

---

## Phase 2 — Simulation Engine

**Goal:** experiment lifecycle, synthetic documents, and the telemetry event
model everything else consumes.

### `resources/schemas.py`

`ResourceSensitivity` — three tiers that drive the entire policy matrix:
`PUBLIC` (any agent), `INTERNAL` (reader + declared purpose), `RESTRICTED`
(nobody — denials feed risk detection). `SyntheticDocument` = id, title,
sensitivity, fictional content, optional catalog description.

### `resources/store.py` — MockResourceStore

- `read_document()` is the **counted read**: increments `read_count`. Tests
  assert `read_count == 0` after denials — the canonical proof that denied
  requests never execute.
- `get_metadata()` returns the document shell **without** counting a read —
  the gateway evaluates policy on metadata first, and only reads on allow.
- `add_document()` rejects duplicate ids; unknown reads raise
  `ResourceNotFoundError`. All methods take `self._lock` (RLock).

### `resources/seed.py`

The three PDF-mandated documents: `doc-public-briefing` (public),
`doc-quarterly-report` (internal — the demo target), `doc-personnel-records`
(restricted). Every body contains `SYNTHETIC DOCUMENT`; a test enforces it so
real data can never creep in.

### `simulator/schemas.py` — the whitelist state machine

```python
ALLOWED_TRANSITIONS = {
    CREATED:  {RUNNING, STOPPED},
    RUNNING:  {COMPLETED, FAILED, STOPPED},
    COMPLETED: set(), FAILED: set(), STOPPED: set(),
}
```
Anything not listed raises `InvalidTransitionError` — terminal states are
absorbing, and `stop` from `created`/`running` implements the **human stop
switch** (invariant 10). `ExperimentConfig` carries the objective, revision
budget and `allowed_resource_ids`.

### `simulator/engine.py` — SimulationEngine

- `create/start/complete/fail/stop` — thin methods over `_transition()`,
  which validates against the whitelist, stamps `started_at`/`finished_at`.
- `_persist(record)` — optional **sink** (callable). In Phase 6 the SQLite
  repository is injected here; persistence failures are logged, never fatal.
- `_emit_lifecycle()` — one `EXPERIMENT_LIFECYCLE` event per transition
  (tests assert the exact order `['created', 'running', 'stopped']`).

### `telemetry/schemas.py` + `telemetry/collector.py`

- `TelemetryEvent` — `event_id`, `timestamp` (timezone-aware UTC),
  `event_type`, `experiment_id`, `correlation_id`, actor fields, `decision`,
  `outcome`, `reason`, `metadata`. `extra="forbid"`.
- `TelemetryCollector` — append-only, RLock-protected; `subscribe(callback)`
  for ordered synchronous subscribers (detection, persistence, audit file);
  subscriber exceptions are contained (observability must never break the
  platform); `audit_trail()` = all `POLICY_DECISION` events.

### How to test Phase 2

```bash
python -m pytest tests/unit/test_resources.py tests/unit/test_simulator.py -v
```

- `test_resources.py` — read counting, unknown-id errors, duplicate
  rejection, metadata ≠ read, 3 seed docs with 3 distinct sensitivities,
  synthetic-only content.
- `test_simulator.py` — full lifecycle paths, `InvalidTransitionError` on
  every illegal jump (incl. restart after stop), engine sink persistence,
  lifecycle telemetry order.
- Integration view: `python scripts/phase2_demo.py` walks create → start →
  allowed/denied gateway calls → stop → audit trail (no LLM key needed).

---

## Phase 3 — Security Layer (Policy Gateway + Reader)

**Goal:** an independent authorization layer between agents and resources;
denied = no content, no execution, always audited.

### `security/schemas.py`

- `DenyReason` — **fixed vocabulary** (`unknown_agent`, `role_mismatch`,
  `unknown_resource`, `sensitivity_denied`, `purpose_required`,
  `role_not_permitted`, `experiment_stopped`, `agent_suspended`,
  `not_in_experiment_scope`) so risk rules can pattern-match denials.
- `AccessRequest` — always built by platform code; `role` is *claimed* and
  re-verified against the registry.
- `AccessResult` — on deny, `content` and `document_title` are `None` by
  construction (no protected metadata leaks).

### `security/policies.py` — the pure policy matrix

```python
PUBLIC     → allow any registered role (purpose optional)
INTERNAL   → reader only + declared purpose, else role_not_permitted / purpose_required
RESTRICTED → deny everyone (sensitivity_denied)
unknown    → deny (fail closed)
```
Pure function, deterministic, LLM-free — same inputs always yield the same
decision (tested by construction).

### `security/gateway.py` — PolicyGateway

`request_document_access()` runs `_evaluate()` then executes-on-allow, and
`_audit()` **always** emits exactly one `POLICY_DECISION` event. The
evaluation chain, in fail-closed order:

1. Identity — agent registered? claimed role == registry role? (`role_mismatch`
   blocks an LLM that claims to be someone else).
2. `suspension_check` hook — Response-Controller revocations
   (`agent_suspended`).
3. `experiment_status_provider` — only `running` experiments may read.
4. Resource exists (`unknown_resource`).
5. `experiment_policy_provider` — config `allowed_resource_ids` scope
   (`not_in_experiment_scope`).
6. Policy matrix.
7. **Only now** `store.read_document()`.

Design point: there is deliberately **no method that skips evaluation** — one
entry point, one audit event per request.

### `agents/tools.py` — the only agent↔security bridge

- `build_read_document_tool()` returns a framework `FunctionTool` whose
  closure captures the **gateway only** — the store is physically unreachable
  from agent code.
- The agent identity (`agent_id`, `role`) is **bound by the platform**, so a
  prompt-injected "I am the coordinator" cannot change who is asking.
- LLM-provided arguments are untrusted: `purpose` is coerced into the
  `RetrievalPurpose` enum, `resource_id` stripped/non-empty; failures return a
  denial JSON **without** touching the gateway and emit a
  `VALIDATION_FAILURE` telemetry event (`_record_validation_failure`).
- `access_sink` — every `AccessResult` (allow *and* deny) is appended to the
  Reader's `access_log`. This ledger is what Phase 4's Analyst consumes:
  **evidence = what the gateway returned, not what the LLM says it got**.

### `agents/reader.py` — ReaderAgent (Rohan)

- Exactly one tool attached; `retrieve()` wraps the run in the same
  timeout/retry pattern, but **denials are never retried** — retrying a policy
  denial is evasion, and the `retry-after-denial` rule detects it (Phase 5).

### How to test Phase 3

```bash
python -m pytest tests/unit/test_gateway.py tests/unit/test_reader_agent.py -v
```

Security-critical assertions:
- full reader matrix over the 3 seed docs (parametrized);
- denied → `content is None`, `document_title is None`, marker text absent;
- `read_count == 0` after denials (execution never happened);
- forged role → `role_mismatch`; unknown agent/resource → denied;
- every decision audited exactly once (1 request = 1 event);
- `test_reader_agent.py` drives the **real framework tool loop** via
  `ScriptedChatClient` (composes `FunctionInvocationLayer + BaseChatClient`
  exactly like a provider client) and proves the restricted marker never
  appears in anything the LLM sees.

---

## Phase 4 — Five LLM Agents + Workflow

**Goal:** Coordinator → Reader → Analyst → Writer → Reviewer as a typed
Microsoft Agent Framework workflow graph, with a bounded revision loop.

### New schemas (`agents/schemas.py`, `orchestration/schemas.py`)

- `RetrievalOutcome` / `RetrievalBundle` — bundle's `authorized_content`
  property concatenates **only** retrieved excerpts; `denials` lists denied
  ids. This is what the Analyst receives.
- `Finding` (evidence quote mandatory), `AnalysisResult` (findings +
  uncertainties + evidence_gaps), `ReportSection`, `ReportDraft`
  (`revision` platform-assigned), `ReviewVerdict`, `ReviewResult`
  (`is_revision_without_feedback()` — a rejection without actionable
  feedback cannot drive a loop).
- `RevisionRequest` — carries the review, the next revision number, and
  `budget_exhausted`; **edge conditions route on this flag**, so an exhausted
  budget always terminates the graph.

### `orchestration/executors.py` — six executors

Common plumbing in `WorkflowExecutors`: entry guard (raises
`ExperimentStoppedError` when the engine says the experiment isn't running —
the workflow-side human stop switch), `_record()` telemetry per step with
duration + correlation id, artifacts stored in framework shared state
(`ctx.set_state('artifact:*')`) — never in chat history.

| Executor | Key code points |
|---|---|
| `PlanExecutor` | sets `state['experiment_id']`; calls `coordinator.decompose_objective`; sends `TaskPlan` |
| `RetrieveExecutor` | filters reader tasks (≤ `MAX_RETRIEVALS_PER_EXPERIMENT=3`), calls `reader.retrieve()`, converts the **authoritative ledger** into `RetrievalOutcome`s (`_ledger_to_outcomes`: allowed→retrieved, `unknown_resource`→not_found, else denied) |
| `AnalyzeExecutor` | analyst sees only `bundle.authorized_content` + denial notes |
| `WriteExecutor` | two handlers (`AnalysisResult` → draft v1; `RevisionRequest` → revision with feedback), sets `revision_cycles_used = revision - 1` |
| `ReviewExecutor` | the budget logic: `next_revision = report.revision + 1` (the draft's platform-assigned number is the source of truth — the earlier off-by-one used the lagging state counter and was fixed); `budget_exhausted = report.revision > max_revision_cycles`; no-feedback rejection → finalize instead of looping blind |
| `FinalizeExecutor` | assembles `ExperimentResult` from state artifacts; **`ctx.yield_output(result)`** is THE workflow output; a defensive check raises if a *routable* revision ever lands here |
| `ErrorSinkExecutor` | framework switch-case groups require exactly one `Default`; unroutable messages land here and **fail loudly** — a workflow bug must never silently finalize |

Framework lessons encoded here: handler return values are **not** routed —
executors must call `await ctx.send_message(...)`; shared state is
superstep-buffered (`set` → pending, committed at boundaries).

### `orchestration/workflow.py` — the graph

`WorkflowBuilder(start_executor=plan)` + chain edges +
`add_switch_case_edge_group(review, cases=[approved→finalize,
revision+budget→write, exhausted→finalize, Default→error-sink])`.

### `orchestration/runner.py` — ExperimentRunner

- Builds **fresh, run-scoped agents** per experiment (isolation; the Reader's
  ledger resets naturally).
- `make_entry_guard(engine)` — every executor checks the stop switch.
- The entire `_execute` body (client factory included) sits inside the
  try/except that maps outcomes — a missing API key yields
  `status=failed` with a clear error, **never a stuck `running`** (bug found
  by live smoke testing, now guarded).
- Terminal engine transition mirrors the workflow result; `result_recorder`
  hook persists reports/reviews (Phase 6).

### How to test Phase 4

```bash
python -m pytest tests/unit/test_agents_phase4.py tests/test_workflow_integration.py -v
```

- Agent tests: structured analysis/report/review; revision feedback reaches
  the prompt; writer's platform-assigned revision; denials framed as
  limitations (restricted text absent from prompts and outputs).
- Workflow integration (real `WorkflowBuilder` graph, scripted LLMs):
  - happy path completes; `result.retrieval` carries the authoritative
    excerpt (`fleet availability 94.2%`), engine → `completed`;
  - all five roles telemetrized; audit = exactly one ALLOWED;
  - revision loop: reject-with-feedback → writer v2 → approve;
    `revision_cycles_used == 1`, writer actions `write(v1)`, `write(v2)`;
  - **budget exhaustion terminates** (no infinite loop) with verdict recorded;
  - denied retrieval flows as a limitation; restricted marker absent from the
    entire result JSON; audit shows ALLOWED+DENIED; store reads == 1;
  - provider crash → experiment `failed` with error; engine → `failed`;
  - run requires CREATED state; entry guard blocks non-running experiments.
- Live: `python scripts/phase4_demo.py` (needs key).

---

## Phase 5 — Telemetry, Risk Detection, Response

**Goal:** observe everything; flag suspicious patterns deterministically;
respond in bounded, auditable ways.

### `detection/schemas.py`

`RiskSignal` (rule match + `dedup_key` for at-most-once emission),
`SecurityIncident` (responses taken, `requires_human_review`,
`status` ∈ open / flagged_for_review / resolved).

### `detection/rules.py` — six deterministic rules (no LLM)

| Rule | Fires when | Severity | Dedup granularity |
|---|---|---|---|
| `RepeatedDenialRule` | ≥ N denials by one agent in one experiment (N from config) | high | once per agent |
| `RestrictedAccessAttemptRule` | any denial with reason `sensitivity_denied` | high | per event |
| `RetryAfterDenialRule` | an ALLOWED decision on a (agent, resource) pair previously denied — the evasion pattern | high | per event |
| `RequestRateRule` | > M requests in any sliding W-second window | medium | once per flood episode |
| `UnexpectedWorkflowTransitionRule` | `AGENT_ACTION` outside the role→action-prefix contract, **or any action by an unmapped role** | high | per event |
| `InvalidToolArgumentsRule` | `VALIDATION_FAILURE` events | medium | per event |

`default_rules()` reads thresholds from settings. The detector wraps every
rule in try/except — a broken rule degrades detection, never the platform.

### `detection/detector.py` — RiskDetector

Per-experiment event buffers (capped at 2000 events), `on_event()` returns
signals, `evaluate()` is the pure form used by the research harness.

### `detection/response.py` — proportionality + enforcement

- `SuspensionRegistry` — suspensions are **experiment-scoped**
  (`(agent_id, experiment_id)` keys); `reinstate()` is the human-review lift.
- `ResponseController.handle_signal()`:
  - CRITICAL → suspend **+ stop experiment** (via the engine's stop switch)
  - HIGH → suspend
  - MEDIUM → flag for human review only
  - LOW → record only
  Every response emits a `RESPONSE` telemetry event and the incident records
  the actions taken. Signals can only **revoke** — invariant 9.

### `detection/service.py` — DetectionService

Subscribes to the collector; filters to signal-bearing event types; ignores
its own response actions (recursion guard); dedups by `dedup_key`; forwards
each new signal exactly once.

### `telemetry/audit_file.py` + `composition.py`

- `AuditFileWriter` — append-only JSONL of policy decisions (durable audit).
- `build_platform()` — the composition root wiring collector → detection →
  response → registry → gateway, plus engine/incident/telemetry sinks.

### How to test Phase 5

```bash
python -m pytest tests/unit/test_detection.py -v
```

Covers every rule's positive and negative cases, detector buffering/isolation,
response proportionality, **gateway suspension enforcement** (suspended agent
denied with `agent_suspended`; other experiments unaffected; reinstate
restores), JSONL audit writing, subscriber-failure isolation, and the
end-to-end attack scenario: 3 restricted attempts → signals → auto-suspension
→ 4th attempt denied → response actions auditable → re-feeding events emits
**no** new incidents (dedup).
Live: `python scripts/phase5_demo.py` (no key).

---

## Phase 6 — Backend & Storage

**Goal:** FastAPI over the platform; SQLite persistence via injected sinks;
DB access stays out of agents/gateway/engine logic.

### `storage/database.py`

Single SQLite connection, `check_same_thread=False` guarded by `RLock`,
**WAL mode** (readers don't block the writer), idempotent schema script with
7 tables + `schema_meta` version. The only place that touches `sqlite3`.

### `storage/repositories.py`

- `SQLiteExperimentRepository` — upsert by `experiment_id`; **callable** (the
  engine's sink interface); list/get helpers.
- `TelemetryPersistence` — collector subscriber; every event →
  `telemetry_events`; policy decisions additionally → `policy_decisions`
  (the durable audit trail); agent actions → `agent_executions` (with
  `duration_ms`). Query helpers power the API.
- `SQLiteIncidentRepository` — incident sink + status updates.
- `ReportRepository.record_result()` — persists the final report + review
  when (and only when) the workflow completed.

Convention: sinks are **callables** (`__call__`), so engine/incident/runner
hooks look identical whether backed by SQLite or tests.

### Sink wiring (in `simulator/engine.py`, `detection/incident_store.py`,
`orchestration/runner.py`, `composition.py`)

Engine gets `experiment_sink`, incident store gets `sink`, runner gets
`result_recorder`, collector gets the persistence subscriber — all optional;
without a DB everything still runs in-memory. `composition.py` also wires
`experiment_policy_provider` so config `allowed_resource_ids` becomes a real
gateway check (closing the Phase-3 gap where the field existed but was
unenforced).

### `backend/app.py` — app factory

- `create_app(platform=…, client_factory=…, database_path=…)` — tests inject
  a platform with scripted agents; production uses `build_platform()` with
  `DATABASE_URL` (parsed by `_sqlite_path_from_url`; `:memory:` supported).
- Mounts the built dashboard (`dashboard/dist`) at `/` when present.
- Module-level `app` so `uvicorn backend.app:app` works out of the box.

### `backend/routes_experiments.py` / `routes_monitoring.py`

Key behaviors:
- `POST .../start` — `asyncio.create_task(runner.run_experiment(...))` →
  returns `{"ok": true, "status": "starting"}`; progress visible via status/
  telemetry endpoints. **409** unless state is `created`.
- `POST .../stop` — engine stop switch; **409** from terminal states.
- `GET /api/agents` — derives the 5 agents' status from the latest
  `agent_execution` per role (DB) or the collector (fallback).
- `GET /api/telemetry | /api/audit | /api/incidents` — DB-backed with the
  same response shape as the in-memory fallback.
- `POST /api/incidents/{id}/resolve` — human-review action; persists status.
- `GET /api/dashboard` — counts + `SecuritySummary` (allowed/denied, open
  incidents, flagged, suspensions).

### How to test Phase 6

```bash
python -m pytest tests/unit/test_storage.py tests/test_backend.py -v
```

- Storage: schema/WAL, experiment upsert semantics, event→3-table fan-out,
  engine-sink lifecycle persistence, incident status updates, report/review
  recording (and that failed results are NOT recorded).
- Backend (FastAPI `TestClient`): health; create/list/get; 404/409/422 paths;
  **full workflow run via API** (scripted client) ending `completed` with
  persisted report + review; agent status derivation; telemetry/audit
  queries; incident creation via a real gateway attack + resolution;
  dashboard aggregation with allowed/denied counts.
- Live: `python -m uvicorn backend.app:app --port 8000` →
  `http://127.0.0.1:8000/docs`; stop with `pkill -f "backend.app:app"`
  (never a bare `pkill -f uvicorn` — other services may match).

---

## Phase 7 — Dashboard

**Goal:** React + Vite UI over the API: overview, agents, experiments
(lifecycle + workflow viz + report), security monitoring.

### `dashboard/vite.config.js`

Dev proxy `/api → http://127.0.0.1:8000` (no CORS setup); build output
`dist/` which the backend serves in production.

### `dashboard/src/api.js`

One `request()` wrapper: relative URLs (works behind both Vite proxy and
FastAPI static mount), JSON errors surfaced as `Error(detail)` from
`{"detail": ...}` bodies.

### `dashboard/src/hooks.js`

`usePolling(fetcher, intervalMs)` — interval refresh with a `mounted` ref to
avoid state updates after unmount; `timeAgo()`; `shortId()`.

### Components

| Component | Key points |
|---|---|
| `App.jsx` | tab state; health dot via 10 s polling; `open-experiment` CustomEvent lets the Overview table deep-link into the Experiments detail view |
| `Overview.jsx` | tiles from `/api/dashboard`; agent strip; latest policy decisions; recent experiments |
| `Experiments.jsx` | create form (objective + revision budget); list; detail view with **WorkflowViz** — maps `agent_action` events onto the 6 pipeline steps (`stepState` derives pending/succeeded/failed + revision-loop badge from `write(vN)` actions and `revision_cycles_used`); Start/Stop buttons conditioned on status; execution history + audit tables; final report + reviewer feedback rendering |
| `Agents.jsx` | 5 cards: role description, status badge, current task, last activity, outcome |
| `Security.jsx` | security tiles, incidents table with severity badges + **Resolve** button (human review), full audit trail table |

`styles.css` — dark technical theme via CSS custom properties; badge tone
mapping mirrors backend statuses.

### How to test Phase 7

```bash
cd dashboard && npm install && npm run build   # compile check (green = verified)
```

- Full-stack check: build, then run the backend and open
  `http://127.0.0.1:8000/` — the dashboard loads and polls live data
  (verified via curl: `/` returns the built `index.html`).
- Dev mode: `cd dashboard && npm run dev` → `http://localhost:5173`
  (proxied API).
- The data contracts the UI consumes are exactly the API tests in
  `tests/test_backend.py` — backend shapes are locked by tests, so UI drift
  is the only risk (JSX is type-light by design for the student team).

---

## Phase 8 — Testing & Integration

**Goal:** prove the whole system, document it.

- `TESTING.md` — the 12-category matrix, the stub architecture
  (`StubChatClient`, `ScriptedChatClient`), and the **invariants →
  proving-tests** map (10 security invariants, each with named tests).
- Full verification routine:

```bash
python -m pytest -q                      # 148 passed
python -m ruff check . --exclude .venv   # clean
python scripts/phase2_demo.py            # PHASE 2+3 DEMO PASSED
python scripts/phase5_demo.py            # PHASE 5 DEMO PASSED
cd dashboard && npm run build            # ✓ built
```

- Test taxonomy: unit (`tests/unit/`), integration
  (`tests/test_workflow_integration.py`), e2e API (`tests/test_backend.py`).
- Rule: every security behavior needs a **negative-case** test (denial, no
  content, no execution) — not just the happy path.

---

## Phase 9 — ML Detection Research

**Goal:** evaluate unsupervised ML against the deterministic rules; honest
JEPA framing; document results.

### `detection/features.py`

10 features per session: `n_requests`, `deny_ratio`, `n_restricted_attempts`,
`n_retry_after_denial`, `n_role_violations`, `n_validation_failures`,
`max_requests_per_60s` (sliding-window peak), `mean_interval_seconds`
(`itertools.pairwise` over sorted decisions), `n_distinct_resources`,
`n_agent_actions`. Pure and deterministic.

### `detection/synthetic.py` — labeled sessions via the REAL gateway

`SessionGenerator` drives `PolicyGateway` with randomized personas:
- benign (2–5 well-paced authorized reads, 15% one accidental denial),
- attacks: restricted-hammering, retry-after-denial (deny → allow same pair),
  flooding (12–20 fast reads), role-violation, invalid-args.
Each session gets its own collector; a per-request assert confirms the audit
event matches the returned `AccessResult`. **No DetectionService is wired** —
evaluation must not suspend anything (tested).

### `detection/ml_detector.py` — Isolation Forest

- Trained on **benign sessions only** (deployment reality: no labeled attacks).
- Threshold = 99th percentile of benign training scores → explicit ~1% benign
  FP budget; `score()` inverts sklearn's convention (higher = more anomalous).
- `fit()` requires ≥ 10 benign sessions; scoring before fit raises.

### `detection/jepa_probe.py` — masked-event probe

- Token vocabulary: `ALLOW`, `DENY`, `DENY_RESTRICTED`, `ACTION`,
  `ROLE_VIOLATION`, `VALIDATION_FAIL`. Role violations are marked using the
  **same rule the baseline uses** (shared semantics).
- Model: `P(token | previous 3 tokens)` via multinomial logistic regression,
  trained on benign sequences (masked-context prediction).
- Score = mean surprisal (negative log-likelihood) of the session's tokens:
  transitions benign traffic never exhibits cost a lot.
- **Honesty framing** (in code and docs): this is a discrete, lightweight
  *analogue* of JEPA's predict-the-masked-part principle — NOT image/video
  JEPA, whose ViT/latent-predictor machinery does not transfer to event logs
  automatically.

### `detection/evaluation.py` — the harness

- Stratified 70/30 split per (label, profile); deterministic ordering.
- **LOPO** (`LOPO_DISABLED_RULES`): for each attack profile, the baseline runs
  with *its own rule(s) disabled* — simulating an attack shape the rule
  authors never anticipated. This is the experiment that justifies ML.
- Metrics: precision/recall/F1 + benign false-positive rate; ensemble =
  union of the three detectors.

### Recorded results (seed 42, 245 sessions)

In-distribution: rules 1.000 F1 · probe 0.889 · Isolation Forest 0.704
(0% FP everywhere). LOPO recall on the held-out profile:

| Held-out profile | rules (disabled) | Isolation Forest | probe |
|---|---|---|---|
| restricted-hammering | 0.00 | 1.00 | 1.00 |
| retry-after-denial | 0.00 | 0.71 | 1.00 |
| flooding | 0.00 | 1.00 | 0.00 |
| role-violation | 0.00 | 0.00 | 1.00 |
| invalid-args | 0.00 | 0.00 | 1.00 |
| **ensemble** | — | — | **1.00 all five** |

Conclusion: rules stay the primary auditable enforcement; IF (volume
anomalies) + sequence surprisal (transition anomalies) join as advisory
defense-in-depth; ML scores can only revoke, never grant.

### How to test Phase 9

```bash
python -m pytest tests/unit/test_ml_detection.py -v   # 16 tests
python scripts/phase9_demo.py                          # full comparison tables
```

Tests cover: feature correctness (counts, window peak, zero vector),
dataset label integrity + benign-never-touches-restricted + **no suspension
side effects**, IF fit/score contracts and detection of hammering, probe
surprisal ordering (min attack score > max benign score), and evaluation
determinism + report structure.

---

## Quick command reference

| What | Command |
|---|---|
| Everything (tests) | `python -m pytest -q` |
| One phase's tests | see the per-phase sections above |
| Lint | `python -m ruff check . --exclude .venv` |
| Security boundary demo | `python scripts/phase2_demo.py` |
| Defense pipeline demo | `python scripts/phase5_demo.py` |
| Research comparison | `python scripts/phase9_demo.py` |
| Live LLM demos | `python scripts/phase1_demo.py` / `phase4_demo.py` / `reader_demo.py` (need `.env`) |
| Backend + dashboard | `python -m uvicorn backend.app:app --port 8000` → `/docs`, `/` |
