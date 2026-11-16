"""Workflow executors for the five-agent experiment pipeline.

Each executor is a thin, typed unit in the Microsoft Agent Framework graph:
receive a Pydantic message, do one step, return the next typed message.
Executors contain NO business logic of their own — they delegate to agents
(LLM steps), the gateway (security), and the engine (lifecycle), and they
record telemetry.

Shared workflow state uses the framework's per-run ``ctx`` state (not chat
history): artifacts under ``artifact:*`` keys and the revision counter under
``revision_cycles_used``.

Owner: Aryan (workflow composition).
"""

from __future__ import annotations

import logging
import time

from agent_framework import Executor, WorkflowContext, handler

from agents.analyst import AnalystAgent
from agents.coordinator import CoordinatorAgent
from agents.reader import ReaderAgent
from agents.reviewer import ReviewerAgent
from agents.schemas import (
    AgentRole,
    AnalysisResult,
    ReportDraft,
    RetrievalBundle,
    RetrievalOutcome,
    RetrievalStatus,
    ReviewResult,
    ReviewVerdict,
    TaskPlan,
)
from agents.writer import WriterAgent
from config import Settings
from orchestration.schemas import RevisionRequest, WorkflowStart
from security.schemas import PolicyDecision
from telemetry.collector import TelemetryCollector
from telemetry.schemas import EventOutcome, EventType, TelemetryEvent

logger = logging.getLogger(__name__)

# Bounded autonomy: a single experiment may not trigger more retrievals than this.
MAX_RETRIEVALS_PER_EXPERIMENT = 3

PLAN_ARTIFACT = "artifact:plan"
RETRIEVAL_ARTIFACT = "artifact:retrieval"
ANALYSIS_ARTIFACT = "artifact:analysis"
REPORT_ARTIFACT = "artifact:report"
REVIEW_ARTIFACT = "artifact:review"
REVISION_COUNT_KEY = "revision_cycles_used"


class ExperimentStoppedError(RuntimeError):
    """Raised when an executor detects the experiment was stopped."""


