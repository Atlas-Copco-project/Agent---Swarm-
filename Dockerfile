# AgentSwarm production image.
# Multi-stage: build the React dashboard with Node, then run the FastAPI
# backend on a slim Python image serving the built dashboard at /.

# --- Stage 1: dashboard build ------------------------------------------------
FROM node:20-alpine AS dashboard-build

WORKDIR /build
COPY dashboard/package.json dashboard/package-lock.json* ./
RUN npm install --no-audit --no-fund

COPY dashboard/ ./
RUN npm run build

# --- Stage 2: backend runtime -------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# Non-root user for the runtime.
RUN groupadd --system agentswarm && useradd --system --gid agentswarm agentswarm

WORKDIR /app

# Install Python dependencies first (better layer caching).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code.
COPY *.py ./
COPY agents/ agents/
COPY orchestration/ orchestration/
COPY simulator/ simulator/
COPY security/ security/
COPY resources/ resources/
COPY telemetry/ telemetry/
COPY detection/ detection/
COPY backend/ backend/
COPY storage/ storage/
COPY scripts/ scripts/

# Pre-built dashboard from stage 1.
COPY --from=dashboard-build /build/dist/ dashboard/dist/

# Writable directory for the SQLite database (mounted as a volume).
RUN mkdir -p /data && chown -R agentswarm:agentswarm /app /data
USER agentswarm

ENV DATABASE_URL=sqlite:////data/agentswarm.db

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000"]
