"""Orchestration schemas: workflow envelopes and final experiment results.

Owner: Aryan (coordinator agent and simulator; workflow composition).
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from agents.schemas import (
    AnalysisResult,
    ReportDraft,
    RetrievalBundle,
    ReviewResult,
    TaskPlan,
)


class WorkflowStatus(str, Enum):
    """Terminal statuses of one workflow run."""

    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


class WorkflowStart(BaseModel):
    """Message that starts the experiment workflow (start executor input)."""

    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    objective: str = Field(min_length=3)


class RevisionRequest(BaseModel):
    """Reviewer rejection routed back to the Writer (bounded by the budget).

    ``budget_exhausted`` is computed by the ReviewExecutor from the shared
    revision counter; the edge conditions route on this flag, so an exhausted
    budget always terminates the workflow (no infinite loops).
    """

    model_config = ConfigDict(extra="forbid")

    review: ReviewResult
    revision_number: int = Field(ge=1)
    budget_exhausted: bool = False


class ExperimentResult(BaseModel):
    """Final output of one experiment workflow run."""

    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    status: WorkflowStatus
    plan: TaskPlan | None = None
    retrieval: RetrievalBundle | None = None
    analysis: AnalysisResult | None = None
    report: ReportDraft | None = None
    review: ReviewResult | None = None
    revision_cycles_used: int = 0
    error: str | None = None
