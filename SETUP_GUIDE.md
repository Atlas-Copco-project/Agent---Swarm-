# AgentSwarm — Setup Guide

## 1. Prerequisites

- **Python 3.11+** (project standard: 3.12). Ubuntu 22.04 ships 3.10 — use
  `uv` to get a standalone CPython without sudo (step 2).
- **Node.js 18+** (only for the dashboard; verified with Node 20.19).
- **Git** for the repository.
- An LLM provider account for live demos: Google AI Studio (Gemini,
  https://aistudio.google.com/apikey), OpenAI, an OpenAI-compatible endpoint
  (OpenRouter/vLLM/LM Studio), or a local Ollama server.

## 2. Python environment

```bash
cd <project-root>

# if system python < 3.11:
python3 -m pip install --user uv
uv python install 3.12

uv venv --python 3.12 .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

## 3. Dependencies

```bash
pip install -r requirements.txt
```

This installs `agent-framework` (Microsoft Agent Framework meta package) and
`agent-framework-gemini` (the selected provider integration) plus FastAPI,
Pydantic, pytest, ruff and httpx.

> **Pitfall:** do NOT `pip install agent-framework-google` — it is a broken
> placeholder that corrupts `agent-framework-gemini`. If it happened:
> `pip uninstall agent-framework-google && pip install --force-reinstall agent-framework-gemini`.

## 4. Environment configuration

```bash
cp .env.example .env
```

Edit `.env` (never commit this file):

```env
LLM_PROVIDER=gemini                # gemini | openai | openai-compatible | ollama
LLM_MODEL=gemini-2.5-flash
LLM_API_KEY=<your Google AI Studio key>          # empty for ollama
LLM_BASE_URL=                      # only for openai-compatible endpoints

AGENT_TIMEOUT_SECONDS=60
AGENT_MAX_ATTEMPTS=3

RISK_REPEATED_DENIAL_THRESHOLD=3
RISK_RATE_LIMIT_MAX_REQUESTS=10
RISK_RATE_LIMIT_WINDOW_SECONDS=60

AUDIT_LOG_PATH=audit/audit-trail.jsonl
LOG_LEVEL=INFO
DATABASE_URL=sqlite:///./agentswarm.db
```

## 5. Verify the installation

```bash
python -m pytest -q            # 132 passed expected (offline, no key needed)
python -m ruff check . --exclude .venv
python scripts/phase2_demo.py  # PHASE 2+3 DEMO PASSED (no key needed)
python scripts/phase5_demo.py  # PHASE 5 DEMO PASSED (no key needed)
```

## 6. Live LLM demos (after setting the key)

```bash
python scripts/phase1_demo.py   # Coordinator structured planning
python scripts/reader_demo.py   # Reader tool loop through the gateway
python scripts/phase4_demo.py   # full five-agent workflow + report
```

## 7. Backend + dashboard

```bash
# backend (SQLite persistence enabled by default)
python -m uvicorn backend.app:app --port 8000
# API explorer: http://127.0.0.1:8000/docs

# dashboard option A: served by the backend (after building once)
cd dashboard && npm install && npm run build && cd ..
# → http://127.0.0.1:8000/ serves the built dashboard

# dashboard option B: live dev server (proxies /api to :8000)
cd dashboard && npm run dev
# → http://localhost:5173
```

## 8. Stopping a running backend safely

Find the exact process (do NOT use a bare `pkill -f uvicorn` — other services
on the machine may match):

```bash
pkill -f "backend.app:app"
```

## 9. Common issues

| Symptom | Cause | Fix |
|---|---|---|
| `LLM_PROVIDER must be one of …` | typo in `.env` | use gemini / openai / openai-compatible / ollama |
| `LLM_PROVIDER=gemini requires LLM_API_KEY` | key missing | paste the AI Studio key into `.env` |
| `ImportError` importing `agent_framework.gemini` | broken placeholder package installed | see pitfall in §3 |
| Experiments stuck `running` | (fixed bug) client factory raised outside the try block | update to current code — runner always reaches a terminal state |
| Port 8000 busy | another service | `--port 8001`, or stop the previous run (§8) |
| `pytest: No module named pip` inside venv | uv-created venvs ship without pip | run tools as `python -m pytest` / `python -m ruff`, or `uv pip install pip` |

## 10. Repository layout

See `README.md` for the module map and `ARCHITECTURE.md` for component
interactions.
