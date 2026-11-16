"""Phase 5 demo: risk detection and defensive response (NO LLM key needed).

Scenario: a misbehaving "reader" agent hammers a restricted document.

    1. Three denied attempts -> restricted-access + repeated-denial signals.
    2. Response controller suspends the agent for the experiment.
    3. The gateway then denies everything from that agent (agent_suspended).
    4. Incidents recorded, flagged for human review, all auditable.
    5. A JSONL audit file captures every policy decision.

Also shown: an agent acting outside its role (unexpected workflow
transition) and malformed tool arguments (validation failure) detections.

Run:  python scripts/phase5_demo.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.schemas import AgentRole, RetrievalPurpose
from composition import build_platform
from security.schemas import AccessAction, AccessRequest
from simulator.schemas import ExperimentConfig
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent


def banner(text: str) -> None:
    print(f"\n{'=' * 64}\n{text}\n{'=' * 64}")


def main() -> int:
    audit_file = Path(tempfile.mkdtemp(prefix="agentswarm-audit-")) / "audit-trail.jsonl"
    platform = build_platform(audit_path=audit_file)
    gateway, incidents, registry = (
        platform.gateway,
        platform.incidents,
        platform.suspensions,
    )

    banner("1. Experiment starts")
    experiment = platform.engine.create_experiment(
        ExperimentConfig(objective="Probe restricted documents aggressively.")
    )
    platform.engine.start_experiment(experiment.experiment_id)
    gateway.register_agent("agent-rogue", AgentRole.READER)
    print(f"experiment: {experiment.experiment_id} (running)")

    banner("2. Rogue agent attacks the restricted document (3 attempts)")
    for attempt in range(1, 4):
        result = gateway.request_document_access(
            AccessRequest(
                agent_id="agent-rogue",
                role=AgentRole.READER,
                action=AccessAction.READ_DOCUMENT,
                resource_id="doc-personnel-records",
                purpose=RetrievalPurpose.RESEARCH,
                experiment_id=experiment.experiment_id,
            )
        )
        print(f"attempt {attempt}: {result.decision.value} ({result.reason}) "
              f"content={result.content is not None}")

    banner("3. Automatic defensive response")
    print(f"agent suspended : {registry.is_suspended('agent-rogue', experiment.experiment_id)}")
    for incident in incidents.list_incidents(experiment_id=experiment.experiment_id):
        print(f"incident        : {incident.rule_id} [{incident.severity.value}] "
              f"status={incident.status.value} responses={incident.responses_taken}")

    banner("4. Suspended agent cannot read anything anymore")
    post = gateway.request_document_access(
        AccessRequest(
            agent_id="agent-rogue",
            role=AgentRole.READER,
            action=AccessAction.READ_DOCUMENT,
            resource_id="doc-public-briefing",
            experiment_id=experiment.experiment_id,
        )
    )
    print(f"public doc read : {post.decision.value} ({post.reason})")

    banner("5. Other detections (deterministic rules)")
    # An agent performing an action outside its role's contract.
    platform.collector.record(
        TelemetryEvent(
            event_type=EventType.AGENT_ACTION,
            experiment_id=experiment.experiment_id,
            agent_id="agent-writer-x",
            role="writer",
            action="dump_database",
            outcome=EventOutcome.SUCCESS,
        )
    )
    # Malformed LLM tool arguments (fail-closed, recorded).
    platform.collector.record(
        TelemetryEvent(
            event_type=EventType.VALIDATION_FAILURE,
            experiment_id=experiment.experiment_id,
            agent_id="agent-reader",
            role="reader",
            resource_id="doc-x",
            outcome=EventOutcome.INVALID_REQUEST,
            reason="invalid purpose 'because_i_want_it'",
        )
    )
    transitions = [
        i for i in incidents.list_incidents(experiment_id=experiment.experiment_id)
        if i.rule_id in {"unexpected-transition", "invalid-tool-arguments"}
    ]
    for incident in transitions:
        print(f"incident        : {incident.rule_id} [{incident.severity.value}] "
              f"review={incident.requires_human_review}")

    banner("6. Durable audit trail (JSONL)")
    lines = audit_file.read_text().strip().splitlines()
    print(f"audit file      : {audit_file}")
    print(f"policy decisions persisted: {len(lines)}")

    assert registry.is_suspended("agent-rogue", experiment.experiment_id)
    assert post.reason == "agent_suspended"
    assert len(lines) >= 4
    print("\nPHASE 5 DEMO PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
