"""Security tests for the Policy Gateway.

These tests verify the project's core security invariants:
    * authorized access succeeds,
    * unauthorized access is denied with no content returned,
    * every decision (allow AND deny) creates an audit event,
    * agents cannot bypass the gateway or self-assign roles,
    * stopped experiments block access.

Owner: Rohan (Reader agent and Policy Gateway); QA: Varadraj.
"""

from __future__ import annotations

import pytest

from agents.schemas import AgentRole, RetrievalPurpose
from resources.schemas import ResourceSensitivity
from security.gateway import PolicyGateway
from security.policies import evaluate_read_policy
from security.schemas import AccessAction, AccessRequest, PolicyDecision
from telemetry.collector import TelemetryCollector

RESTRICTED_MARKER = "fictional personnel extract"  # text that must NEVER leak


def build_gateway(collector: TelemetryCollector | None = None) -> PolicyGateway:
    from resources.seed import create_seeded_store

    gateway = PolicyGateway(create_seeded_store(), collector)
    gateway.register_agent("agent-reader", AgentRole.READER)
    gateway.register_agent("agent-writer", AgentRole.WRITER)
    gateway.register_agent("agent-coordinator", AgentRole.COORDINATOR)
    return gateway


def make_request(
    agent_id: str = "agent-reader",
    role: AgentRole = AgentRole.READER,
    resource_id: str = "doc-quarterly-report",
    purpose: RetrievalPurpose | None = RetrievalPurpose.RESEARCH,
    experiment_id: str | None = "exp-1",
) -> AccessRequest:
    return AccessRequest(
        agent_id=agent_id,
        role=role,
        action=AccessAction.READ_DOCUMENT,
        resource_id=resource_id,
        purpose=purpose,
        experiment_id=experiment_id,
    )


class TestAuthorizedAccess:
    def test_reader_reads_internal_document(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(make_request())
        assert result.decision is PolicyDecision.ALLOWED
        assert result.content is not None
        assert "SYNTHETIC" in result.content.upper()
        assert result.document_title is not None

    def test_reader_reads_public_document_without_purpose(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(
            make_request(resource_id="doc-public-briefing", purpose=None)
        )
        assert result.decision is PolicyDecision.ALLOWED
        assert result.content is not None


class TestDeniedAccess:
    def test_restricted_document_denied_with_no_content(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(
            make_request(resource_id="doc-personnel-records")
        )
        assert result.decision is PolicyDecision.DENIED
        assert result.content is None
        assert result.document_title is None
        assert RESTRICTED_MARKER not in (result.content or "")

    def test_denied_request_never_touches_store(self) -> None:
        from resources.seed import create_seeded_store

        store = create_seeded_store()
        gateway = PolicyGateway(store, None)
        gateway.register_agent("agent-reader", AgentRole.READER)
        gateway.request_document_access(make_request(resource_id="doc-personnel-records"))
        assert store.read_count == 0  # denial happened before execution

    def test_writer_cannot_read_internal_document(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(
            make_request(agent_id="agent-writer", role=AgentRole.WRITER)
        )
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "role_not_permitted"
        assert result.content is None

    def test_internal_read_requires_purpose(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(make_request(purpose=None))
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "purpose_required"

    def test_unknown_agent_denied(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(
            make_request(agent_id="agent-unknown", role=AgentRole.READER)
        )
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "unknown_agent"

    def test_unknown_resource_denied(self) -> None:
        gateway = build_gateway()
        result = gateway.request_document_access(make_request(resource_id="doc-totally-real-db"))
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "unknown_resource"
        assert result.content is None


class TestIdentityEnforcement:
    def test_llm_cannot_override_role(self) -> None:
        """An agent registered as reader claiming to be coordinator is denied."""
        gateway = build_gateway()
        result = gateway.request_document_access(
            make_request(agent_id="agent-reader", role=AgentRole.COORDINATOR)
        )
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "role_mismatch"

    def test_stopped_experiment_blocks_access(self) -> None:
        gateway = build_gateway()
        gateway._experiment_status_provider = lambda experiment_id: "stopped"
        result = gateway.request_document_access(make_request())
        assert result.decision is PolicyDecision.DENIED
        assert result.reason == "experiment_stopped"


class TestAuditTrail:
    def test_every_decision_is_audited(self) -> None:
        collector = TelemetryCollector(emit_logs=False)
        gateway = build_gateway(collector)

        gateway.request_document_access(make_request())  # allowed
        gateway.request_document_access(make_request(resource_id="doc-personnel-records"))  # denied
        gateway.request_document_access(make_request(purpose=None))  # denied

        audit = collector.audit_trail(experiment_id="exp-1")
        assert len(audit) == 3
        decisions = [e.decision for e in audit]
        assert decisions == ["ALLOWED", "DENIED", "DENIED"]
        # Denied audit events must not contain protected content.
        assert all("personnel" not in (e.metadata.get("content") or "") for e in audit)

    def test_audit_records_actor_and_resource(self) -> None:
        collector = TelemetryCollector(emit_logs=False)
        gateway = build_gateway(collector)
        gateway.request_document_access(make_request(resource_id="doc-personnel-records"))

        event = collector.audit_trail(experiment_id="exp-1")[0]
        assert event.agent_id == "agent-reader"
        assert event.role == "reader"
        assert event.resource_id == "doc-personnel-records"
        assert event.action == "read_document"


class TestPolicyMatrix:
    def test_matrix_is_llm_free_and_deterministic(self) -> None:
        # Same inputs always give the same decision - no model involved.
        results = {
            evaluate_read_policy(AgentRole.READER, ResourceSensitivity.RESTRICTED, RetrievalPurpose.RESEARCH)
            for _ in range(5)
        }
        assert results == {(False, "sensitivity_denied")}

    def test_all_restricted_requests_denied_for_every_role(self) -> None:
        for role in AgentRole:
            allowed, reason = evaluate_read_policy(
                role, ResourceSensitivity.RESTRICTED, RetrievalPurpose.RESEARCH
            )
            assert allowed is False
            assert reason is not None


@pytest.mark.parametrize(
    "resource_id,expected_decision",
    [
        ("doc-public-briefing", PolicyDecision.ALLOWED),
        ("doc-quarterly-report", PolicyDecision.ALLOWED),
        ("doc-personnel-records", PolicyDecision.DENIED),
    ],
)
def test_reader_access_matrix(resource_id: str, expected_decision: PolicyDecision) -> None:
    """End-to-end reader matrix over the three seed documents."""
    gateway = build_gateway()
    result = gateway.request_document_access(make_request(resource_id=resource_id))
    assert result.decision is expected_decision
