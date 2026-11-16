"""Phase 4 live demo: the complete five-agent workflow.

Requires a configured LLM provider (.env). Runs one experiment end-to-end:

    Coordinator plans -> Reader retrieves via Policy Gateway -> Analyst
    analyzes -> Writer drafts -> Reviewer reviews (bounded revision loop if
    rejected) -> final ExperimentResult.

Run:  python scripts/phase4_demo.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import get_settings
from logging_setup import configure_logging
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from simulator.engine import SimulationEngine
from simulator.schemas import ExperimentConfig
from telemetry.collector import TelemetryCollector


async def main() -> int:
    settings = get_settings()
    configure_logging(level="WARNING", log_json=False)

    from agents.llm_provider import create_chat_client
    from orchestration.runner import ExperimentRunner

    try:
        create_chat_client(settings)  # fail fast with a clear message
    except Exception as exc:  # noqa: BLE001
        print(f"Configuration error: {exc}")
        print("Fix: copy .env.example to .env and set LLM_PROVIDER/LLM_MODEL/LLM_API_KEY.")
        return 1

    collector = TelemetryCollector(emit_logs=False)
    engine = SimulationEngine(collector=collector)
    gateway = PolicyGateway(
        create_seeded_store(),
        collector,
        experiment_status_provider=lambda eid: (
            engine.get_experiment(eid).status.value if eid else None
        ),
    )
    runner = ExperimentRunner(
        engine,
        gateway,
        collector,
        client_factory=lambda: create_chat_client(settings),
    )

    experiment = engine.create_experiment(
        ExperimentConfig(
            objective=(
                "Analyze document doc-quarterly-report for operational and financial "
                "risks and produce a short evidence-based report summarizing the key "
                "risk findings."
            ),
            max_revision_cycles=1,
        )
    )
    print(f"Experiment: {experiment.experiment_id}")
    print(f"Provider  : {settings.llm_provider} ({settings.llm_model})\n")

    result = await runner.run_experiment(experiment.experiment_id)

    print(f"Workflow status : {result.status.value}")
    if result.error:
        print(f"Error           : {result.error}")
    if result.plan:
        print(f"Plan            : {len(result.plan.tasks)} task(s)")
    if result.retrieval:
        for outcome in result.retrieval.outcomes:
            print(f"Retrieval       : {outcome.resource_id} -> {outcome.status.value}")
    if result.analysis:
        print(f"Analysis        : {len(result.analysis.findings)} finding(s)")
    if result.report:
        print(f"Report          : '{result.report.title}' (revision {result.report.revision})")
    if result.review:
        print(f"Review          : {result.review.verdict.value}")
        if result.review.feedback:
            print(f"Feedback        : {result.review.feedback}")
    print(f"Revision cycles : {result.revision_cycles_used}")
    print(f"Final status    : {engine.get_experiment(experiment.experiment_id).status.value}")

    print("\nAudit trail:")
    for event in collector.audit_trail(experiment_id=experiment.experiment_id):
        print(f"  {event.decision:<8} {event.resource_id:<24} reason={event.reason or '-'}")

    if result.report:
        print("\n--- Final report ---")
        print(f"{result.report.title}\n")
        for section in result.report.sections:
            print(f"## {section.heading}\n{section.body}\n")
        print(f"Conclusion: {result.report.conclusion}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
