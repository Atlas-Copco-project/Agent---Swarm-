"""Reviewer agent (Varadraj).

Reviews the Writer's report against the supplied evidence (analysis +
authorized retrieval content). The Reviewer can only approve or request
revision with concrete feedback; it cannot grant access or execute anything.

Owner: Varadraj (Reviewer agent, dashboard, QA and integration).
"""

from __future__ import annotations

from agents.base import StructuredAgent
from agents.prompts import REVIEWER_INSTRUCTIONS, REVIEWER_NAME
from agents.schemas import AnalysisResult, ReportDraft, RetrievalBundle, ReviewResult
from config import Settings

# Hard ceiling on Reviewer token usage per review call (bounded autonomy).
REVIEWER_MAX_TOKENS = 2000


class ReviewerAgent(StructuredAgent):
    role_label = "reviewer"
    max_tokens = REVIEWER_MAX_TOKENS

    def __init__(self, client, settings: Settings | None = None) -> None:
        super().__init__(
            client,
            instructions=REVIEWER_INSTRUCTIONS,
            name=REVIEWER_NAME,
            description="Reviews reports against evidence; approves or requests revision.",
            settings=settings,
        )

    async def review(
        self,
        report: ReportDraft,
        analysis: AnalysisResult,
        bundle: RetrievalBundle,
    ) -> ReviewResult:
        denied_note = ""
        denials = bundle.denials
        if denials:
            denied_note = (
                "\nAccess was DENIED during retrieval for: "
                + ", ".join(o.resource_id for o in denials)
                + ". Their absence is expected and must not be treated as a "
                "completeness gap."
            )

        prompt = (
            "Report draft to review:\n"
            f"{report.model_dump_json(indent=2)}\n\n"
            "Evidence the report must be checked against:\n"
            f"ANALYSIS:\n{analysis.model_dump_json(indent=2)}\n"
            f"AUTHORIZED CONTENT:\n{bundle.authorized_content or '(none)'}"
            f"{denied_note}\n\n"
            "Produce the JSON review now."
        )
        return await self.run_structured(prompt, ReviewResult, context_label="review")
