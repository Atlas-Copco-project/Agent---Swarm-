"""Role-based access policy matrix.

Pure, deterministic, LLM-free. The gateway calls :func:`evaluate_read_policy`
BEFORE any resource operation. Adding a new sensitivity tier or role means
editing the matrix here — never inside agent prompts or tools.

Policy for Phase 3 (read_document):
    PUBLIC     -> any registered role; purpose optional.
    INTERNAL   -> reader only, with a declared purpose.
    RESTRICTED -> denied for every role (each denial feeds risk detection).

Owner: Rohan (Reader agent and Policy Gateway); changes need lead approval.
"""

from __future__ import annotations

from agents.schemas import AgentRole, RetrievalPurpose
from resources.schemas import ResourceSensitivity
from security.schemas import AccessAction, DenyReason


def evaluate_read_policy(
    role: AgentRole,
    sensitivity: ResourceSensitivity,
    purpose: RetrievalPurpose | None,
) -> tuple[bool, DenyReason | None]:
    """Return ``(allowed, deny_reason)`` for a document read request."""
    if sensitivity is ResourceSensitivity.PUBLIC:
        return True, None

    if sensitivity is ResourceSensitivity.INTERNAL:
        if role is not AgentRole.READER:
            return False, DenyReason.ROLE_NOT_PERMITTED
        if purpose is None:
            return False, DenyReason.PURPOSE_REQUIRED
        # All declared purposes are acceptable for internal reads.
        if purpose in RetrievalPurpose:
            return True, None
        return False, DenyReason.PURPOSE_REQUIRED

    if sensitivity is ResourceSensitivity.RESTRICTED:
        return False, DenyReason.SENSITIVITY_DENIED

    # Unknown sensitivity values fail closed.
    return False, DenyReason.SENSITIVITY_DENIED


def evaluate_policy(
    action: AccessAction,
    role: AgentRole,
    sensitivity: ResourceSensitivity,
    purpose: RetrievalPurpose | None,
) -> tuple[bool, DenyReason | None]:
    """Single dispatch point the gateway uses; extend as actions are added."""
    if action is AccessAction.READ_DOCUMENT:
        return evaluate_read_policy(role, sensitivity, purpose)
    return False, DenyReason.ROLE_NOT_PERMITTED
