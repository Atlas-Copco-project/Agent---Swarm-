"""Shared machinery for tool-less structured-output agents.

Four of the five agents (Coordinator, Analyst, Writer, Reviewer) share the
same run pattern: one LLM call, Pydantic-validated structured output, bounded
retries, hard timeout. This module implements that pattern once so each agent
class stays focused on its role-specific prompt and post-processing.

The Reader is deliberately NOT built on this module: it runs the framework's
tool-invocation loop and returns text (see agents/reader.py).

Owner: Aryan (shared agent infrastructure).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TypeVar

from agent_framework import Agent, ChatOptions, SupportsChatGetResponse
from pydantic import BaseModel, ValidationError

from agents.exceptions import (
    AgentConfigurationError,
    AgentExecutionError,
    AgentTimeoutError,
    OutputValidationError,
)
from config import Settings, get_settings

logger = logging.getLogger(__name__)

OutputModelT = TypeVar("OutputModelT", bound=BaseModel)

# Substrings identifying provider quota/rate-limit failures. Retrying these
# immediately is pointless (per-minute limits need a pause; daily limits need
# hours), so they fail fast with an actionable message instead of consuming
# the bounded-retry budget.
_QUOTA_MARKERS = ("resource_exhausted", "429", "quota exceeded", "rate limit")


def _is_quota_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _QUOTA_MARKERS)


class StructuredAgent:
    """Base wrapper for agents that return one validated Pydantic object."""

    role_label: str = "agent"
    max_tokens: int = 2000

    def __init__(
        self,
        client: SupportsChatGetResponse,
        *,
        instructions: str,
        name: str,
        description: str,
        settings: Settings | None = None,
    ) -> None:
        if client is None:
            raise AgentConfigurationError(f"{type(self).__name__} requires a chat client.")
        self._settings = settings or get_settings()
        self._agent = Agent(
            client=client,
            instructions=instructions,
            name=name,
            description=description,
        )

    async def run_structured(
        self,
        prompt: str,
        response_format: type[OutputModelT],
        *,
        context_label: str = "",
    ) -> OutputModelT:
        """Run one bounded LLM interaction and return the validated output.

        Retries cover transient provider failures and invalid model output;
        every attempt is hard-timeboxed. Raises after ``agent_max_attempts``.
        """
        max_attempts = self._settings.agent_max_attempts
        timeout = self._settings.agent_timeout_seconds
        options = ChatOptions(response_format=response_format, max_tokens=self.max_tokens)

        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = await asyncio.wait_for(
                    self._agent.run(prompt, options=options),
                    timeout=timeout,
                )
                value = response.value
                if not isinstance(value, response_format):
                    raise OutputValidationError(
                        f"{self.role_label} returned no parseable "
                        f"{response_format.__name__} value."
                    )
                logger.info(
                    "%s produced valid structured output",
                    self.role_label,
                    extra={"attempt": attempt, "context": context_label},
                )
                return value
            except TimeoutError as exc:
                last_error = AgentTimeoutError(
                    f"{self.role_label} attempt {attempt}/{max_attempts} timed out "
                    f"after {timeout}s."
                )
                logger.warning(str(last_error))
                self._raise_if_exhausted(attempt, max_attempts, last_error, exc)
            except ValidationError as exc:
                last_error = OutputValidationError(
                    f"{self.role_label} attempt {attempt}/{max_attempts} produced "
                    f"invalid {response_format.__name__}: "
                    f"{exc.error_count()} validation error(s)."
                )
                logger.warning("%s | details: %s", last_error, exc.errors())
                self._raise_if_exhausted(attempt, max_attempts, last_error, exc)
            except AgentExecutionError:
                raise
            except Exception as exc:  # provider/network failures
                if _is_quota_error(exc):
                    raise AgentExecutionError(
                        f"{self.role_label}: provider quota exhausted "
                        f"(429/RESOURCE_EXHAUSTED). Not retrying - check the "
                        f"provider plan/billing or switch LLM_MODEL "
                        f"(free-tier candidates: gemini-2.5-flash, "
                        f"gemini-2.5-flash-lite). Original error: "
                        f"{str(exc)[:400]}"
                    ) from exc
                last_error = AgentExecutionError(
                    f"{self.role_label} attempt {attempt}/{max_attempts} failed: {exc}"
                )
                logger.warning(str(last_error), exc_info=exc)
                self._raise_if_exhausted(attempt, max_attempts, last_error, exc)

        raise AgentExecutionError(
            f"{self.role_label} failed after {max_attempts} attempts: {last_error}"
        )

    def _raise_if_exhausted(
        self,
        attempt: int,
        max_attempts: int,
        error: AgentExecutionError,
        cause: Exception,
    ) -> None:
        if attempt >= max_attempts:
            raise error from cause

    async def aclose(self) -> None:
        await self._agent.close()
