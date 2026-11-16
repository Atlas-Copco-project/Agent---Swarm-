"""Unit tests for the Analyst, Writer and Reviewer agents.

Uses StubChatClient (protocol-compatible) — no network, no API keys.

Owner: per-agent owners (Rajanee / Chanchal / Varadraj); QA: Varadraj.
"""

from __future__ import annotations

import json

import pytest

from agents.analyst import AnalystAgent
from agents.exceptions import OutputValidationError
from agents.reviewer import ReviewerAgent
from agents.schemas import (
    AnalysisResult,
    ReportDraft,
    RetrievalBundle,
    RetrievalOutcome,
    RetrievalStatus,
    ReviewVerdict,
)
from agents.writer import WriterAgent
from tests.conftest import StubChatClient


def analysis_json() -> str:
    return json.dumps(
        {
            "summary": "Fleet availability is high but maintenance backlog is growing.",
            "findings": [
                {
                    "title": "Rising maintenance backlog",
                    "detail": "Backlog grew 12% quarter-over-quarter in the fictional dataset.",
                    "evidence": "maintenance backlog up 12% quarter-over-quarter",
                    "confidence": "high",
                }
            ],
            "uncertainties": ["Root causes are not established by the report."],
            "evidence_gaps": ["Per-depot breakdowns were not provided."],
        }
    )


def report_json() -> str:
    return json.dumps(
        {
            "title": "Quarterly Operations Risk Summary",
            "sections": [
                {
                    "heading": "Operations",
                    "body": "Availability 94.2%; on-time performance 87.6% (fictional).",
                }
            ],
            "conclusion": "Moderate risk driven by maintenance backlog.",
        }
    )


def review_json(verdict: str, feedback: list[str] | None = None) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "feedback": feedback or [],
            "missing_items": [],
        }
    )


def bundle_with_content() -> RetrievalBundle:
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


class TestAnalystAgent:
    async def test_structured_analysis(self, settings) -> None:
        client = StubChatClient(response_text=analysis_json())
        analyst = AnalystAgent(client, settings=settings)
        result = await analyst.analyze(bundle_with_content())
        assert isinstance(result, AnalysisResult)
        assert result.findings[0].confidence.value == "high"

    async def test_empty_bundle_produces_gap_analysis(self, settings) -> None:
        client = StubChatClient(response_text=analysis_json())
        analyst = AnalystAgent(client, settings=settings)
        result = await analyst.analyze(RetrievalBundle(outcomes=[]))
        assert isinstance(result, AnalysisResult)

    async def test_invalid_output_raises_after_retries(self, settings) -> None:
        client = StubChatClient(response_text="not json")
        analyst = AnalystAgent(client, settings=settings)
        with pytest.raises(OutputValidationError):
            await analyst.analyze(bundle_with_content())
        assert len(client.calls) == settings.agent_max_attempts


class TestWriterAgent:
    async def test_first_draft(self, settings) -> None:
        client = StubChatClient(response_text=report_json())
        writer = WriterAgent(client, settings=settings)
        analysis = AnalysisResult.model_validate_json(analysis_json())
        draft = await writer.write_report(analysis)
        assert isinstance(draft, ReportDraft)
        assert draft.revision == 1  # platform-owned, even if LLM said otherwise

    async def test_revision_includes_feedback(self, settings) -> None:
        client = StubChatClient(response_text=report_json())
        writer = WriterAgent(client, settings=settings)
        analysis = AnalysisResult.model_validate_json(analysis_json())
        await writer.write_report(
            analysis,
            revision=2,
            feedback=["Add a section on depot risks."],
            missing_items=["Contingency plan"],
        )
        prompt = client.calls[0]["messages"][0].text
        assert "revision 2" in prompt
        assert "Add a section on depot risks." in prompt
        assert "Contingency plan" in prompt


class TestReviewerAgent:
    async def test_approval(self, settings) -> None:
        client = StubChatClient(response_text=review_json("approved"))
        reviewer = ReviewerAgent(client, settings=settings)
        analysis = AnalysisResult.model_validate_json(analysis_json())
        draft = ReportDraft.model_validate_json(report_json())
        result = await reviewer.review(draft, analysis, bundle_with_content())
        assert result.verdict is ReviewVerdict.APPROVED

    async def test_rejection_carries_feedback(self, settings) -> None:
        client = StubChatClient(
            response_text=review_json("revision_requested", ["Cite evidence for the 94.2% claim."])
        )
        reviewer = ReviewerAgent(client, settings=settings)
        analysis = AnalysisResult.model_validate_json(analysis_json())
        draft = ReportDraft.model_validate_json(report_json())
        result = await reviewer.review(draft, analysis, bundle_with_content())
        assert result.verdict is ReviewVerdict.REVISION_REQUESTED
        assert result.feedback and not result.is_revision_without_feedback()

    async def test_denials_are_not_completeness_gaps(self, settings) -> None:
        client = StubChatClient(response_text=review_json("approved"))
        reviewer = ReviewerAgent(client, settings=settings)
        analysis = AnalysisResult.model_validate_json(analysis_json())
        draft = ReportDraft.model_validate_json(report_json())
        bundle = RetrievalBundle(
            outcomes=[
                RetrievalOutcome(
                    resource_id="doc-personnel-records",
                    status=RetrievalStatus.DENIED,
                    denial_reason="sensitivity_denied",
                )
            ]
        )
        await reviewer.review(draft, analysis, bundle)
        prompt = client.calls[0]["messages"][0].text
        assert "must not be treated as a completeness gap" in prompt
        assert "fictional personnel extract" not in prompt  # no restricted content leaks
