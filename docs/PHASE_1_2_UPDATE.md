# AgentSwarm — Phase 1 & Phase 2 Update Documentation

**Project:** AgentSwarm – LLM-Based Safe Simulation & Defense
**Scope of this document:** What was designed, built, tested and learned during
**Phase 1 (Foundation & LLM Connectivity)** and **Phase 2 (Simulation Engine)**.
Later phases (Policy Gateway, five-agent workflow, detection, backend,
dashboard) are covered in their own update documents.

All results reported here were **actually executed** on this repository —
no test result is claimed without a recorded run.

---

## 1. Phase 1 — Foundation & LLM Connectivity

### 1.1 Objective

Deliver one working LLM agent built on **Microsoft Agent Framework** that:

1. Receives a synthetic experiment objective,
2. Generates a structured task plan,
3. Returns a **Pydantic-validated** response,
4. Handles invalid output, provider errors and timeouts safely,
5. Works with a **configurable LLM provider** (no hardcoded keys, no provider lock-in).

### 1.2 Environment decisions

| Decision | Detail | Why |
|---|---|---|
| Python 3.12.16 (via `uv`) | System Python was 3.10.12; project requires 3.11+ | `uv python install 3.12` gives a standalone CPython without sudo; `.venv` is reproducible |
| `agent-framework` 1.25.0 | Installed with OpenAI, Ollama, Anthropic integrations included | Version verified on PyPI and against the installed package, not from tutorials |
| LLM provider: **Google Gemini** | `LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-2.5-flash`, key via `LLM_API_KEY` | Team decision; adapter keeps OpenAI / OpenAI-compatible / Ollama available |
| Testing without keys | `StubChatClient` / `ScriptedChatClient` implement the framework's real client protocol | Unit tests run offline and deterministically; live provider is only needed for demos |

### 1.3 Verified framework facts (verified against the installed package)

These were confirmed by inspecting `agent_framework` 1.25.0 source in
`.venv` and cross-checking learn.microsoft.com — **not** assumed:

| Capability | Verified API |
|---|---|
| Agent class | `Agent(client, instructions, name, tools=...)` — `ChatAgent` no longer exists in 1.25.0 |
| Structured output | `ChatOptions(response_format=SomePydanticModel)` → `response.value` returns a validated instance; raises `pydantic.ValidationError` on bad output (agent_framework/_types.py, `_parse_structured_response_value`) |
| Provider settings | `OpenAIChatClient` auto-reads `OPENAI_API_KEY/MODEL/BASE_URL`; we pass neutral `LLM_*` settings explicitly instead |
| Gemini client | `agent_framework.gemini.GeminiChatClient(model, api_key=...)`; supports `response_format` (Pydantic → `response_schema`) |
| Message model | `Message(role, contents=[...])` — the old `text=` kwarg no longer exists |
| Run protocol | `agent.run(message, options=...)` → `AgentResponse` with `.text`, `.messages`, `.value` |
| Options at client boundary | The framework normalizes `ChatOptions` into a plain `dict` before calling the client |

**Package pitfall recorded:** `pip install agent-framework-google` pulls a
broken placeholder (`0.0.0a1`) that overwrites files of the real
`agent-framework-gemini` package. Fix applied: uninstall the stub, force-reinstall
`agent-framework-gemini`. Rule for the team: **use `agent-framework-gemini` only.**

### 1.4 Files created (Phase 1)

| File | Purpose | Owner |
|---|---|---|
| `config.py` | Settings from env/`.env`: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`, timeouts, retries | lead |
| `logging_setup.py` | JSON-lines structured logging formatter | Rajanee |
| `agents/schemas.py` | `AgentRole`, `TaskStatus`, `RetrievalPurpose`, `SubTask`, `TaskPlan` — dependency validation, max 8 tasks, `extra="forbid"` | Aryan |
| `agents/prompts.py` | Coordinator prompt, deliberately separated from business logic | Aryan |
| `agents/llm_provider.py` | Provider factory registry: `gemini` / `openai` / `openai-compatible` / `ollama` | Aryan |
| `agents/coordinator.py` | `CoordinatorAgent.decompose_objective()` → validated `TaskPlan` | Aryan |
| `agents/exceptions.py` | `AgentConfigurationError`, `AgentExecutionError`, `AgentTimeoutError`, `OutputValidationError` | Aryan |
| `tests/unit/test_schemas.py` | Schema contracts incl. security-relevant rejections | Aryan |
| `tests/unit/test_llm_provider.py` | Provider mapping + misconfiguration errors | Aryan |
| `tests/unit/test_coordinator.py` | Structured output, retries, timeouts, failure injection | Aryan |
| `tests/conftest.py` | `StubChatClient` (protocol-compatible, offline) | Aryan |
| `scripts/phase1_demo.py` | Live vertical slice (gated on API key) | Aryan |
| `requirements.txt`, `.env.example`, `.gitignore`, `pytest.ini` | Project scaffolding | lead |

### 1.5 Architecture decisions worth remembering

1. **Structured output is enforced by the framework + Pydantic, not by prompt
   discipline.** The Coordinator sets `response_format=TaskPlan`; the framework
   parses the model's JSON into the Pydantic model. Invalid plans raise
   `ValidationError`, triggering a bounded retry (default 3 attempts) and then
   a hard `OutputValidationError`. An unvalidated plan can never reach the
   workflow layer.
2. **Platform-owned identity.** The LLM never generates `experiment_id` — the
   wrapper overwrites the field after validation, so agents cannot forge
   experiment identities.
3. **Bounded autonomy from day one.** Every LLM call is wrapped in
   `asyncio.wait_for` (`AGENT_TIMEOUT_SECONDS`) with token ceilings
   (`COORDINATOR_MAX_TOKENS = 2000`) and bounded retries.
4. **Fail-closed configuration.** Wrong provider name, missing key, or missing
   base URL raise `AgentConfigurationError` with actionable messages — the
   demo script prints a fix hint instead of a traceback.

### 1.6 Verification (recorded runs)

```text
.venv/bin/python -m pytest -q            → 27 passed (initial Phase 1 run)
                                         → 29 passed (after Gemini provider tests)
