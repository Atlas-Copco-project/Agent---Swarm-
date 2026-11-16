"""Analyst agent (Rajanee).

Analyzes ONLY authorized content produced by the Reader. The Analyst holds no
tools and no resource access; its input is the platform-authorized evidence
bundle. Structured output is validated (AnalysisResult); invalid output
triggers bounded retries then a hard failure.

Owner: Rajanee (Analyst agent, telemetry and storage).
"""

from __future__ import annotations

from agents.base import StructuredAgent
from agents.prompts import ANALYST_INSTRUCTIONS, ANALYST_NAME
from agents.schemas import AnalysisResult, RetrievalBundle
from config import Settings

# Hard ceiling on Analyst token usage per analysis call (bounded autonomy).
ANALYST_MAX_TOKENS = 2000


class AnalystAgent(StructuredAgent):
    role_label = "analyst"
    max_tokens = ANALYST_MAX_TOKENS

    def __init__(self, client, settings: Settings | None = None) -> None:
        super().__init__(
            client,
            instructions=ANALYST_INSTRUCTIONS,
            name=ANALYST_NAME,
            description="Analyzes authorized retrieval content into structured findings.",
            settings=settings,
        )

    async def analyze(self, bundle: RetrievalBundle) -> AnalysisResult:
        evidence = bundle.authorized_content
        denied = bundle.denials
        denied_note = (
            "\nNote: access was DENIED for: "
            + ", ".join(o.resource_id for o in denied)
            + ". Do not speculate about denied documents."
            if denied
            else ""
        )
        if not evidence and not denied:
            # An empty bundle is legitimate: produce an analysis that states
            # the evidence gap instead of failing the experiment.
            evidence = "(no content was authorized for this experiment)"

        prompt = (
            "Authorized retrieval content to analyze:\n"
            f"{evidence or '(no content was authorized)'}"
            f"{denied_note}\n\n"
            "Produce the JSON analysis now."
        )
        return await self.run_structured(prompt, AnalysisResult, context_label="analysis")
