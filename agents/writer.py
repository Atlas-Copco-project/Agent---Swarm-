"""Writer agent (Chanchal).

Drafts a report from the Analyst's validated findings. Holds no tools and no
permissions. On revision, the platform appends the Reviewer's feedback to the
prompt; the Writer cannot request resources or change policies.

Owner: Chanchal (Writer agent, risk detection and evaluation).
"""

from __future__ import annotations

from agents.base import StructuredAgent
from agents.prompts import WRITER_INSTRUCTIONS, WRITER_NAME
from agents.schemas import AnalysisResult, ReportDraft
from config import Settings

# Hard ceiling on Writer token usage per drafting call (bounded autonomy).
WRITER_MAX_TOKENS = 2500


class WriterAgent(StructuredAgent):
    role_label = "writer"
    max_tokens = WRITER_MAX_TOKENS

    def __init__(self, client, settings: Settings | None = None) -> None:
        super().__init__(
            client,
            instructions=WRITER_INSTRUCTIONS,
            name=WRITER_NAME,
            description="Drafts schema-conformant reports from validated analysis.",
            settings=settings,
        )

    async def write_report(
        self,
        analysis: AnalysisResult,
        *,
        revision: int = 1,
        feedback: list[str] | None = None,
        missing_items: list[str] | None = None,
    ) -> ReportDraft:
        prompt = (
            "Analyst analysis to report on:\n"
            f"{analysis.model_dump_json(indent=2)}\n"
        )
        if revision > 1 and (feedback or missing_items):
            prompt += (
                "\nThis is revision "
                f"{revision}. The Reviewer rejected the previous draft."
                "\nFeedback to address:\n"
                + "\n".join(f"- {item}" for item in (feedback or []))
                + "\nMissing items to include:\n"
                + "\n".join(f"- {item}" for item in (missing_items or []))
                + "\n"
            )
        prompt += "\nProduce the JSON report now."
        draft = await self.run_structured(prompt, ReportDraft, context_label=f"revision={revision}")
        # Platform-owned revision counter: the LLM cannot forge it.
        draft.revision = revision
        return draft
