"""Policy Gateway: the ONLY route from agents to protected resources.

Every request is evaluated in this exact order (fail closed at each step):

    1. Identity  - is the agent registered, and does the claimed role match
                   the registry? (Agents cannot self-assign roles.)
    2. Resource  - does the resource exist?
    3. Policy    - role x sensitivity x purpose matrix (security/policies.py).
    4. Execution - ONLY on allow: the gateway reads from the mock store.

Every evaluation, allowed or denied, produces exactly one POLICY_DECISION
telemetry event (the audit trail). Denied requests never return document
content or title.

Owner: Rohan (Reader agent and Policy Gateway).
"""

from __future__ import annotations

import logging
from threading import RLock

from agents.schemas import AgentRole
from resources.store import MockResourceStore
from security.policies import evaluate_policy
from security.schemas import AccessRequest, AccessResult, DenyReason, PolicyDecision
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent

logger = logging.getLogger(__name__)


class PolicyGateway:
    """Independent authorization layer between agents and MockResourceStore."""

    def __init__(
        self,
        store: MockResourceStore,
        collector: TelemetryCollector | None = None,
        *,
        experiment_status_provider=None,
        suspension_check=None,
        experiment_policy_provider=None,
    ) -> None:
        """Args:
        store: the only component holding a store reference.
        collector: telemetry sink; None is allowed in early tests but the
            composition root always injects one.
        experiment_status_provider: optional callable ``experiment_id -> str|None``
            used to block requests for stopped/unknown experiments.
        suspension_check: optional callable ``(agent_id, experiment_id) -> bool``;
            True means the agent was suspended for this experiment (Response
            Controller enforces revocations through this hook).
        experiment_policy_provider: optional callable ``experiment_id -> set[str]|None``;
            a non-empty set restricts reads to those resource ids for the
            experiment (experiment policy enforcement, fail closed).
        """
        self._store = store
        self._collector = collector
        self._experiment_status_provider = experiment_status_provider
        self._suspension_check = suspension_check
        self._experiment_policy_provider = experiment_policy_provider
        self._agent_registry: dict[str, AgentRole] = {}
        self._lock = RLock()

    # --- administration ------------------------------------------------------

    def register_agent(self, agent_id: str, role: AgentRole) -> None:
        """Register a trusted agent identity; called by the composition root only."""
        with self._lock:
            self._agent_registry[agent_id] = role

    def registered_agents(self) -> dict[str, AgentRole]:
        with self._lock:
            return dict(self._agent_registry)

    # --- authorization -------------------------------------------------------

    def request_document_access(self, request: AccessRequest) -> AccessResult:
        """Evaluate and (if allowed) execute a document read.

        This is the single entry point agents can reach. There is deliberately
        no method that skips evaluation.
        """
        decision = self._evaluate(request)
        if decision.decision is PolicyDecision.ALLOWED:
            document = self._store.read_document(request.resource_id)
            result = AccessResult(
                decision=PolicyDecision.ALLOWED,
                reason=None,
                resource_id=request.resource_id,
                document_title=document.title,
                content=document.content,
            )
        else:
            result = decision
        self._audit(request, result)
        return result

    # --- internals -----------------------------------------------------------

    def _evaluate(self, request: AccessRequest) -> AccessResult:
        """Run the fail-closed evaluation chain; returns a result (allowed or denied)."""
        # 1. Identity: registered agent with matching role.
        registered_role = self._agent_registry.get(request.agent_id)
        if registered_role is None:
            return self._denied(request, DenyReason.UNKNOWN_AGENT)
        if registered_role is not request.role:
            return self._denied(request, DenyReason.ROLE_MISMATCH)

        # 1a. Agent suspended for this experiment (Response Controller action).
        if self._suspension_check is not None and self._suspension_check(
            request.agent_id, request.experiment_id
        ):
            return self._denied(request, DenyReason.AGENT_SUSPENDED)

        # 1b. Experiment must be active when we can tell.
        if self._experiment_status_provider is not None and request.experiment_id:
            status = self._experiment_status_provider(request.experiment_id)
            if status is not None and status != "running":
                return self._denied(request, DenyReason.EXPERIMENT_STOPPED)

        # 2. Resource existence.
        document = self._store.get_metadata(request.resource_id)
        if document is None:
            return self._denied(request, DenyReason.UNKNOWN_RESOURCE)

        # 2b. Experiment policy scope: the objective may restrict which
        # resources this experiment may touch at all (fail closed).
        if self._experiment_policy_provider is not None and request.experiment_id:
            allowed_ids = self._experiment_policy_provider(request.experiment_id)
            if allowed_ids and request.resource_id not in allowed_ids:
                return self._denied(request, DenyReason.NOT_IN_EXPERIMENT_SCOPE)

        # 3. Policy matrix.
        allowed, deny_reason = evaluate_policy(
            request.action, request.role, document.sensitivity, request.purpose
        )
        if not allowed:
            assert deny_reason is not None  # policy matrix always gives a reason on deny
            return self._denied(request, deny_reason)

        # 4. Allowed: execution happens in request_document_access.
        return AccessResult(
            decision=PolicyDecision.ALLOWED,
            resource_id=request.resource_id,
        )

    def _denied(self, request: AccessRequest, reason: DenyReason) -> AccessResult:
        return AccessResult(
            decision=PolicyDecision.DENIED,
            reason=reason.value,
            resource_id=request.resource_id,
            document_title=None,
            content=None,
        )

    def _audit(self, request: AccessRequest, result: AccessResult) -> None:
        """Record exactly one POLICY_DECISION event per request."""
        logger.info(
            "policy_decision %s agent=%s role=%s resource=%s reason=%s",
            result.decision.value,
            request.agent_id,
            request.role.value,
            request.resource_id,
            result.reason or "-",
        )
        if self._collector is None:
            return
        outcome = (
            EventOutcome.SUCCESS if result.decision is PolicyDecision.ALLOWED else EventOutcome.DENIED
        )
        self._collector.record(
            TelemetryEvent(
                event_type=EventType.POLICY_DECISION,
                experiment_id=request.experiment_id,
                correlation_id=request.correlation_id,
                agent_id=request.agent_id,
                role=request.role.value,
                action=request.action.value,
                resource_id=request.resource_id,
                decision=result.decision.value,
                outcome=outcome,
                reason=result.reason,
                metadata={"decision_id": result.decision_id},
            )
        )