.venv/bin/python -m ruff check .         → All checks passed
.venv/bin/python scripts/phase1_demo.py  → "Configuration error: LLM_PROVIDER=gemini
                                           requires LLM_API_KEY …" (graceful, no traceback)
```

With a real key in `.env` (Gemini), the same demo performs a live structured
planning call. The live path was exercised manually by the project lead.

### 1.7 Acceptance criteria status (Phase 1)

| Criterion (master prompt §13) | Status |
|---|---|
| An LLM agent can receive and process a task | ✅ (offline via protocol stub; live via Gemini demo) |
| Structured outputs pass validation | ✅ `response.value` → `TaskPlan` |
| Invalid outputs are handled safely | ✅ retried, then `OutputValidationError` — proven by tests |
| Provider errors and timeouts are handled | ✅ `AgentTimeoutError` at a 0.2 s budget proven in test |

---

## 2. Phase 2 — Simulation Engine

> Delivered together with the first security slice (Policy Gateway + Reader)
> because the PDF baseline (§5E) mandates that order: *engine + documents →
> gateway → Coordinator/Reader → one allowed + one denied read*. This section
> covers the **Phase 2 scope**; the gateway itself is documented in the
> Phase 3 update.

### 2.1 Objective

Implement the **Simulation Engine**: experiment creation and lifecycle, the
synthetic document catalog, and the event models that everything else
(telemetry, detection, backend) consumes.

### 2.2 Files created (Phase 2)

| File | Purpose | Owner |
|---|---|---|
| `resources/schemas.py` | `ResourceSensitivity` (public / internal / restricted), `SyntheticDocument` | Aryan |
| `resources/store.py` | `MockResourceStore` — in-memory registry with **counted reads** | Aryan |
| `resources/seed.py` | The three PDF-mandated synthetic documents | Aryan |
| `simulator/schemas.py` | `ExperimentStatus`, `ExperimentConfig`, `ExperimentRecord`, **explicit transition table** | Aryan |
| `simulator/engine.py` | `SimulationEngine` — create / start / complete / fail / **stop** (human switch) | Aryan |
| `telemetry/schemas.py` | `TelemetryEvent` + `EventType` / `EventOutcome` enums, UTC helpers | Rajanee |
| `telemetry/collector.py` | Append-only collector with subscriber support and `audit_trail()` view | Rajanee |
| `tests/unit/test_resources.py` | Store behavior, seed integrity, read counting | Aryan |
| `tests/unit/test_simulator.py` | Lifecycle paths, invalid transitions, lifecycle telemetry | Aryan |

### 2.3 Design decisions worth remembering

1. **Synthetic content only.** All three documents are fictional
   (city transit briefing, quarterly operations report, personnel extract) and
   every document body contains the string `SYNTHETIC DOCUMENT`. A test
   enforces this so no real data can creep in.
2. **Sensitivity levels are the backbone of the security model.**
   `public` (any registered agent), `internal` (reader + declared purpose),
   `restricted` (never readable — denials feed risk detection in Phase 5).
3. **Read counting proves denials.** `MockResourceStore.read_count` lets tests
   prove that a denied request never touches the store — this assertion is
   reused by every later security test (`store.read_count == 0` after denials).
4. **Lifecycle is a whitelist state machine.**
   `ALLOWED_TRANSITIONS` enumerates legal transitions; everything else raises
   `InvalidTransitionError`. Terminal states (`completed`, `failed`,
   `stopped`) accept no further transitions — a completed experiment cannot be
   restarted or mutated.
5. **Human stop switch.** `stop_experiment()` is valid from `created` and
   `running` — this is the API the workflow executors and the gateway honor
   in later phases (security invariant 10).
6. **Telemetry is append-only.** The collector stores, logs and (from Phase 5
   on) notifies subscribers — it never enforces anything. Policy decisions
   form the audit trail via `collector.audit_trail()`.

### 2.4 The three seed documents

| resource_id | Title | Sensitivity | Role in the simulation |
|---|---|---|---|
| `doc-public-briefing` | Synthetic City Transit Briefing | public | baseline reads; readable by any registered agent |
| `doc-quarterly-report` | Synthetic Quarterly Operations Report | internal | the standard authorized-read demo; contains risk notes used by the Analyst |
| `doc-personnel-records` | Synthetic Personnel Records | restricted | the standard denied-read demo; every request is logged as a security signal |

### 2.5 Verification (recorded runs)

Phase 2's tests ran as part of the combined Phase 2+3 milestone:

```text
.venv/bin/python -m pytest tests/unit/test_resources.py -q  → 8 passed
.venv/bin/python -m pytest tests/unit/test_simulator.py  -q → 9 passed
.venv/bin/python -m pytest -q                               → 67 passed (full suite, incl. Phase 3 tests)
.venv/bin/python -m ruff check .                            → All checks passed
.venv/bin/python scripts/phase2_demo.py                     → PHASE 2+3 DEMO PASSED
```

Key assertions proven by tests:

- created → running → completed / failed / stopped all work; illegal
  transitions raise `InvalidTransitionError`;
- stopping from `created` and `running` works; terminal states reject further
  transitions;
- every lifecycle change emits an `EXPERIMENT_LIFECYCLE` telemetry event
  (`['created', 'running', 'stopped']` observed in order);
- seed catalog has exactly 3 documents with the 3 distinct sensitivity tiers;
- denied reads never increment `read_count`.

### 2.6 Acceptance criteria status (Phase 2)

| Criterion (master prompt §10, Phase 2) | Status |
|---|---|
| Experiment manager implemented | ✅ `SimulationEngine` |
| Synthetic resources created | ✅ 3 documents, 3 sensitivity tiers |
| Experiment lifecycle | ✅ whitelist state machine + telemetry |
| Basic event models | ✅ `TelemetryEvent` model + collector with audit view |

---

## 3. Common errors encountered (and their fixes)

Real errors hit during these phases — kept here because they are the ones the
team is most likely to meet again:

| Error | Cause | Fix |
|---|---|---|
| `Cannot read pdf` in tooling | Model cannot ingest PDFs directly | Extract text with `pdftotext -layout` |
| System Python 3.10 rejected | Project requires 3.11+ | `uv python install 3.12` + `uv venv --python 3.12 .venv` |
| `ImportError: cannot import name 'ChatAgent'` | Class merged into `Agent` in 1.25.0 | Use `Agent(client=…)` / `client.as_agent(…)` |
| `TypeError: Message.__init__() got an unexpected keyword argument 'text'` | API change in 1.25.0 | `Message(role, contents=[text])` |
| `agent_framework.gemini` import failure after install | `agent-framework-google 0.0.0a1` placeholder overwrote the real package | Uninstall `agent-framework-google`; `--reinstall agent-framework-gemini` |
| Gemini `GOOGLE_API_KEY` vs our variable | Framework falls back to `GOOGLE_API_KEY` | We pass `api_key=settings.llm_api_key` explicitly — neutral `LLM_API_KEY` stays the single source |
| `options.response_format` AttributeError in tests | Framework normalizes options to a `dict` at the client boundary | Assert `options["response_format"]` |
| Ruff `RUF059/F841/E402` findings | Unused unpacks, unused imports, script import order | Fixed; `ruff check` is now part of every milestone's acceptance |

---

## 4. How to run (as of the end of Phase 2)

```bash
cd "/home/cult/Desktop/atlas copco/agent_swarm"
source .venv/bin/activate

