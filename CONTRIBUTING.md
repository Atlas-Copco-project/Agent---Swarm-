# AgentSwarm — Contributing

## 1. Ownership structure (master prompt §11 — preserved)

| Member | Primary ownership | Files |
|---|---|---|
| Aryan | Coordinator agent, Simulator, workflow | `agents/coordinator.py`, `orchestration/`, `simulator/` |
| Rohan | Reader agent, Policy Gateway | `agents/reader.py`, `agents/tools.py`, `security/` |
| Rajanee | Analyst agent, Telemetry, Storage | `agents/analyst.py`, `telemetry/`, `storage/` |
| Chanchal | Writer agent, Risk detection, Evaluation | `agents/writer.py`, `detection/` |
| Varadraj | Reviewer agent, Dashboard, QA & Integration | `agents/reviewer.py`, `backend/`, `dashboard/`, `tests/` |
| Lead | Shared infrastructure | `agents/base.py`, `agents/llm_provider.py`, `agents/schemas.py`*, `config.py`, `composition.py`, `README.md` |

\* `agents/schemas.py` is the cross-team contract: changes require lead
approval and a heads-up to every agent owner, because all five agents and the
workflow depend on it.

## 2. Ground rules

1. **Define interfaces before parallel work.** Shared contracts live in
   `agents/schemas.py`, `telemetry/schemas.py`, `security/schemas.py`,
   `orchestration/schemas.py`.
2. **Avoid same-file collisions.** If two tasks must touch one file, sequence
   them or split the file first.
3. **Security changes need a test that proves the negative case** (denial,
   no content, no execution) before merge.
4. **Never commit secrets.** `.env` is gitignored; keys stay out of prompts,
   logs, screenshots and commits.
5. **No LangGraph / CrewAI / AutoGen.** Microsoft Agent Framework is the only
   orchestration layer (master prompt §3).
6. **All LLM output is untrusted.** Validate with Pydantic; enforce policy in
   code (`security/`), never in prompts.
7. **Deterministic security.** Risk rules and the gateway must stay LLM-free.

## 3. Workflow

```bash
# 1. branch from main
git checkout -b feature/<your-topic>

# 2. implement + add tests (offline stubs only — see TESTING.md §3)

# 3. before pushing, all of these must pass:
python -m pytest -q                      # full suite
python -m ruff check . --exclude .venv   # lint
cd dashboard && npm run build            # when dashboard touched

# 4. commit with a concise message, push, open a PR
```

PR checklist:
- [ ] tests pass locally (`python -m pytest -q`)
- [ ] lint clean (`ruff check`)
- [ ] new behavior has tests incl. failure paths
- [ ] docs updated when behavior/contracts changed (README, API docs,
      AGENT_DOCUMENTATION, SECURITY)
- [ ] no secrets, no generated artifacts (`dist/`, `.db`, logs) committed

## 4. Code style

- PEP 8, enforced by `ruff check` (project-wide, excludes `.venv`).
- Type hints on all public functions; Pydantic models for all cross-component
  data; `extra="forbid"` on schemas the LLM produces.
- Prompts live in `agents/prompts.py` only; SQL lives in `storage/` only;
  policy lives in `security/` only.
- Meaningful comments for complex logic; no TODO placeholders on critical
  components.

## 5. Test expectations per change type

| Change | Required tests |
|---|---|
| Agent prompt/logic | existing agent unit tests still pass; update stub scripts if output shape changed |
| Security layer | allow + deny matrix cases; "denied ⇒ no content, no execution" assertions |
| Workflow | happy path + one failure path via `tests/test_workflow_integration.py` patterns |
| Detection rule | positive + negative examples; dedup key stable |
| Storage | repository round-trip + upsert semantics |
| Backend | endpoint test incl. 4xx paths |
| Dashboard | `npm run build` green; API shapes match `backend/schemas.py` |
