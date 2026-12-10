# AgentSwarm — Manual Test Guide

Step-by-step test cases **you** run by hand. Each case says: the command,
what you should see, and what it proves. Do them in order — later cases build
on earlier ones.

Prerequisites: `source .venv/bin/activate` from the project root; a working
`.env` (LLM_PROVIDER=gemini, a free-tier model like `gemini-3.5-flash`, your
key in LLM_API_KEY).

> **Mental model.** Dashboard (P7) talks HTTP to the Backend (P6), which calls
> the platform (P1–P5). Phase 8's 149 tests prove every arrow. Phase 9 adds
> ML detection research on top of the event stream.

---

## Phase 1 — Coordinator agent (LLM planning)

**TC-1.1 Structured planning (live, 1 LLM call)**

```bash
python scripts/phase1_demo.py
```

Expected: `Provider : gemini (...)`, then a `Validated TaskPlan` JSON with
`objective_summary`, 2–5 tasks, the FIRST task assigned to `reader` with
`target_resource_id: "doc-quarterly-report"` and `retrieval_purpose:
"research"`, later tasks `analyst` → `writer` → `reviewer` chained by
`depends_on`.

Proves: real LLM output parsed into the Pydantic schema — the framework
rejects anything that doesn't match.

**TC-1.2 Offline tests (no key)**

```bash
python -m pytest tests/unit/test_schemas.py tests/unit/test_llm_provider.py tests/unit/test_coordinator.py -v
```

Expected: 30 passed. Watch for `test_invalid_json_exhausts_retries_then_raises`
and `test_timeout_maps_to_agent_timeout` — bad LLM output and slow providers
fail safely.

---

## Phase 2 — Simulation engine + resources

**TC-2.1 Lifecycle demo (no key)**

```bash
python scripts/phase2_demo.py
```

Expected: experiment created → running; ALLOWED read of `doc-quarterly-report`;
DENIED reads for the restricted doc (`sensitivity_denied`), the wrong role
(`role_not_permitted`) and an impostor agent (`unknown_agent`); after stop,
even the allowed request is denied (`experiment_stopped`); final line
`PHASE 2+3 DEMO PASSED`.

**TC-2.2 Offline tests**

```bash
python -m pytest tests/unit/test_resources.py tests/unit/test_simulator.py -v
```

Expected: 17 passed. Key idea: `store.read_count == 0` after denials proves
denied requests never touch the documents.

---

## Phase 3 — Policy Gateway + Reader

**TC-3.1 Reader loop (live, ~3 LLM calls)**

```bash
python scripts/reader_demo.py
```

Expected: first task retrieves `doc-quarterly-report` and summarizes risk
notes; second task asks for `doc-personnel-records` and the Reader reports a
denial WITHOUT inventing content. Final audit: one ALLOWED + one DENIED.

**TC-3.2 Offline tests**

```bash
python -m pytest tests/unit/test_gateway.py tests/unit/test_reader_agent.py -v
```

Expected: 21 passed. These prove: forged role → `role_mismatch`; denied =
no content anywhere (even in what the LLM sees); every decision audited.

---

## Phase 4 — Five-agent workflow (live)

**TC-4.1 Full workflow (live, ~8 LLM calls)**

```bash
python scripts/phase4_demo.py
```

Expected: `Workflow status : completed`; `Plan: N task(s)`; Retrieval shows
`doc-quarterly-report -> retrieved`; 1+ findings; a titled report
(revision 1); `Review : approved`; then the full report text printed. Note the
report only cites facts from the document (94.2% availability etc.) — the
Analyst/Writer never invent evidence.

**TC-4.2 Workflow tests (offline, real graph + scripted LLMs)**

```bash
python -m pytest tests/unit/test_agents_phase4.py tests/test_workflow_integration.py -v
```

Expected: 17 passed. Look at `test_revision_budget_prevents_infinite_loop` —
rejections can't loop forever — and `test_denied_document_flows_as_limitation`.

---

## Phase 5 — Detection & response

**TC-5.1 Defense pipeline (no key)**

```bash
python scripts/phase5_demo.py
```

Expected: 3 denied attempts against the restricted doc → the agent is
**automatically suspended** (`agent_suspended` on attempt 2+); incidents
`restricted-access-attempt` and `repeated-denial` recorded and flagged for
review; a public-doc read afterwards is STILL denied (suspension); JSONL audit
lines written.

**TC-5.2 Offline tests**

```bash
python -m pytest tests/unit/test_detection.py -v
```

Expected: 27 passed, ending with the end-to-end attack scenario and dedup
proof.

---

## Phase 6 — Backend & storage (manual, this is the one to do by hand)

Start the backend in a terminal and LEAVE IT RUNNING:

```bash
python -m uvicorn backend.app:app --port 8000
```

Open `http://127.0.0.1:8000/docs` in a browser — the interactive API explorer.

**TC-6.1 Health** — GET `http://127.0.0.1:8000/api/health`
Expected: `{"status":"ok","database":true}` (database:true = SQLite wired).

