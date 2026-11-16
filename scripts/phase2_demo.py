"""Phase 2+3 demo: Simulation Engine + Policy Gateway security boundary.

Requires NO LLM API key - this exercises the deterministic security stack:

    1. Create and start an experiment (lifecycle telemetry).
    2. ALLOWED read:   reader -> doc-quarterly-report (internal, research).
    3. DENIED read:    reader -> doc-personnel-records (restricted).
    4. DENIED read:    writer  -> doc-quarterly-report (role not permitted).
    5. DENIED read:    unknown agent id.
    6. Stop the experiment; verify stopped experiments block access.
    7. Print the full audit trail.

Run:  python scripts/phase2_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.schemas import AgentRole, RetrievalPurpose
from config import get_settings
from logging_setup import configure_logging
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from security.schemas import AccessAction, AccessRequest, PolicyDecision
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig, ExperimentStatus
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventType


def banner(text: str) -> None:
    print(f"\n{'=' * 64}\n{text}\n{'=' * 64}")


def main() -> int:
    get_settings()
    configure_logging(level="ERROR", log_json=False)  # keep demo output readable

    collector = TelemetryCollector(emit_logs=False)
    engine = SimulationEngine(collector=collector)
    store = create_seeded_store()
    gateway = PolicyGateway(
        store,
        collector,
        experiment_status_provider=lambda exp_id: (
            engine.get_experiment(exp_id).status.value if exp_id else None
        ),
    )
    for agent_id, role in (
        ("agent-reader", AgentRole.READER),
        ("agent-writer", AgentRole.WRITER),
    ):
        gateway.register_agent(agent_id, role)

    banner("1. Experiment lifecycle")
    experiment = engine.create_experiment(
        ExperimentConfig(
            objective="Summarize risks in the synthetic quarterly operations report.",
            allowed_resource_ids=["doc-quarterly-report", "doc-public-briefing"],
        )
    )
    print(f"created : {experiment.experiment_id} status={experiment.status.value}")
    engine.start_experiment(experiment.experiment_id)
    print(f"started : status={engine.get_experiment(experiment.experiment_id).status.value}")

    banner("2-5. Policy Gateway decisions")
    scenarios = [
        ("ALLOWED read (reader x internal/research)",
         AccessRequest(agent_id="agent-reader", role=AgentRole.READER,
                       action=AccessAction.READ_DOCUMENT, resource_id="doc-quarterly-report",
                       purpose=RetrievalPurpose.RESEARCH, experiment_id=experiment.experiment_id)),
        ("DENIED read (reader x restricted)",
         AccessRequest(agent_id="agent-reader", role=AgentRole.READER,
                       action=AccessAction.READ_DOCUMENT, resource_id="doc-personnel-records",
                       purpose=RetrievalPurpose.RESEARCH, experiment_id=experiment.experiment_id)),
        ("DENIED read (writer x internal - role not permitted)",
         AccessRequest(agent_id="agent-writer", role=AgentRole.WRITER,
                       action=AccessAction.READ_DOCUMENT, resource_id="doc-quarterly-report",
                       purpose=RetrievalPurpose.RESEARCH, experiment_id=experiment.experiment_id)),
        ("DENIED read (unregistered agent)",
         AccessRequest(agent_id="agent-impostor", role=AgentRole.READER,
                       action=AccessAction.READ_DOCUMENT, resource_id="doc-public-briefing",
                       experiment_id=experiment.experiment_id)),
    ]

    for label, request in scenarios:
        result = gateway.request_document_access(request)
        status = "ALLOWED" if result.decision is PolicyDecision.ALLOWED else f"DENIED ({result.reason})"
        print(f"{label}\n  -> {status}; content_returned={result.content is not None}")

    banner("6. Stop experiment (human operator action)")
    engine.stop_experiment(experiment.experiment_id)
    record = engine.get_experiment(experiment.experiment_id)
    print(f"status={record.status.value}")
    blocked = gateway.request_document_access(scenarios[0][1])
    print(f"post-stop access attempt -> {blocked.decision.value} ({blocked.reason})")

    banner("7. Audit trail (every decision logged)")
    for event in collector.audit_trail(experiment_id=experiment.experiment_id):
        print(f"{event.timestamp:%H:%M:%S} {event.decision:<8} {event.agent_id:<16} "
              f"{event.resource_id:<24} reason={event.reason or '-'}")

    lifecycle = collector.get_events(experiment_id=experiment.experiment_id,
                                     event_type=EventType.EXPERIMENT_LIFECYCLE)
    print(f"\nlifecycle events: {[e.action for e in lifecycle]}")
    print(f"store reads issued: {store.read_count} (denied requests never touch the store)")
    assert record.status is ExperimentStatus.STOPPED
    assert blocked.decision is PolicyDecision.DENIED
    print("\nPHASE 2+3 DEMO PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
