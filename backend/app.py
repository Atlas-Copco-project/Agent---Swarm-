"""FastAPI application factory for AgentSwarm.

Wires the platform (composition root) and exposes:
    * experiment lifecycle APIs (create / list / get / start / stop),
    * agent monitoring,
    * telemetry + audit trail queries,
    * incidents with human-review resolution,
    * dashboard summary.

Run:  uvicorn backend.app:app --reload   (from the project root)

Owner: Varadraj (dashboard, QA and integration).
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI

from backend.routes_experiments import router as experiments_router
from backend.routes_monitoring import router as monitoring_router
from composition import Platform, build_platform
from config import Settings, get_settings
from logging_setup import configure_logging
from orchestration.runner import ExperimentRunner

logger = logging.getLogger(__name__)


def create_app(
    *,
    settings: Settings | None = None,
    platform: Platform | None = None,
    client_factory=None,
    database_path: str | Path | None = "default",
) -> FastAPI:
    """Build the FastAPI app.

    Args:
        settings: settings override (defaults to process settings).
        platform: pre-built platform (tests inject this with scripted agents).
        client_factory: LLM client factory override for the runner (tests).
        database_path: SQLite path; "default" uses settings.database_url,
            None disables persistence (in-memory only).
    """
    settings = settings or get_settings()
    configure_logging(level=settings.log_level, log_json=True)

    if platform is None:
        if database_path == "default":
            database_path = _sqlite_path_from_url(settings.database_url)
        platform = build_platform(settings, database_path=database_path)

    app = FastAPI(
        title="AgentSwarm API",
        version="0.6.0",
        description="LLM-based safe simulation and defense - experiment and security APIs.",
    )
    app.state.platform = platform
    app.state.settings = settings
    app.state.runner = ExperimentRunner(
        platform.engine,
        platform.gateway,
        platform.collector,
        client_factory=client_factory or _default_client_factory(settings),
        result_recorder=platform.report_repo.record_result if platform.report_repo else None,
    )
    app.include_router(experiments_router)
    app.include_router(monitoring_router)

    @app.get("/api/health", tags=["health"])
    def health() -> dict:
        return {"status": "ok", "database": platform.db is not None}

    _mount_dashboard(app)
    return app


def _mount_dashboard(app: FastAPI) -> None:
    """Serve the built React dashboard from FastAPI when dist/ exists.

    Build it with:  cd dashboard && npm run build
    In dev, run the Vite dev server instead (it proxies /api to :8000).
    """
    from fastapi.staticfiles import StaticFiles
    from starlette.responses import FileResponse

    dist = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
    index_html = dist / "index.html"
    if not index_html.exists():
        logger.info("Dashboard dist/ not found; API-only mode (run npm run build to enable)")
        return

    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard_index() -> FileResponse:
        return FileResponse(index_html)


def _sqlite_path_from_url(url: str) -> str | None:
    """Translate settings.database_url into a SQLite file path.

    Examples: sqlite:///./agentswarm.db -> ./agentswarm.db
              sqlite:///:memory:       -> :memory:
    """
    prefix = "sqlite:///"
    if url.startswith(prefix):
        return url[len(prefix):]
    if url == "sqlite://:memory:" or url == "sqlite:///:memory:":
        return ":memory:"
    logger.warning("Unsupported DATABASE_URL %s; running without persistence", url)
    return None


def _default_client_factory(settings: Settings):
    def factory():
        from agents.llm_provider import create_chat_client

        return create_chat_client(settings)

    return factory


# Module-level default so `uvicorn backend.app:app` works out of the box.
app = create_app()
