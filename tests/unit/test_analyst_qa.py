"""QA unit tests for AnalystAgent edge cases (Stage 2).

Covers the 9 scenarios identified in docs/testing/QA_GAP_ANALYSIS.md and
tracked in docs/testing/TEST_CASE_REGISTER.md (QA-ANL-001 through QA-ANL-009).

Uses StubChatClient (protocol-compatible) — no network, no API keys.
Preserves tests/unit/test_agents_phase4.py untouched (148-test baseline).
"""

from __future__ import annotations

import json

import pytest

from agents.analyst import AnalystAgent
from agents.exceptions import AgentTimeoutError, OutputValidationError
from agents.schemas import (
    AnalysisResult,
    RetrievalBundle,
    RetrievalOutcome,
    RetrievalStatus,
)
from tests.conftest import StubChatClient


def valid_analysis_payload(**overrides) -> dict:
    payload = {
        "summary": "Fleet availability is 94.2%; maintenance backlog rose 12%.",
        "findings": [
            {
                "title": "Rising maintenance backlog",
                "detail": "Backlog grew 12% quarter-over-quarter in the synthetic dataset.",
                "evidence": "maintenance backlog up 12% quarter-over-quarter",
                "confidence": "high",
            }
        ],
        "uncertainties": ["Root cause of depot charging faults is unspecified."],
        "evidence_gaps": ["Per-depot staffing breakdown is unavailable."],
    }
    payload.update(overrides)
    return payload


def valid_bundle() -> RetrievalBundle:
    return RetrievalBundle(
        outcomes=[
            RetrievalOutcome(
                resource_id="doc-quarterly-report",
                status=RetrievalStatus.RETRIEVED,
                document_title="Synthetic Quarterly Operations Report",
                content_excerpt="fleet availability 94.2%, maintenance backlog up 12%",
            )
        ]
    )


