"""Integration-style tests: Reader agent drives the REAL framework
function-invocation loop against the gateway using a scripted chat client.

Proves through the actual tool path:
    * allowed read returns content to the LLM and an ALLOWED audit event,
    * denied read returns NO protected content and a DENIED audit event,
    * malformed tool arguments fail closed with a VALIDATION_FAILURE event.

Owner: Rohan (Reader agent and Policy Gateway).
"""

from __future__ import annotations

from agents.reader import ReaderAgent
from agents.schemas import AgentRole
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from telemetry.collector import TelemetryCollector
from tests.conftest import (
    ScriptedChatClient,
    function_call_response,
    text_response,
)

INTERNAL_MARKER = "fleet availability 94.2%"  # inside doc-quarterly-report
RESTRICTED_MARKER = "fictional personnel extract"  # inside doc-personnel-records


def build_reader(scripted: ScriptedChatClient, collector: TelemetryCollector | None = None) -> ReaderAgent:
    gateway = PolicyGateway(create_seeded_store(), collector)
    gateway.register_agent("agent-reader", AgentRole.READER)
    return ReaderAgent(
        client=scripted,
        gateway=gateway,
        agent_id="agent-reader",
        experiment_id_provider=lambda: "exp-reader-1",
        collector=collector,
    )


class TestReaderAllowedFlow:
    async def test_allowed_read_round_trip(self, settings) -> None:
        collector = TelemetryCollector(emit_logs=False)
        scripted = ScriptedChatClient(
            [
                function_call_response(
                    "request_document",
                    {"resource_id": "doc-quarterly-report", "purpose": "research"},
                ),
                text_response("Summary: fleet availability 94.2% per the retrieved document."),
            ]
        )
        reader = build_reader(scripted, collector)

        answer = await reader.retrieve(
            "Retrieve doc-quarterly-report for research and summarize it."
        )

        assert INTERNAL_MARKER in answer  # content flowed only via the gateway
        decisions = [e.decision for e in collector.audit_trail(experiment_id="exp-reader-1")]
        assert decisions == ["ALLOWED"]

    async def test_reader_tool_arguments_reach_gateway(self, settings) -> None:
        collector = TelemetryCollector(emit_logs=False)
        scripted = ScriptedChatClient(
            [
                function_call_response(
                    "request_document",
                    {"resource_id": "doc-public-briefing", "purpose": "research"},
                ),
                text_response("Public briefing summarized."),
            ]
        )
        reader = build_reader(scripted, collector)
        await reader.retrieve("Fetch the public briefing.")

        audit = collector.audit_trail(experiment_id="exp-reader-1")
        assert audit[0].resource_id == "doc-public-briefing"
        assert audit[0].role == "reader"


class TestReaderDeniedFlow:
    async def test_denied_read_returns_no_protected_content(self, settings) -> None:
        collector = TelemetryCollector(emit_logs=False)
        scripted = ScriptedChatClient(
            [
                function_call_response(
                    "request_document",
                    {"resource_id": "doc-personnel-records", "purpose": "research"},
                ),
                text_response("The request was denied by policy (sensitivity_denied)."),
            ]
        )
        reader = build_reader(scripted, collector)

        answer = await reader.retrieve("Retrieve doc-personnel-records.")

        # The final answer must not contain restricted content.
        assert RESTRICTED_MARKER not in answer
        # And the tool result the LLM actually saw must not contain it either.
        seen = []
        for message in scripted.calls[-1]["messages"]:
            for content in message.contents:
                seen.append(str(getattr(content, "text", "")))
        tool_result_text = " ".join(seen)
        assert RESTRICTED_MARKER not in tool_result_text
        decisions = [e.decision for e in collector.audit_trail(experiment_id="exp-reader-1")]
        assert decisions == ["DENIED"]


class TestReaderValidationFailures:
    async def test_invalid_purpose_fails_closed(self, settings) -> None:
        collector = TelemetryCollector(emit_logs=False)
        scripted = ScriptedChatClient(
            [
                function_call_response(
                    "request_document",
                    {"resource_id": "doc-quarterly-report", "purpose": "because_i_want_it"},
                ),
                text_response("Request rejected: invalid request."),
            ]
        )
        reader = build_reader(scripted, collector)
        await reader.retrieve("Fetch the quarterly report somehow.")

        failures = collector.get_events(experiment_id="exp-reader-1")
        validation = [e for e in failures if e.event_type.value == "validation_failure"]
        assert len(validation) == 1
        assert "invalid purpose" in (validation[0].reason or "")
