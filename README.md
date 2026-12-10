# AgentSwarm — LLM-Based Safe Simulation & Defense

A controlled multi-agent AI simulation platform: five LLM-powered agents
(Coordinator, Reader, Analyst, Writer, Reviewer) collaborate on synthetic
tasks while an **independent Policy Gateway** enforces permissions, and
telemetry, risk detection and defensive responses are recorded for every
action.

**Core design rule:** LLMs may propose actions, but they never enforce their
own permissions. Every protected-resource operation passes through the Policy
Gateway (Phase 3).

This is a defensive, offline simulation built on synthetic in-memory
resources. It is an application-level sandbox, **not** an operating-system
security boundary, and it never touches real systems or real user data.

## Status

| Phase | Scope | Status |
|---|---|---|
| 1. Foundation & LLM connectivity | Coordinator agent, structured planning, provider adapter | **Done** (67 tests passing) |
| 2. Simulation engine | Experiment lifecycle engine, 3 synthetic documents, telemetry collector | **Done** |
| 3. Security layer | Policy Gateway (identity -> resource -> policy -> execute), audit trail | **Done** |
| 4. Five LLM agents | Full workflow via Agent Framework | **Done** (workflow + bounded revision loop) |
| 5. Telemetry & risk detection | Audit store, rule-based detection, responses | **Done** (6 rules, auto-suspension, JSONL audit) |
| 6. Backend | FastAPI APIs, SQLite persistence | **Done** (11 endpoints, 132 tests) |
| 7. Frontend | React + Vite dashboard | Not started |
| 8. Testing & integration | Full test matrix | Ongoing (67 tests) |
| 9. Advanced research | Isolation Forest + masked-event probe vs rules | **Done** (see docs/PHASE_9_RESEARCH.md, 148 tests) |

## Quick start

Requires Python 3.11+ (the included `.venv` uses CPython 3.12).

```bash
# from the project root
source .venv/bin/activate

# configure your LLM provider (Gemini default; also OpenAI, OpenAI-compatible, Ollama)
cp .env.example .env
# edit .env: LLM_PROVIDER, LLM_MODEL, LLM_API_KEY

# Phase 1 demo: Coordinator plans a synthetic experiment objective (needs key)
python scripts/phase1_demo.py

# Phase 2+3 demo: engine + Policy Gateway allow/deny boundary (NO key needed)
python scripts/phase2_demo.py

# Phase 4 demo: full five-agent workflow (needs key)
python scripts/phase4_demo.py

# Phase 5 demo: risk detection + automatic defensive response (NO key needed)
python scripts/phase5_demo.py

# Phase 9 demo: rules vs Isolation Forest vs sequence-probe comparison (NO key needed)
python scripts/phase9_demo.py

# Live Reader demo: LLM retrieval through the gateway (needs key)
python scripts/reader_demo.py

# run the backend API (SQLite persistence enabled by default)
.venv/bin/python -m uvicorn backend.app:app --port 8000
# then open http://127.0.0.1:8000/docs for the interactive API explorer

# run the test suite (no API key required — tests use stub LLM clients)
python -m pytest -q
```

## Repository layout

```
agentswarm/
├── agents/          # The five LLM agents (Coordinator done; Reader next)
├── orchestration/   # Microsoft Agent Framework workflows (Phase 4)
├── simulator/       # Experiment engine + synthetic scenarios (Phase 2)
├── security/        # Policy Gateway and policy rules (Phase 3)
├── resources/       # Synthetic mock documents (Phase 2)
├── telemetry/       # Event and audit collection (Phase 5)
├── detection/       # Risk rules and evaluation (Phase 5)
├── backend/         # FastAPI app: experiment, agent, telemetry, incident APIs
├── storage/         # SQLite schema + repositories (experiments, events, incidents, reports)
├── storage/         # Database models and repositories (Phase 6)
├── tests/           # Pytest unit and integration tests
├── dashboard/       # React + Vite frontend (Phase 7)
├── scripts/         # Runnable demos per milestone
├── config.py        # Environment-driven settings
├── logging_setup.py # Structured logging
├── requirements.txt
└── .env.example     # Variable names only — never commit real secrets
```

## Deployment

Docker (verified: build, healthcheck, dashboard serving, SQLite persistence
across containers):

```bash
docker compose up --build      # API + dashboard on http://127.0.0.1:8000
```

CI (GitHub Actions, .github/workflows/ci.yml): ruff + pytest, dashboard
build, and a Docker image build with a container health smoke test on every
push/PR to main.

## Documentation

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | System architecture and component interactions |
| [API_DOCUMENTATION.md](API_DOCUMENTATION.md) | All backend endpoints |
| [AGENT_DOCUMENTATION.md](AGENT_DOCUMENTATION.md) | Agent responsibilities, prompts, schemas, tools |
| [SECURITY.md](SECURITY.md) | Threat model, invariants, policy enforcement |
| [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) | SQLite schema |
| [SETUP_GUIDE.md](SETUP_GUIDE.md) | Full environment initialization |
| [TESTING.md](TESTING.md) | Test matrix, commands, recorded results |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Team ownership and workflow |
| [docs/PHASE_1_2_UPDATE.md](docs/PHASE_1_2_UPDATE.md) | Phase 1–2 update report |
| [docs/PHASE_CODE_GUIDE.md](docs/PHASE_CODE_GUIDE.md) | **Phase-by-phase code walkthrough + testing handbook** |
| [docs/MANUAL_TEST_GUIDE.md](docs/MANUAL_TEST_GUIDE.md) | **Hands-on manual test cases (TC-1.1 … TC-9)** |
| [docs/PHASE_9_RESEARCH.md](docs/PHASE_9_RESEARCH.md) | ML detection research: methods, results, limitations |

## Technology

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Agent framework | Microsoft Agent Framework (`agent-framework` 1.25.0) |
| LLM | Google Gemini (selected); configurable: OpenAI / OpenAI-compatible / Ollama |
| Validation | Pydantic v2 |
| Backend | FastAPI + Uvicorn |
| Storage | SQLite (PostgreSQL later) |
| Frontend | React + Vite |
| Testing | Pytest + pytest-asyncio |
| Observability | Python structured logging; OpenTelemetry (Phase 5) |

## Team ownership

| Member | Primary ownership |
|---|---|
| Aryan | Coordinator agent, simulator, shared agent infrastructure |
| Rohan | Reader agent, Policy Gateway |
| Rajanee | Analyst agent, telemetry, storage |
| Chanchal | Writer agent, risk detection, evaluation |
| Varadraj | Reviewer agent, dashboard, QA & integration |

## Security invariants (enforced across phases)

1. No agent can bypass the Policy Gateway.
2. No LLM output can grant permissions or override policy decisions.
3. LLM outputs are validated with Pydantic before any use.
4. Denied operations never execute and never leak protected content.
5. All authorization decisions are logged.
6. Timeouts, token limits and bounded retries everywhere.
7. A human operator can always stop an experiment.