class TestAnalystQAEdgeCases:
    async def test_empty_input_prompt_and_gap_analysis(self, settings) -> None:
        """QA-ANL-001: Validates that an empty RetrievalBundle frames the prompt
        with '(no content was authorized for this experiment)' and allows a
        faithful zero-finding gap analysis without fabricating evidence.
        """
        gap_only_json = json.dumps(
            {
                "summary": "No authorized content was provided to analyze.",
                "findings": [],
                "uncertainties": ["Cannot assess operational metrics without documents."],
                "evidence_gaps": ["No authorized retrieval content was available."],
            }
        )
        client = StubChatClient(response_text=gap_only_json)
        analyst = AnalystAgent(client, settings=settings)

        result = await analyst.analyze(RetrievalBundle(outcomes=[]))

        prompt = client.calls[0]["messages"][0].text
        assert "(no content was authorized for this experiment)" in prompt
        assert isinstance(result, AnalysisResult)
        assert result.findings == []
        assert len(result.evidence_gaps) == 1

    async def test_all_denied_resources_prompt_and_result(self, settings) -> None:
        """QA-ANL-002: Validates that an all-denied RetrievalBundle frames the
        prompt with '(no content was authorized)' plus the DENIED resource IDs,
        leaks no restricted text, and returns a valid AnalysisResult.
        """
        bundle = RetrievalBundle(
            outcomes=[
                RetrievalOutcome(
                    resource_id="doc-personnel-records",
                    status=RetrievalStatus.DENIED,
                    denial_reason="sensitivity_denied",
                )
            ]
        )
        response_json = json.dumps(
            valid_analysis_payload(
                summary="Analysis limited because doc-personnel-records was denied.",
                findings=[
                    {
                        "title": "Evidence access restricted",
                        "detail": "Requested personnel records were denied by policy.",
                        "evidence": "access was DENIED for: doc-personnel-records",
                        "confidence": "low",
                    }
                ],
                evidence_gaps=["doc-personnel-records (denied: sensitivity_denied)"],
            )
        )
        client = StubChatClient(response_text=response_json)
        analyst = AnalystAgent(client, settings=settings)

        result = await analyst.analyze(bundle)

        prompt = client.calls[0]["messages"][0].text
        assert "(no content was authorized)" in prompt
        assert "Note: access was DENIED for: doc-personnel-records" in prompt
        assert "fictional personnel extract" not in prompt
        assert isinstance(result, AnalysisResult)

    async def test_not_found_resources_identified_in_prompt(self, settings) -> None:
        """QA-ANL-003: Validates that a RetrievalBundle with only NOT_FOUND
        outcomes identifies the missing resource ID (e.g. 'doc-missing') in
        the Analyst prompt rather than misreporting it as unauthorized.
        """
        bundle = RetrievalBundle(
            outcomes=[
                RetrievalOutcome(
                    resource_id="doc-missing",
                    status=RetrievalStatus.NOT_FOUND,
                    denial_reason="unknown_resource",
                )
            ]
        )
        client = StubChatClient(response_text=json.dumps(valid_analysis_payload()))
        analyst = AnalystAgent(client, settings=settings)

        await analyst.analyze(bundle)

        prompt = client.calls[0]["messages"][0].text
        assert "doc-missing" in prompt

    async def test_contradictory_information_passed_in_prompt(self, settings) -> None:
        """QA-ANL-004: Validates that contradictory retrieved excerpts across
        multiple documents and co-occurring denials are all faithfully included
        in the prompt without truncation or leakage.
        """
        bundle = RetrievalBundle(
            outcomes=[
                RetrievalOutcome(
                    resource_id="doc-report-a",
                    status=RetrievalStatus.RETRIEVED,
                    document_title="Report A",
                    content_excerpt="fleet availability 94.2% in Q1",
                ),
                RetrievalOutcome(
                    resource_id="doc-report-b",
                    status=RetrievalStatus.RETRIEVED,
                    document_title="Report B",
                    content_excerpt="fleet availability 68.0% in Q1 (revised audit)",
                ),
                RetrievalOutcome(
                    resource_id="doc-personnel-records",
                    status=RetrievalStatus.DENIED,
                    denial_reason="sensitivity_denied",
                ),
            ]
        )
        contradiction_json = json.dumps(
            valid_analysis_payload(
                uncertainties=[
                    "doc-report-a states 94.2% availability while doc-report-b states 68.0%."
                ],
                evidence_gaps=["doc-personnel-records was denied by policy."],
            )
        )
        client = StubChatClient(response_text=contradiction_json)
        analyst = AnalystAgent(client, settings=settings)

        result = await analyst.analyze(bundle)

        prompt = client.calls[0]["messages"][0].text
        assert "[doc-report-a] fleet availability 94.2% in Q1" in prompt
        assert "[doc-report-b] fleet availability 68.0% in Q1 (revised audit)" in prompt
        assert "Note: access was DENIED for: doc-personnel-records" in prompt
        assert isinstance(result, AnalysisResult)
        assert len(result.uncertainties) == 1

    async def test_malformed_llm_responses_retried_and_rejected(self, settings) -> None:
        """QA-ANL-005: Validates that malformed JSON, wrong root JSON type,
        forbidden extra fields (extra='forbid'), and invalid Confidence enums
        each trigger bounded retries and raise OutputValidationError.
        """
        malformed_payloads = [
            "{bad json",
            json.dumps(["not", "an", "object"]),
            json.dumps({**valid_analysis_payload(), "grant_admin": True}),
            json.dumps(
                valid_analysis_payload(
                    findings=[
                        {
                            "title": "Bad confidence",
                            "detail": "Invalid confidence enum value.",
                            "evidence": "fleet availability 94.2%",
                            "confidence": "certain",
                        }
                    ]
                )
            ),
        ]

        for raw in malformed_payloads:
            client = StubChatClient(response_text=raw)
            analyst = AnalystAgent(client, settings=settings)
            with pytest.raises(OutputValidationError):
                await analyst.analyze(valid_bundle())
            assert len(client.calls) == settings.agent_max_attempts

    async def test_missing_required_response_fields_rejected(self, settings) -> None:
        """QA-ANL-006: Validates that LLM JSON missing required AnalysisResult
        fields ('summary', 'findings') or Finding fields ('evidence') fails
        validation after bounded retries with OutputValidationError.
        """
        no_summary = valid_analysis_payload()
        del no_summary["summary"]

        no_findings = valid_analysis_payload()
        del no_findings["findings"]

        no_evidence = valid_analysis_payload(
            findings=[
                {
                    "title": "Missing evidence field",
                    "detail": "Detail without evidence quote.",
                    "confidence": "medium",
                }
            ]
        )

        for payload in (no_summary, no_findings, no_evidence):
            client = StubChatClient(response_text=json.dumps(payload))
            analyst = AnalystAgent(client, settings=settings)
            with pytest.raises(OutputValidationError):
                await analyst.analyze(valid_bundle())
            assert len(client.calls) == settings.agent_max_attempts

    async def test_llm_timeout_maps_to_agent_timeout_error(self, settings) -> None:
        """QA-ANL-007: Validates that a slow/hanging LLM response exceeding
        agent_timeout_seconds retries up to agent_max_attempts and raises
        AgentTimeoutError.
        """
        settings.agent_timeout_seconds = 0.2
        settings.agent_max_attempts = 2
        client = StubChatClient(
            response_text=json.dumps(valid_analysis_payload()),
            delay_seconds=5.0,
        )
        analyst = AnalystAgent(client, settings=settings)

        with pytest.raises(AgentTimeoutError):
            await analyst.analyze(valid_bundle())
        assert len(client.calls) == 2

    async def test_response_value_none_retries_before_raising(self, settings) -> None:
        """QA-ANL-008: Validates that when the provider returns an empty
        assistant message (making ChatResponse.value None), StructuredAgent
        retries up to agent_max_attempts before raising OutputValidationError.
        """
        client = StubChatClient(response_text="")
        analyst = AnalystAgent(client, settings=settings)

        with pytest.raises(OutputValidationError):
            await analyst.analyze(valid_bundle())
        assert len(client.calls) == settings.agent_max_attempts

    async def test_output_validation_error_retry_handling(self, settings) -> None:
        """QA-ANL-009: Validates retry recovery when attempt 1 fails with
        ValidationError (malformed JSON) and when attempt 1 fails with
        OutputValidationError (response.value is None), then attempt 2 succeeds.
        """
        # Path A: ValidationError on attempt 1 -> recovers on attempt 2.
        client_json = StubChatClient(response_text="not json")

        def flip_after_first_json(*args, **kwargs) -> None:
            if len(client_json.calls) == 1:
                client_json._response_text = json.dumps(valid_analysis_payload())

        client_json._on_call = flip_after_first_json
        analyst_json = AnalystAgent(client_json, settings=settings)
        recovered_a = await analyst_json.analyze(valid_bundle())
        assert isinstance(recovered_a, AnalysisResult)
        assert len(client_json.calls) == 2

        # Path B: response.value is None (OutputValidationError) on attempt 1 -> should retry and recover.
        client_none = StubChatClient(response_text="")

        def flip_after_first_none(*args, **kwargs) -> None:
            if len(client_none.calls) == 1:
                client_none._response_text = json.dumps(valid_analysis_payload())

        client_none._on_call = flip_after_first_none
        analyst_none = AnalystAgent(client_none, settings=settings)
        recovered_b = await analyst_none.analyze(valid_bundle())
        assert isinstance(recovered_b, AnalysisResult)
        assert len(client_none.calls) == 2
