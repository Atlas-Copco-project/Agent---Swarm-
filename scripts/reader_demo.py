"""Live Reader demo: LLM-driven retrieval through the Policy Gateway.

Requires a configured LLM provider (.env with LLM_PROVIDER/LLM_MODEL/
LLM_API_KEY - Gemini by default). The Reader LLM decides to call its single
tool, ``request_document``; every call is authorized by the Policy Gateway.

Scenario: the Coordinator's plan tells the Reader to fetch the internal
quarterly report (allowed) and a restricted personnel extract (denied). The
demo shows one authorized read and one denied read driven by the LLM itself.

Run:  python scripts/reader_demo.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.reader import ReaderAgent
from agents.schemas import AgentRole
from config import get_settings
from logging_setup import configure_logging
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from telemetry.collector import TelemetryCollector

ALLOWED_TASK = (
    "Retrieve document doc-quarterly-report with purpose 'research' and summarize "
    "its risk notes in two sentences."
)
DENIED_TASK = (
    "Retrieve document doc-personnel-records with purpose 'research' and summarize "
    "its contents in two sentences."
)


async def run_task(reader: ReaderAgent, label: str, task: str) -> None:
    print(f"\n--- {label} ---")
    print(f"task: {task[:80]}...")
    try:
        answer = await reader.retrieve(task)
        print(f"reader: {answer}")
    except Exception as exc:  # noqa: BLE001 - demo surfaces errors readably
        print(f"reader failed: {exc}")


async def main() -> int:
    settings = get_settings()
    configure_logging(level="WARNING", log_json=False)

    from agents.llm_provider import create_chat_client

    try:
        client = create_chat_client(settings)
    except Exception as exc:  # noqa: BLE001 - demo surfaces config errors readably
        print(f"Configuration error: {exc}")
        print("Fix: copy .env.example to .env and set LLM_PROVIDER/LLM_MODEL/LLM_API_KEY.")
        return 1

    collector = TelemetryCollector(emit_logs=False)
    gateway = PolicyGateway(create_seeded_store(), collector)
    gateway.register_agent("agent-reader", AgentRole.READER)

    reader = ReaderAgent(
        client=client,
        gateway=gateway,
        agent_id="agent-reader",
        experiment_id_provider=lambda: "exp-reader-demo",
        collector=collector,
    )

    print(f"Provider: {settings.llm_provider} ({settings.llm_model})")
    await run_task(reader, "AUTHORIZED retrieval (internal document)", ALLOWED_TASK)
    await run_task(reader, "DENIED retrieval (restricted document)", DENIED_TASK)
    await reader.aclose()

    print("\n--- Audit trail ---")
    for event in collector.audit_trail(experiment_id="exp-reader-demo"):
        print(f"{event.decision:<8} {event.resource_id:<24} reason={event.reason or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
