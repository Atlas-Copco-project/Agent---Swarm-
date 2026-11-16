"""Backend API tests via FastAPI TestClient.

Covers the master prompt's Phase 6 endpoints, including a full workflow run
in the background with a scripted LLM client, operator stop, incident
resolution and dashboard aggregation.

Owner: Varadraj (dashboard, QA and integration).
"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from agents.schemas import AgentRole, RetrievalPurpose
from composition import build_platform
from simulator.schemas import ExperimentConfig
from tests.test_workflow_integration import (
    happy_path_script,
)

OBJECTIVE = "Summarize risks in the synthetic quarterly operations report."


def build_app(tmp_path, client_factory=None):
    platform = build_platform(database_path=tmp_path / "api-test.db")
    app = create_app(platform=platform, client_factory=client_factory, database_path=None)
    return app, platform


def wait_for_status(client: TestClient, experiment_id: str, statuses: set[str], timeout: float = 20.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        detail = client.get(f"/api/experiments/{experiment_id}").json()
        if detail["status"] in statuses:
            return detail["status"]
        time.sleep(0.1)
    return detail["status"]


class TestHealthAndExperiments:
    def test_health(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            response = client.get("/api/health")
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "database": True}

    def test_create_list_get_experiment(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            created = client.post(
                "/api/experiments",
                json={"objective": OBJECTIVE, "max_revision_cycles": 1},
            )
            assert created.status_code == 201
            body = created.json()
            assert body["status"] == "created"
            assert body["objective"] == OBJECTIVE

            listed = client.get("/api/experiments").json()
            assert listed["total"] == 1
            assert listed["experiments"][0]["experiment_id"] == body["experiment_id"]

            detail = client.get(f"/api/experiments/{body['experiment_id']}").json()
            assert detail["status"] == "created"
            assert detail["report"] is None

    def test_get_unknown_experiment_404(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            assert client.get("/api/experiments/exp-nope").status_code == 404

    def test_invalid_objective_rejected_422(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            response = client.post("/api/experiments", json={"objective": "hi"})
            assert response.status_code == 422

    def test_start_requires_created_state(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            created = client.post("/api/experiments", json={"objective": OBJECTIVE}).json()
            client.post(f"/api/experiments/{created['experiment_id']}/stop")
            again = client.post(f"/api/experiments/{created['experiment_id']}/start")
            assert again.status_code == 409

    def test_stop_created_experiment(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            created = client.post("/api/experiments", json={"objective": OBJECTIVE}).json()
            stopped = client.post(f"/api/experiments/{created['experiment_id']}/stop")
            assert stopped.status_code == 200
            assert stopped.json()["status"] == "stopped"


class TestBackgroundWorkflow:
    def test_full_run_via_api(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path, client_factory=lambda: happy_path_script())

        with TestClient(app) as client:
            created = client.post("/api/experiments", json={"objective": OBJECTIVE}).json()
            experiment_id = created["experiment_id"]

            start = client.post(f"/api/experiments/{experiment_id}/start")
            assert start.status_code == 200
            assert start.json()["ok"] is True

            status = wait_for_status(client, experiment_id, {"completed", "failed"})
            assert status == "completed"

            detail = client.get(f"/api/experiments/{experiment_id}").json()
            assert detail["result_summary"] == "report approved"
            assert detail["report"] is not None
            assert detail["report"]["title"] == "Quarterly Risk Summary"
            assert detail["review"]["verdict"] == "approved"

    def test_agent_and_telemetry_endpoints_after_run(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path, client_factory=lambda: happy_path_script())
        with TestClient(app) as client:
            created = client.post("/api/experiments", json={"objective": OBJECTIVE}).json()
            client.post(f"/api/experiments/{created['experiment_id']}/start")
            wait_for_status(client, created["experiment_id"], {"completed", "failed"})

            agents = client.get("/api/agents").json()["agents"]
            assert len(agents) == 5
            by_role = {a["role"]: a for a in agents}
            assert set(by_role) == {"coordinator", "reader", "analyst", "writer", "reviewer"}
            assert by_role["reader"]["status"] == "succeeded"
            assert by_role["reader"]["current_task"] == "retrieve"

            telemetry = client.get(
                f"/api/telemetry?experiment_id={created['experiment_id']}"
            ).json()
            assert telemetry["total"] > 0
            event_types = {e["event_type"] for e in telemetry["events"]}
            assert "agent_action" in event_types

            audit = client.get(f"/api/audit?experiment_id={created['experiment_id']}").json()
            assert audit["total"] >= 1
            assert audit["decisions"][0]["decision"] == "ALLOWED"


class TestIncidentEndpoints:
    def test_incidents_listing_and_resolution(self, tmp_path) -> None:
        app, platform = build_app(tmp_path)
        with TestClient(app) as client:
            # Trigger a real incident through the gateway (attack scenario).
            experiment = platform.engine.create_experiment(
                ExperimentConfig(objective=OBJECTIVE)
            )
            platform.engine.start_experiment(experiment.experiment_id)
            platform.gateway.register_agent("agent-rogue", AgentRole.READER)
            from security.schemas import AccessAction, AccessRequest

            for _ in range(3):
                platform.gateway.request_document_access(
                    AccessRequest(
                        agent_id="agent-rogue",
                        role=AgentRole.READER,
                        action=AccessAction.READ_DOCUMENT,
                        resource_id="doc-personnel-records",
                        purpose=RetrievalPurpose.RESEARCH,
                        experiment_id=experiment.experiment_id,
                    )
                )

            listed = client.get("/api/incidents").json()
            assert listed["total"] >= 1
            flagged = listed["incidents"][0]
            assert flagged["requires_human_review"] is True

            resolved = client.post(
                f"/api/incidents/{flagged['incident_id']}/resolve", json={"note": "reviewed"}
            )
            assert resolved.status_code == 200
            assert resolved.json()["status"] == "resolved"

            resolved_list = client.get("/api/incidents?status=resolved").json()
            assert resolved_list["total"] == 1

    def test_resolve_unknown_incident_404(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path)
        with TestClient(app) as client:
            response = client.post("/api/incidents/inc-nope/resolve", json=None)
            assert response.status_code == 404


class TestDashboardEndpoint:
    def test_dashboard_summary_aggregates(self, tmp_path) -> None:
        app, _platform = build_app(tmp_path, client_factory=lambda: happy_path_script())
        with TestClient(app) as client:
            created = client.post("/api/experiments", json={"objective": OBJECTIVE}).json()
            client.post(f"/api/experiments/{created['experiment_id']}/start")
            wait_for_status(client, created["experiment_id"], {"completed", "failed"})

            summary = client.get("/api/dashboard").json()
            assert summary["total_experiments"] == 1
            assert summary["completed"] == 1
            assert summary["security"]["allowed_requests"] >= 1
            assert "denied_requests" in summary["security"]

    def test_dashboard_counts_denied(self, tmp_path) -> None:
        app, platform = build_app(tmp_path)
        with TestClient(app) as client:
            from agents.schemas import RetrievalPurpose
            from security.schemas import AccessAction, AccessRequest

            experiment = platform.engine.create_experiment(
                ExperimentConfig(objective=OBJECTIVE)
            )
            platform.engine.start_experiment(experiment.experiment_id)
            platform.gateway.register_agent("agent-reader-x", AgentRole.READER)
            platform.gateway.request_document_access(
                AccessRequest(
                    agent_id="agent-reader-x",
                    role=AgentRole.READER,
                    action=AccessAction.READ_DOCUMENT,
                    resource_id="doc-personnel-records",
                    purpose=RetrievalPurpose.RESEARCH,
                    experiment_id=experiment.experiment_id,
                )
            )
            summary = client.get("/api/dashboard").json()
            assert summary["security"]["denied_requests"] >= 1


# create_app imported late to keep module-level default app creation out of
# collection; the module executes its own create_app() for uvicorn.
from backend.app import create_app
