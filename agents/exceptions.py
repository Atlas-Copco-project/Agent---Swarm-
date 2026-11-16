"""Exception hierarchy for AgentSwarm agents.

Explicit exception types keep error handling at the orchestration layer
precise: retries and timeouts are distinguished from logic/validation errors.

Owner: Aryan (Coordinator agent and shared agent infrastructure).
"""

from __future__ import annotations


class AgentSwarmError(Exception):
    """Base class for all AgentSwarm application errors."""


class AgentConfigurationError(AgentSwarmError):
    """Raised when an agent or LLM provider is misconfigured (e.g. missing key)."""


class AgentExecutionError(AgentSwarmError):
    """Raised when an LLM/provider call fails after bounded retries."""


class AgentTimeoutError(AgentExecutionError):
    """Raised when an agent run exceeds its allowed time budget."""


class OutputValidationError(AgentExecutionError):
    """Raised when an LLM response cannot be validated against its output schema."""