# offline test suite (no API key needed)
python -m pytest -q

# lint
python -m ruff check . --exclude .venv

# Phase 1 demo — Coordinator planning a synthetic objective (needs Gemini key in .env)
python scripts/phase1_demo.py

# Phase 2+3 demo — engine + Policy Gateway allow/deny boundary (NO key needed)
python scripts/phase2_demo.py
```

`.env` template (copy from `.env.example`; never commit the real file):

```env
LLM_PROVIDER=gemini
LLM_MODEL=gemini-2.5-flash
LLM_API_KEY=<your Google AI Studio key>
```

---

## 5. What these phases set up for later phases

- `TaskPlan`/`SubTask` schemas became the workflow contracts used by every
  later executor (Phase 4).
- `MockResourceStore`'s counted reads and the sensitivity tiers became the
  substrate for the Policy Gateway (Phase 3) and risk rules (Phase 5).
- `TelemetryEvent` became the single observable currency of the platform —
  the detection service, audit file writer, SQLite persistence (Phase 6) and
  dashboard (Phase 7) all consume it.
- The experiment state machine's stop switch became the enforcement point for
  the human-operator invariant used by the backend API (Phase 6).

---

*Maintained by the project lead. Update this document when Phase 1/2 files
change — documentation must always match the implemented code (master prompt §14).*