**TC-6.2 Create** — in /docs, POST `/api/experiments` with body
```json
{"objective": "Manual: analyze doc-quarterly-report for risks.", "max_revision_cycles": 1}
```
Expected: 201, `"status": "created"`, an `experiment_id`. Copy it (below = `$EXP`).

**TC-6.3 See it in the database** — new terminal:
```bash
.venv/bin/python -c "import sqlite3; [print(r) for r in sqlite3.connect('agentswarm.db').execute('SELECT experiment_id, status FROM experiments ORDER BY created_at DESC LIMIT 3')]"
```
Expected: your experiment with status `created` — the API wrote to SQLite.

**TC-6.4 Start** — POST `/api/experiments/$EXP/start`
Expected: `{"ok": true, "status": "starting"}` — returns immediately; the
workflow runs in the background. Wait ~40–60 s (LLM calls take time).

**TC-6.5 Watch progress** — GET `/api/experiments/$EXP` repeatedly.
First `running`, finally `completed` with `result_summary: "report approved"`
and non-null `report` + `review`.

**TC-6.6 Footprints** — GET `/api/telemetry?experiment_id=$EXP`
Expected (newest first): lifecycle `completed`; actions finalize, review,
write(v1), analyze, retrieve, plan — one row per workflow step.

**TC-6.7 Audit** — GET `/api/audit?experiment_id=$EXP`
Expected: exactly one `ALLOWED doc-quarterly-report` decision per retrieval.

**TC-6.8 Invalid transitions are rejected** — POST `/api/experiments/$EXP/stop`
on the completed experiment. Expected: **409** (terminal states accept
nothing).

**TC-6.9 Unknown id** — GET `/api/experiments/exp-nope`. Expected: **404**.

**TC-6.10 Stop switch** — create another experiment, POST `/stop` on it
while `created`. Expected: `"status": "stopped"`; starting it afterwards
gives **409**.

---

## Phase 7 — Dashboard (manual, browser)

With the backend running: open **http://127.0.0.1:8000/**

**TC-7.1 Overview tab** — tiles reflect `/api/dashboard` (1 completed
experiment etc.); Latest policy decisions table shows your ALLOWED row;
Recent experiments lists your experiment (click a row → detail view).

**TC-7.2 Experiments tab** — create a new experiment from the form; it
appears as `created`; click it → detail view; press ▶ Start; watch the
workflow stepper flip Coordinator → Reader → … → Finalize from `pending` to
`succeeded` while the page polls every ~2.5 s. When done, the report +
reviewer verdict render at the bottom.

**TC-7.3 Agents tab** — five cards (Aryan/Rohan/Rajanee/Chanchal/Varadraj)
with status `succeeded` and their last task after TC-6.4.

**TC-7.4 Security tab** — allowed/denied counters; incidents list (empty
unless TC-5.1 ran in the same DB); audit table.

Dev mode alternative (hot reload): `cd dashboard && npm run dev` →
http://localhost:5173 (proxies /api to :8000).

---

## Phase 8 — Test suite (manual, one command)

```bash
python -m pytest -q            # 149 passed
python -m ruff check . --exclude .venv
```

Optional per-phase runs are listed in `docs/PHASE_CODE_GUIDE.md`. The suite
never calls the internet — scripted stubs simulate the LLM, so it is
deterministic and free.

---

## Phase 9 — ML detection research (manual)

```bash
python scripts/phase9_demo.py
```

Expected: dataset 245 sessions; in-distribution table (rules 1.000 F1 on
known shapes); **LOPO table** — when a rule for an attack is disabled, rules
drop to 0.00 recall but the learned detectors still catch it (Isolation
Forest: volume anomalies; masked-event probe: transition anomalies); ensemble
recall 1.00 on all five profiles.

---

## Manual security walkthrough (the showcase scenario)

1. `python scripts/phase5_demo.py` — watch the rogue agent get suspended.
2. Start the backend, open the dashboard Security tab — the incidents from
   that demo live in a separate in-memory run, so instead: run TC-5.1, then
   note the JSONL audit file path it printed; `cat` it to see the raw audit
   lines.
3. For dashboard-visible incidents: POST several restricted-doc reads through
   `/docs` (authorize with the API explorer) for one experiment — incidents
   appear in the Security tab and you can press **Resolve** (human review).

## Troubleshooting

| Symptom | Meaning | Fix |
|---|---|---|
| `429 RESOURCE_EXHAUSTED` | Gemini quota gone for that model | pick a free-tier model (see `LLM_MODEL` in `.env`); the app now fails fast instead of retrying 3× |
| leading tab/space in `.env` values | invalid model id | rewrite the line cleanly (`LLM_MODEL=gemini-3.5-flash`) |
| experiment stuck `running` | (fixed bug) | update code; current runner always reaches a terminal state |
| `409` on start/stop | state transition not allowed | correct behavior — see TC-6.8/6.10 |
| dashboard shows `backend offline` | backend not running | start uvicorn (Phase 6 section) |
