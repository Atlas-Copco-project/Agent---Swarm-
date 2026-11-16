# AgentSwarm — Testing Guide

All commands are run from the project root with the virtual environment
active: `source .venv/bin/activate`.

## 1. How to run everything

```bash
# full test suite (offline; no API key needed)
python -m pytest -q

# lint
python -m ruff check . --exclude .venv

# dashboard build (requires Node 18+)
cd dashboard && npm install && npm run build

# demos (deterministic, no API key needed)
python scripts/phase2_demo.py     # engine + Policy Gateway boundary
python scripts/phase5_demo.py     # risk detection + defensive response

# live LLM demos (need .env with LLM_PROVIDER/LLM_MODEL/LLM_API_KEY)
python scripts/phase1_demo.py     # Coordinator structured planning
python scripts/phase4_demo.py     # full five-agent workflow
python scripts/reader_demo.py     # Reader tool loop through the gateway

# backend API
python -m uvicorn backend.app:app --port 8000   # http://127.0.0.1:8000/docs
```

## 2. Test matrix (as recorded: 132 passed, 0 failed)

| Category | Test files | Tests | What they prove |
|---|---|---|---|
| **Schema contracts** | `tests/unit/test_schemas.py` | 9 | TaskPlan/SubTask validation: unknown deps, self-deps, duplicate ids, >8 tasks, extra-field rejection, round-trip |
| **LLM provider adapter** | `tests/unit/test_llm_provider.py` | 8 | gemini/openai/openai-compatible/ollama mapping; fail-closed on missing key/base-url; unknown provider rejected |
| **Coordinator agent** | `tests/unit/test_coordinator.py` | 11 | structured output via framework; retry exhaustion on invalid JSON/schema; recovery after transient failure; timeout mapping; platform-owned experiment_id |
| **Analyst / Writer / Reviewer** | `tests/unit/test_agents_phase4.py` | 8 | structured analysis/report/review; revision feedback reaches prompt; denials framed as limitations, not gaps |
| **Resources (Phase 2)** | `tests/unit/test_resources.py` | 8 | store CRUD, unknown-id errors, duplicate rejection, read counting, seed integrity (3 docs, 3 sensitivities, synthetic-only content) |
| **Simulation engine** | `tests/unit/test_simulator.py` | 9 | full lifecycle, invalid transitions, terminal states, stop switch, lifecycle telemetry order |
| **Policy Gateway (security)** | `tests/unit/test_gateway.py` | 14 | authorization matrix (3 docs × roles × purposes); denied → no content/title; denials never touch the store; forged role rejected; stopped experiment blocks; every decision audited exactly once |
| **Reader integration** | `tests/unit/test_reader_agent.py` | 4 | REAL framework tool-invocation loop: allowed round-trip, denied → no restricted text in anything the LLM sees, invalid args fail closed |
| **Risk detection** | `tests/unit/test_detection.py` | 27 | 6 deterministic rules (repeated denial, restricted access, retry-after-denial, rate flood, unexpected transition, invalid args); detector buffering + rule isolation; response proportionality (critical→stop, high→suspend, medium→flag); gateway suspension enforcement; JSONL audit writer; subscriber-failure isolation; end-to-end attack scenario with dedup |
| **SQLite storage** | `tests/unit/test_storage.py` | 9 | schema/WAL; experiment upsert; telemetry→events+decisions+executions; incident persistence; report/review recording; engine-sink integration |
| **Five-agent workflow (integration)** | `tests/test_workflow_integration.py` | 9 | real WorkflowBuilder graph on scripted LLMs: happy path, platform id override, revision loop, budget exhaustion (no infinite loop), denied-retrieval flow, agent-failure → experiment FAILED, stop switch, run-state guard |
| **Backend API (e2e)** | `tests/test_backend.py` | 12 | health; create/list/get; 404/409/422 paths; start → background workflow → completed with persisted report+review; agent status; telemetry; audit; incidents + human resolution; dashboard aggregation |

## 3. How the offline LLM stubs work

No test contacts a real provider. Two protocol-compatible stubs live in
`tests/conftest.py`:

- `StubChatClient` — returns one canned response (used for structured-output
  agents).
- `ScriptedChatClient` — composes `FunctionInvocationLayer + BaseChatClient`
  exactly like a real provider client, so the framework's genuine
  function-invocation loop executes tools. It replays a scripted sequence
  (e.g. function_call → tool executes → final text), which is how the Reader
  and full workflow are tested offline.

The live provider path is covered by the demo scripts (gated on `.env`).

## 4. Security invariants verified by tests

| Invariant | Proving test(s) |
|---|---|
| No agent can bypass the Policy Gateway | `test_reader_agent.py` (tool closure holds the gateway only); architecture keeps the store unreachable from agent code |
| No LLM can independently authorize access | `test_gateway.py::test_llm_cannot_override_role` (forged role → `role_mismatch`) |
| Denied operations never execute | `test_gateway.py::test_denied_request_never_touches_store` (`read_count == 0`) |
| Denied operations return no protected content | `test_gateway.py` + `test_reader_agent.py::test_denied_read_returns_no_protected_content` (checked in tool result AND final answer AND full result JSON) |
| Every decision is logged | `test_gateway.py::test_every_decision_is_audited` (1 request = 1 audit event) |
| LLM output validated before use | schema tests (`extra="forbid"`) + coordinator/agent retry tests |
| Tool arguments schema-validated | `test_reader_agent.py::test_invalid_purpose_fails_closed` (+ `VALIDATION_FAILURE` telemetry) |
| Risk scores never grant permissions | `test_detection.py` response-proportionality tests — signals only revoke/suspend/stop |
| Human can stop an experiment | `test_simulator.py` stop tests + `test_backend.py::test_stop_created_experiment` + executor entry guards |
| Stopped/suspended access fails closed | `test_gateway.py::test_stopped_experiment_blocks_access`, `test_detection.py::TestSuspensionEnforcement` |

## 5. Recorded full verification (this exact run)

```text
$ python -m pytest -q
............................................................  [100%]
132 passed in 1.95s

$ python -m ruff check . --exclude .venv
All checks passed!

$ python scripts/phase2_demo.py   → PHASE 2+3 DEMO PASSED
$ python scripts/phase5_demo.py   → PHASE 5 DEMO PASSED
$ cd dashboard && npm run build   → ✓ built in 532ms (dist/ 163 kB JS, 6.8 kB CSS)
```

Live-server smoke test (uvicorn on :8000): health, create, start, stop,
dashboard, agents, telemetry all verified via curl; a started experiment with
an unreachable LLM reaches terminal state `failed` with a clear error (never
hangs in `running`).

## 6. Adding tests

- Unit tests → `tests/unit/`; integration/e2e → `tests/`.
- Reuse `tests/conftest.py` stubs; never hit real providers in CI.
- Every security-relevant behavior needs a test that proves the negative case
  (denial, no content, no execution) — not just the happy path.
- `pytest.ini` sets `asyncio_mode = auto`, so async tests need no decorators.
