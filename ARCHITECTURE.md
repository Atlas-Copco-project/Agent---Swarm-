# AgentSwarm — Architecture

## 1. System overview

```
┌──────────────────────────────────────────────────────────────────┐
│  React + Vite dashboard (dashboard/)                             │
│  overview · experiments · agents · security                      │
└───────────────▲──────────────────────────────────────────────────┘
                │ HTTP (JSON) — dev: Vite proxy, prod: static mount
┌───────────────┴──────────────────────────────────────────────────┐
│  FastAPI backend (backend/)                                      │
│  experiments · agents · telemetry · audit · incidents · dashboard │
└───────────────▲──────────────────────────────────────────────────┘
                │ in-process
┌───────────────┴──────────────────────────────────────────────────┐
│  Orchestration (orchestration/)                                  │
│  ExperimentRunner → Microsoft Agent Framework Workflow (graph)   │
│  plan → retrieve → analyze → write → review ⇄(bounded)⇄ write    │
└───────┬───────────────────────────────────────┬──────────────────┘
        │ agent calls                          │ telemetry events
┌───────▼──────────────┐            ┌──────────▼──────────────────┐
│  Five LLM agents     │            │  Defensive services         │
│  agents/             │            │  telemetry/ collector       │
│  Coordinator (Aryan) │            │  detection/ rules→response  │
│  Reader     (Rohan)  │──request──▶│  IncidentStore              │
│  Analyst    (Rajanee)│   via tool │  SuspensionRegistry         │
│  Writer     (Chanchal│            └──────────┬──────────────────┘
│  Reviewer   (Varadraj│                       │
└───────┬──────────────┘            ┌──────────▼──────────────────┐
        │ ONLY path                 │  Storage (storage/)         │
┌───────▼──────────────┐            │  SQLite: experiments,       │
│  Policy Gateway      │──allow──▶  │  events, decisions,         │
│  security/gateway.py │            │  executions, incidents,     │
│  identity → resource │──deny──▶   │  reports, reviews           │
│  → scope → policy    │  (no       └─────────────────────────────┘
└───────┬──────────────┘   content)
        │ allow only
┌───────▼──────────────┐
│  MockResourceStore   │  synthetic, in-memory documents
│  resources/          │  (public / internal / restricted)
└──────────────────────┘
```

## 2. Component interactions

### 2.1 Agent layer (`agents/`)
- Five role agents wrap `agent_framework.Agent` (Microsoft Agent Framework 1.25.0).
- Tool-less agents (Coordinator, Analyst, Writer, Reviewer) share
  `agents/base.py::StructuredAgent`: one LLM call, `response_format=<Pydantic
  model>`, bounded retries (`AGENT_MAX_ATTEMPTS`), hard timeout
  (`AGENT_TIMEOUT_SECONDS`), token ceilings.
- The **Reader** is the only agent with a tool: `request_document(resource_id,
  purpose)`. The tool closure captures the **PolicyGateway only** — never the
  resource store. Every gateway result is appended to an authoritative
  `access_log` (the evidence ledger), which the workflow trusts instead of LLM
  claims.

### 2.2 Security layer (`security/`)
`PolicyGateway.request_document_access()` evaluates, fail-closed, in order:
1. **Identity** — registered agent, claimed role must match the registry.
2. **Suspension** — Response-Controller revocations (`agent_suspended`).
3. **Experiment state** — only `running` experiments may read.
4. **Resource** — unknown ids denied.
5. **Experiment scope** — config `allowed_resource_ids` (when set).
6. **Policy matrix** (`security/policies.py`) — role × sensitivity × purpose.
   `public` → any role; `internal` → reader with declared purpose;
   `restricted` → denied for everyone.
7. **Execute** — only now does the gateway call `MockResourceStore.read_document()`.
Every evaluation emits exactly one `POLICY_DECISION` telemetry event (the audit
trail). Denials return `content=None, document_title=None`.

### 2.3 Orchestration (`orchestration/`)
- `ExperimentRunner` builds fresh, run-scoped agents + executors per
  experiment, starts the engine record, runs the workflow, and maps the outcome
  (completed / stopped / failed) back onto the engine — an experiment can
  never hang in `running`.
- The workflow graph (`WorkflowBuilder`):
  `plan → retrieve → analyze → write → review`, with a `switch-case` group on
  the review output: approved → finalize; rejected-with-budget → writer
  (revision loop); budget exhausted → finalize; anything unexpected →
  **ErrorSinkExecutor** that fails loudly.
- The revision bound is enforced inside `ReviewExecutor` using the draft's
  platform-assigned `revision` number; shared state uses the framework's
  per-run `ctx` state (never chat history).
- Executors emit `AGENT_ACTION` telemetry with duration and correlation id.

### 2.4 Defensive services
- `telemetry/collector.py` — append-only event store with ordered synchronous
  subscribers (detection, persistence, audit file). Subscriber failures are
  contained.
- `detection/` — `DetectionService` subscribes to the collector, buffers events
  per experiment (bounded), runs six deterministic rules (no LLM), dedups
  signals, and hands each new signal once to the `ResponseController`:
  - CRITICAL → suspend agent + stop experiment
  - HIGH → suspend agent
  - MEDIUM → flag for human review (no access change)
  - LOW → record only
  All responses are auditable (`RESPONSE` events + `IncidentStore`).
- The gateway consults `SuspensionRegistry` — risk signals can only **revoke**.

### 2.5 Storage (`storage/`)
- SQLite via a single WAL connection guarded by a lock; the only SQL lives in
  `storage/` (schema + repositories).
- Platform services receive callables (sinks), never the DB: the engine gets
  an experiment sink, the incident store a sink, the runner a result recorder,
  the collector a persistence subscriber. PostgreSQL later = reimplement the
  repositories, no call-site changes.

## 3. Execution model notes

- Microsoft Agent Framework workflows execute in **supersteps** (BSP):
  messages emitted in one superstep are routed/executed in the next. The
  pipeline is sequential; the revision loop is bounded by the review budget.
- Handler return values are **not** auto-routed — executors send typed
  messages explicitly with `ctx.send_message(...)`; workflow output is emitted
  by `FinalizeExecutor` via `ctx.yield_output(result)`.
- Shared run state uses `ctx.set_state/get_state` (framework per-run state,
  superstep-buffered commits).

## 4. Ownership map (module → maintainer)

| Module | Owner |
|---|---|
| `agents/coordinator.py`, `orchestration/`, `simulator/` | Aryan |
| `agents/reader.py`, `agents/tools.py`, `security/` | Rohan |
| `agents/analyst.py`, `telemetry/`, `storage/` | Rajanee |
| `agents/writer.py`, `detection/` | Chanchal |
| `agents/reviewer.py`, `backend/`, `dashboard/`, QA | Varadraj |
| `agents/base.py`, `agents/llm_provider.py`, `config.py`, `composition.py` | lead (shared infrastructure) |

## 5. Known limitations

- The sandbox is **application-level only** — it is not an OS security
  boundary. Resources are synthetic and in-memory.
- SQLite runs single-file; move to PostgreSQL when multi-process writes matter.
- Agent status in the dashboard derives from the latest `AGENT_ACTION` events
  (last completed step), not live in-flight state.
