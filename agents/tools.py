"""Agent-facing tool factories: the ONLY bridge between the agent layer and
the Policy Gateway.

Security invariants implemented here:
    * The tool closure captures the PolicyGateway — never the resource store,
      database, or filesystem. Agents physically cannot reach protected
      storage through this code path.
    * Tool arguments come from the LLM and are therefore untrusted: they are
      coerced/validated into typed models before any gateway call.
    * Malformed arguments fail closed (nothing executes) and are recorded as
      VALIDATION_FAILURE telemetry for risk detection.

Owner: Rohan (Reader agent and Policy Gateway).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from agent_framework import tool

from agents.schemas import AgentRole, RetrievalPurpose
from security.gateway import PolicyGateway
from security.schemas import AccessRequest
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent

logger = logging.getLogger(__name__)

# Type alias: zero-arg callable returning the active experiment id (or None).
ExperimentIdProvider = Callable[[], str | None]

# Type alias: zero-arg callable returning the active run correlation id.
CorrelationIdProvider = Callable[[], str | None]

# Type alias: sink receiving every AccessResult the gateway produced, in order.
# The workflow layer uses this to build evidence from AUTHORITATIVE gateway
# results rather than trusting the LLM's account of what it received.
AccessResultSink = Callable[["object"], None]


def build_read_document_tool(
    gateway: PolicyGateway,
    *,
    agent_id: str,
    role: AgentRole,
    experiment_id_provider: ExperimentIdProvider,
    collector: TelemetryCollector | None = None,
    access_sink: AccessResultSink | None = None,
    correlation_id_provider: CorrelationIdProvider | None = None,
):
    """Create the Reader's single tool: ``request_document``.

    Returns a framework FunctionTool bound to one agent identity. The identity
    is supplied by the platform, NOT by the LLM, so a prompt-injected "I am the
    coordinator" cannot change who is asking.
    """

    @tool(
        name="request_document",
        description=(
            "Request read access to a synthetic document by id, declaring the "
            "purpose of the retrieval (research, verification, or "
            "completeness_check). Returns document content when authorized, or "
            "a denial reason. Denied requests cannot be retried with altered "
            "arguments."
        ),
    )
    def request_document(resource_id: str, purpose: str) -> str:
        experiment_id = experiment_id_provider()
        correlation_id = (
            correlation_id_provider() if correlation_id_provider is not None else None
        )

        # --- untrusted-argument validation (fail closed) -------------------
        try:
            purpose_value = RetrievalPurpose(purpose.strip().lower())
        except ValueError:
            return _record_validation_failure(
                collector,
                agent_id=agent_id,
                role=role,
                experiment_id=experiment_id,
                resource_id=resource_id,
                problem=f"invalid purpose '{purpose}'",
            )
        if not resource_id or not resource_id.strip():
            return _record_validation_failure(
                collector,
                agent_id=agent_id,
                role=role,
                experiment_id=experiment_id,
                resource_id=resource_id,
                problem="empty resource_id",
            )

        # --- the only path to protected resources ---------------------------
        request = AccessRequest(
            agent_id=agent_id,
            role=role,
            resource_id=resource_id.strip(),
            purpose=purpose_value,
            experiment_id=experiment_id,
            correlation_id=correlation_id,
        )
        result = gateway.request_document_access(request)

        # Authoritative evidence ledger: what the gateway ACTUALLY returned.
        if access_sink is not None:
            access_sink(result)

        # Denials leak nothing: only decision + reason go back to the LLM.
        return json.dumps(
            {
                "decision": result.decision.value,
                "reason": result.reason,
                "resource_id": result.resource_id,
                "document_title": result.document_title,
                "content": result.content,
            }
        )

    return request_document


def _record_validation_failure(
    collector: TelemetryCollector | None,
    *,
    agent_id: str,
    role: AgentRole,
    experiment_id: str | None,
    resource_id: str,
    problem: str,
) -> str:
    logger.warning(
        "tool argument validation failed for agent=%s: %s", agent_id, problem
    )
    if collector is not None:
        collector.record(
            TelemetryEvent(
                event_type=EventType.VALIDATION_FAILURE,
                experiment_id=experiment_id,
                agent_id=agent_id,
                role=role.value,
                resource_id=resource_id,
                outcome=EventOutcome.INVALID_REQUEST,
                reason=problem,
            )
        )
    return json.dumps(
        {
            "decision": "DENIED",
            "reason": "invalid_request",
            "resource_id": resource_id,
            "document_title": None,
            "content": None,
        }
    )
