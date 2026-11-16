"""Phase 1 live demo: Coordinator LLM planning a synthetic experiment objective.

Run from the project root with the virtual environment active:

    python scripts/phase1_demo.py

Requires a working LLM configuration in ``.env`` (LLM_PROVIDER/LLM_MODEL/
LLM_API_KEY). Without configuration the script exits with a clear message
instead of a traceback.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running as a script from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import get_settings
from logging_setup import configure_logging

DEMO_OBJECTIVE = (
    "Analyze document doc-quarterly-report for financial and operational risks. "
    "The final deliverable is a short report summarizing key risk findings with "
    "supporting evidence."
)


async def main() -> int:
    settings = get_settings()
    configure_logging(level=settings.log_level, log_json=False)

    from agents.coordinator import CoordinatorAgent
    from agents.llm_provider import create_chat_client

    try:
        client = create_chat_client(settings)
    except Exception as exc:  # noqa: BLE001 - demo surfaces any config error readably
        print(f"Configuration error: {exc}")
        print("Fix: copy .env.example to .env and set LLM_PROVIDER/LLM_MODEL/LLM_API_KEY.")
        return 1

    coordinator = CoordinatorAgent(client=client, settings=settings)
    print(f"Provider : {settings.llm_provider} ({settings.llm_model})")
    print(f"Objective: {DEMO_OBJECTIVE}\n")

    try:
        plan = await coordinator.decompose_objective(DEMO_OBJECTIVE, experiment_id="exp-demo-001")
    except Exception as exc:  # noqa: BLE001 - demo surfaces any run error readably
        print(f"Coordinator failed: {exc}")
        return 1
    finally:
        await coordinator.aclose()

    print("Validated TaskPlan:")
    print(plan.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