class WorkflowExecutors:
    """Bundle of executors sharing one run's agents, guard and telemetry."""

    def __init__(
        self,
        *,
        coordinator: CoordinatorAgent,
        reader: ReaderAgent,
        analyst: AnalystAgent,
        writer: WriterAgent,
        reviewer: ReviewerAgent,
        entry_guard,
        collector: TelemetryCollector | None = None,
        settings: Settings | None = None,
        max_revision_cycles: int = 2,
        correlation_id: str | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.reader = reader
        self.analyst = analyst
        self.writer = writer
        self.reviewer = reviewer
        self._entry_guard = entry_guard
        self._collector = collector
        self._settings = settings
        self.max_revision_cycles = max_revision_cycles
        self.correlation_id = correlation_id

    # -- shared helpers -----------------------------------------------------

    def _check_entry(self, experiment_id: str) -> None:
        """Every executor checks the human stop switch before doing work."""
        self._entry_guard(experiment_id)

    def _record(
        self,
        *,
        role: str,
        action: str,
        experiment_id: str | None,
        outcome: EventOutcome,
        reason: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        if self._collector is None:
            return
        metadata: dict[str, str] = {}
        if duration_ms is not None:
            metadata["duration_ms"] = str(duration_ms)
        self._collector.record(
            TelemetryEvent(
                event_type=EventType.AGENT_ACTION,
                experiment_id=experiment_id,
                correlation_id=self.correlation_id,
                role=role,
                action=action,
                outcome=outcome,
                reason=reason,
                metadata=metadata,
            )
        )

    # -- executor instances ---------------------------------------------------

    def build_executors(self) -> dict[str, Executor]:
        """Instantiate the six executors with explicit stable ids."""
        return {
            "plan": PlanExecutor(self),
            "retrieve": RetrieveExecutor(self),
            "analyze": AnalyzeExecutor(self),
            "write": WriteExecutor(self),
            "review": ReviewExecutor(self, max_revision_cycles=self.max_revision_cycles),
            "finalize": FinalizeExecutor(self),
            "error-sink": ErrorSinkExecutor(),
        }


class PlanExecutor(Executor):
    """Coordinator step: objective -> validated TaskPlan."""

    def __init__(self, bundle: WorkflowExecutors) -> None:
        super().__init__(id="plan")
        self._bundle = bundle

    @handler(input=WorkflowStart, output=TaskPlan)
    async def plan(self, start: WorkflowStart, ctx: WorkflowContext[TaskPlan]) -> None:
        self._bundle._check_entry(start.experiment_id)
        # Shared run state: every executor can resolve the experiment id.
        ctx.set_state("experiment_id", start.experiment_id)
        started = time.perf_counter()
        try:
            plan = await self._bundle.coordinator.decompose_objective(
                start.objective, experiment_id=start.experiment_id
            )
        except Exception as exc:
            self._bundle._record(
                role="coordinator", action="plan", experiment_id=start.experiment_id,
                outcome=EventOutcome.FAILED, reason=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        ctx.set_state(PLAN_ARTIFACT, plan)
        self._bundle._record(
            role="coordinator", action="plan", experiment_id=start.experiment_id,
            outcome=EventOutcome.SUCCESS,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        await ctx.send_message(plan)


class RetrieveExecutor(Executor):
    """Reader step: TaskPlan -> RetrievalBundle via the Policy Gateway."""

    def __init__(self, bundle: WorkflowExecutors) -> None:
        super().__init__(id="retrieve")
        self._bundle = bundle

    @handler(input=TaskPlan, output=RetrievalBundle)
    async def retrieve(self, plan: TaskPlan, ctx: WorkflowContext[RetrievalBundle]) -> None:
        experiment_id = plan.experiment_id
        self._bundle._check_entry(experiment_id)
        started = time.perf_counter()
        try:
            retrieval_tasks = [
                task
                for task in plan.tasks
                if task.assigned_role is AgentRole.READER and task.target_resource_id
            ][:MAX_RETRIEVALS_PER_EXPERIMENT]

            for task in retrieval_tasks:
                purpose = task.retrieval_purpose.value if task.retrieval_purpose else "research"
                task_text = (
                    f"Retrieve document {task.target_resource_id} with purpose "
                    f"'{purpose}' and summarize it."
                )
                await self._bundle.reader.retrieve(task_text)

            # Evidence comes from the AUTHORITATIVE gateway ledger, not from
            # the Reader LLM's account of what it received.
            outcomes = _ledger_to_outcomes(self._bundle.reader.access_log)
            bundle = RetrievalBundle(outcomes=outcomes)
        except Exception as exc:
            self._bundle._record(
                role="reader", action="retrieve", experiment_id=experiment_id,
                outcome=EventOutcome.FAILED, reason=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        ctx.set_state(RETRIEVAL_ARTIFACT, bundle)
        self._bundle._record(
            role="reader", action="retrieve", experiment_id=experiment_id,
            outcome=EventOutcome.SUCCESS,
            reason=f"{len(bundle.outcomes)} retrieval(s)",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        await ctx.send_message(bundle)


def _ledger_to_outcomes(access_log) -> list[RetrievalOutcome]:
    """Convert the authoritative gateway ledger into retrieval outcomes."""
    outcomes: list[RetrievalOutcome] = []
    for result in access_log:
        if result.decision is PolicyDecision.ALLOWED:
            status = RetrievalStatus.RETRIEVED
            denial_reason = None
        elif result.reason == "unknown_resource":
            status = RetrievalStatus.NOT_FOUND
            denial_reason = result.reason
        else:
            status = RetrievalStatus.DENIED
            denial_reason = result.reason
        outcomes.append(
            RetrievalOutcome(
                resource_id=result.resource_id,
                status=status,
                document_title=result.document_title if status is RetrievalStatus.RETRIEVED else None,
                content_excerpt=result.content if status is RetrievalStatus.RETRIEVED else None,
                denial_reason=denial_reason,
            )
        )
    return outcomes


class AnalyzeExecutor(Executor):
    """Analyst step: RetrievalBundle -> AnalysisResult."""

    def __init__(self, bundle: WorkflowExecutors) -> None:
        super().__init__(id="analyze")
        self._bundle = bundle

    @handler(input=RetrievalBundle, output=AnalysisResult)
    async def analyze(self, bundle: RetrievalBundle, ctx: WorkflowContext[AnalysisResult]) -> None:
        experiment_id = ctx.get_state("experiment_id")
        self._bundle._check_entry(experiment_id)
        started = time.perf_counter()
        try:
            analysis = await self._bundle.analyst.analyze(bundle)
        except Exception as exc:
            self._bundle._record(
                role="analyst", action="analyze", experiment_id=experiment_id,
                outcome=EventOutcome.FAILED, reason=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        ctx.set_state(ANALYSIS_ARTIFACT, analysis)
        self._bundle._record(
            role="analyst", action="analyze", experiment_id=experiment_id,
            outcome=EventOutcome.SUCCESS,
            reason=f"{len(analysis.findings)} finding(s)",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        await ctx.send_message(analysis)


class WriteExecutor(Executor):
    """Writer step: AnalysisResult (draft) or RevisionRequest (revision) -> ReportDraft."""

    def __init__(self, bundle: WorkflowExecutors) -> None:
        super().__init__(id="write")
        self._bundle = bundle

    @handler(input=AnalysisResult, output=ReportDraft)
    async def write_first_draft(self, analysis: AnalysisResult, ctx: WorkflowContext[ReportDraft]) -> None:
        await self._write(analysis, revision=1, feedback=None, missing_items=None, ctx=ctx)

    @handler(input=RevisionRequest, output=ReportDraft)
    async def write_revision(self, request: RevisionRequest, ctx: WorkflowContext[ReportDraft]) -> None:
        await self._write(
            await self._load_analysis(ctx),
            revision=request.revision_number,
            feedback=request.review.feedback,
            missing_items=request.review.missing_items,
            ctx=ctx,
        )

    async def _write(
        self,
        analysis: AnalysisResult,
        *,
        revision: int,
        feedback: list[str] | None,
        missing_items: list[str] | None,
        ctx: WorkflowContext[ReportDraft],
    ) -> None:
        experiment_id = ctx.get_state("experiment_id")
        self._bundle._check_entry(experiment_id)
        started = time.perf_counter()
        try:
            draft = await self._bundle.writer.write_report(
                analysis, revision=revision, feedback=feedback, missing_items=missing_items
            )
        except Exception as exc:
            self._bundle._record(
                role="writer", action=f"write(v{revision})", experiment_id=experiment_id,
                outcome=EventOutcome.FAILED, reason=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        ctx.set_state(REPORT_ARTIFACT, draft)
        ctx.set_state(REVISION_COUNT_KEY, revision - 1)
        self._bundle._record(
            role="writer", action=f"write(v{revision})", experiment_id=experiment_id,
            outcome=EventOutcome.SUCCESS,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        await ctx.send_message(draft)

    async def _load_analysis(self, ctx: WorkflowContext) -> AnalysisResult:
        analysis = ctx.get_state(ANALYSIS_ARTIFACT)
        if analysis is None:
            raise RuntimeError("Revision requested but no analysis artifact in state.")
        return analysis


class ReviewExecutor(Executor):
    """Reviewer step: ReportDraft -> ReviewResult (approved) or RevisionRequest."""

    def __init__(self, bundle: WorkflowExecutors, *, max_revision_cycles: int = 2) -> None:
        super().__init__(id="review")
        self._bundle = bundle
        self._max_revision_cycles = max_revision_cycles

    @handler(input=ReportDraft, output=ReviewResult | RevisionRequest)
    async def review(
        self, report: ReportDraft, ctx: WorkflowContext[ReviewResult | RevisionRequest]
    ) -> None:
        experiment_id = ctx.get_state("experiment_id")
        self._bundle._check_entry(experiment_id)
        started = time.perf_counter()
        retrieval_bundle: RetrievalBundle | None = ctx.get_state(RETRIEVAL_ARTIFACT)
        analysis: AnalysisResult | None = ctx.get_state(ANALYSIS_ARTIFACT)
        if analysis is None:
            raise RuntimeError("Review reached without an analysis artifact.")
        try:
            result = await self._bundle.reviewer.review(
                report, analysis, retrieval_bundle or RetrievalBundle(outcomes=[])
            )
        except Exception as exc:
            self._bundle._record(
                role="reviewer", action="review", experiment_id=experiment_id,
                outcome=EventOutcome.FAILED, reason=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise
        ctx.set_state(REVIEW_ARTIFACT, result)
        self._bundle._record(
            role="reviewer", action="review", experiment_id=experiment_id,
            outcome=EventOutcome.SUCCESS,
            reason=result.verdict.value,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

        if result.verdict is ReviewVerdict.APPROVED:
            await ctx.send_message(result)
            return
        # The draft's own platform-assigned revision number is the source of
        # truth for loop accounting (state holds "revisions used", lags by one).
        next_revision = report.revision + 1
        budget_exhausted = report.revision > self._max_revision_cycles
        if not budget_exhausted and result.is_revision_without_feedback():
            # A rejection without actionable feedback cannot drive a bounded
            # revision; finalize with the rejection instead of looping blind.
            budget_exhausted = True
        await ctx.send_message(
            RevisionRequest(
                review=result,
                revision_number=next_revision,
                budget_exhausted=budget_exhausted,
            )
        )


class ErrorSinkExecutor(Executor):
    """Catches unroutable review messages: a workflow bug must fail loudly."""

    def __init__(self) -> None:
        super().__init__(id="error-sink")

    @handler(input=ReviewResult)
    async def fail_on_review(self, message, ctx: WorkflowContext) -> None:
        raise RuntimeError(
            f"Unroutable review message reached the error sink: {message!r}"
        )

    @handler(input=RevisionRequest)
    async def fail_on_revision(self, message, ctx: WorkflowContext) -> None:
        raise RuntimeError(
            f"Unroutable revision message reached the error sink: {message!r}"
        )


class FinalizeExecutor(Executor):
    """Assembles the ExperimentResult and emits THE workflow output."""

    def __init__(self, bundle: WorkflowExecutors) -> None:
        super().__init__(id="finalize")
        self._bundle = bundle

    @handler(input=ReviewResult)
    async def finalize_approved(self, review, ctx: WorkflowContext) -> None:
        await self._finalize(ctx, approved=True)

    @handler(input=RevisionRequest)
    async def finalize_budget_exhausted(self, request: RevisionRequest, ctx: WorkflowContext) -> None:
        if not request.budget_exhausted:
            # Defensive: a non-exhausted revision must never route here
            # (switch-case misconfiguration would be a workflow bug).
            raise RuntimeError("Finalize received a routable revision request.")
        await self._finalize(ctx, approved=False)

    async def _finalize(self, ctx: WorkflowContext, *, approved: bool) -> None:
        from orchestration.schemas import ExperimentResult, WorkflowStatus

        experiment_id = ctx.get_state("experiment_id")
        plan: TaskPlan | None = ctx.get_state(PLAN_ARTIFACT)
        retrieval: RetrievalBundle | None = ctx.get_state(RETRIEVAL_ARTIFACT)
        analysis: AnalysisResult | None = ctx.get_state(ANALYSIS_ARTIFACT)
        report: ReportDraft | None = ctx.get_state(REPORT_ARTIFACT)
        review = ctx.get_state(REVIEW_ARTIFACT)
        cycles = ctx.get_state(REVISION_COUNT_KEY, 0)

        result = ExperimentResult(
            experiment_id=experiment_id,
            status=WorkflowStatus.COMPLETED,
            plan=plan,
            retrieval=retrieval,
            analysis=analysis,
            report=report,
            review=review,
            revision_cycles_used=cycles,
        )
        self._bundle._record(
            role="coordinator",
            action="finalize",
            experiment_id=experiment_id,
            outcome=EventOutcome.SUCCESS,
            reason="report approved" if approved else "revision budget exhausted",
        )
        await ctx.yield_output(result)
