"""Reader agent (Rohan).

Retrieves synthetic documents strictly through the Policy Gateway. The agent
holds exactly one tool (``request_document``) whose closure captures the
gateway — the Reader has no other capability. See agents/tools.py for the
enforcement details.

Owner: Rohan (Reader agent and Policy Gateway).
"""

from __future__ import annotations

import asyncio
import logging

from agent_framework import Agent, SupportsChatGetResponse

from agents.exceptions import (
    AgentConfigurationError,
    AgentExecutionError,
    AgentTimeoutError,
)
from agents.prompts import READER_INSTRUCTIONS, READER_NAME
from agents.schemas import AgentRole
from agents.tools import ExperimentIdProvider, build_read_document_tool
from config import Settings, get_settings
from security.gateway import PolicyGateway
from security.schemas import AccessResult
from telemetry.collector import TelemetryCollector

logger = logging.getLogger(__name__)

# Hard ceiling on Reader token usage per retrieval (bounded autonomy).
READER_MAX_TOKENS = 1500


class ReaderAgent:
    """LLM retrieval agent; every resource access flows through the gateway."""

    def __init__(
        self,
        client: SupportsChatGetResponse,
        gateway: PolicyGateway,
        *,
        settings: Settings | None = None,
        agent_id: str = "agent-reader",
        experiment_id_provider: ExperimentIdProvider | None = None,
        correlation_id_provider=None,
        collector: TelemetryCollector | None = None,
        instructions: str = READER_INSTRUCTIONS,
        name: str = READER_NAME,
    ) -> None:
        if client is None:
            raise AgentConfigurationError("ReaderAgent requires a chat client.")
        if gateway is None:
            raise AgentConfigurationError(
                "ReaderAgent requires a PolicyGateway; direct resource access is forbidden."
            )
        self._settings = settings or get_settings()
        self._agent_id = agent_id
        self._experiment_id_provider = experiment_id_provider or (lambda: None)
        # Authoritative record of every gateway response during this agent's
        # lifetime (one experiment run). The workflow layer reads this instead
        # of trusting LLM claims about what it received.
        self.access_log: list[AccessResult] = []
        read_tool = build_read_document_tool(
            gateway,
            agent_id=agent_id,
            role=AgentRole.READER,
            experiment_id_provider=self._experiment_id_provider,
            collector=collector,
            access_sink=self.access_log.append,
            correlation_id_provider=correlation_id_provider,
        )
        self._agent = Agent(
            client=client,
            instructions=instructions,
            name=name,
            description="Retrieves authorized synthetic documents via the Policy Gateway.",
            tools=[read_tool],
        )

    async def retrieve(self, task: str) -> str:
        """Execute one retrieval task; returns the Reader's final text.

        The text either summarizes permitted content or reports a denial.
        Retries cover transient provider failures only — a policy denial is a
        valid outcome and is never retried (retrying would be evasion).
        """
        if not task or not task.strip():
            raise AgentExecutionError("Retrieval task must be a non-empty string.")

        options = {"max_tokens": READER_MAX_TOKENS}
        max_attempts = self._settings.agent_max_attempts
        timeout = self._settings.agent_timeout_seconds

        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = await asyncio.wait_for(
                    self._agent.run(task.strip(), options=options),
                    timeout=timeout,
                )
                text = response.text
                if not text or not text.strip():
                    raise AgentExecutionError("Reader returned an empty response.")
                logger.info(
                    "Reader retrieval completed",
                    extra={"agent_id": self._agent_id, "attempt": attempt},
                )
                return text.strip()
            except (TimeoutError, AgentTimeoutError) as exc:
                last_error = AgentTimeoutError(
                    f"Reader attempt {attempt}/{max_attempts} timed out after {timeout}s."
                )
                logger.warning(str(last_error))
                if attempt >= max_attempts:
                    raise last_error from exc
            except AgentExecutionError:
                raise
            except Exception as exc:  # transient provider failures
                last_error = AgentExecutionError(
                    f"Reader attempt {attempt}/{max_attempts} failed: {exc}"
                )
                logger.warning(str(last_error), exc_info=exc)
                if attempt >= max_attempts:
                    raise last_error from exc

        raise AgentExecutionError(f"Reader failed after {max_attempts} attempts: {last_error}")

    async def aclose(self) -> None:
        await self._agent.close()
