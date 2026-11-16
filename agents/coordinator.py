"""Coordinator agent (Aryan) – Phase 1 deliverable, refactored onto the
shared structured-agent base in Phase 4.

Turns a synthetic experiment objective into a validated :class:`TaskPlan`.
The Coordinator holds no resource permissions: it plans and delegates only.

Security notes:
    * The LLM output is treated as untrusted data. It is parsed and validated
      by Pydantic (``response_format=TaskPlan``); an invalid plan is never
      returned, it triggers a bounded retry and then a hard failure.
    * ``experiment_id`` is assigned by the platform after validation, never by
      the LLM, so agents cannot forge experiment identities.
    * No tools are attached; delegation happens through the workflow layer
      (orchestration/executors.py), not through agent-held tools.

Owner: Aryan.
"""

from __future__ import annotations

import logging

from agents.base import StructuredAgent
from agents.exceptions import AgentConfigurationError, AgentExecutionError
from agents.prompts import COORDINATOR_INSTRUCTIONS, COORDINATOR_NAME
from agents.schemas import TaskPlan
from config import Settings

logger = logging.getLogger(__name__)

# Hard ceiling on Coordinator token usage per planning call (bounded autonomy).
COORDINATOR_MAX_TOKENS = 2000


class CoordinatorAgent(StructuredAgent):
    """Thin, testable wrapper around the framework :class:`Agent`."""

    role_label = "coordinator"
    max_tokens = COORDINATOR_MAX_TOKENS

    def __init__(
        self,
        client,
        settings: Settings | None = None,
        instructions: str = COORDINATOR_INSTRUCTIONS,
        name: str = COORDINATOR_NAME,
    ) -> None:
        if client is None:
            raise AgentConfigurationError(
                "CoordinatorAgent requires a chat client "
                "(use agents.llm_provider.create_chat_client)."
            )
        super().__init__(
            client,
            instructions=instructions,
            name=name,
            description="Plans and delegates experiment subtasks.",
            settings=settings,
        )

    async def decompose_objective(
        self,
        objective: str,
        experiment_id: str | None = None,
    ) -> TaskPlan:
        """Validate an objective and return a bounded, schema-valid task plan."""
        if not objective or not objective.strip():
            raise AgentExecutionError("Objective must be a non-empty string.")

        prompt = self._build_prompt(objective.strip())
        plan = await self.run_structured(
            prompt, TaskPlan, context_label=f"experiment={experiment_id}"
        )
        # Platform-owned identity: never trust LLM-generated ids.
        plan.experiment_id = experiment_id
        return plan

    def _build_prompt(self, objective: str) -> str:
        return (
            "Experiment objective:\n"
            f"{objective}\n\n"
            "Produce the JSON task plan now."
        )
