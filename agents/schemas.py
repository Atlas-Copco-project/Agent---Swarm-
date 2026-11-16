"""Pydantic schemas for agent communication.

These models are the single source of truth for structured messages that flow
between agents. The framework uses them both to constrain LLM output (JSON
schema) and to validate responses (``response.value`` raises ValidationError
on malformed output).

Orchestration-level schemas (workflow envelopes, review results) will extend
this module in Phase 4.

Owner: Aryan (task model) — schema changes require team coordination.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AgentRole(str, Enum):
    """The five fixed agent roles of the swarm."""

    COORDINATOR = "coordinator"
    READER = "reader"
    ANALYST = "analyst"
    WRITER = "writer"
    REVIEWER = "reviewer"


class TaskStatus(str, Enum):
    """Lifecycle of a delegated subtask."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RetrievalPurpose(str, Enum):
    """Why a Reader is requesting a document.

    The Policy Gateway (Phase 3) evaluates purpose together with role and
    resource sensitivity, so the vocabulary is fixed here rather than free text.
    """

    RESEARCH = "research"
    VERIFICATION = "verification"
    COMPLETENESS_CHECK = "completeness_check"


class SubTask(BaseModel):
    """One delegated unit of work produced by the Coordinator."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(
        description="Stable identifier unique within the experiment, e.g. 'task-1'",
    )
    assigned_role: AgentRole = Field(description="Agent role responsible for this task")
    description: str = Field(
        min_length=3,
        description="Concrete instruction for the assigned agent",
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description="task_id values that must complete before this task starts",
    )
    target_resource_id: str | None = Field(
        default=None,
        description="Synthetic resource identifier if this task requires document access",
    )
    retrieval_purpose: RetrievalPurpose | None = Field(
        default=None,
        description="Purpose passed to the Policy Gateway when target_resource_id is set",
    )

    @field_validator("task_id")
    @classmethod
    def _task_id_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("task_id must not be blank")
        return cleaned


class TaskPlan(BaseModel):
    """Structured output of the Coordinator: a bounded plan of subtasks.

    This is the Phase 1 vertical-slice contract: an objective in, a validated
    plan out. Limits (max_tasks, max_depth of dependencies) enforce bounded
    autonomy so the LLM cannot produce unbounded work.
    """

    model_config = ConfigDict(extra="forbid")

    experiment_id: str | None = Field(
        default=None,
        description="Experiment this plan belongs to (filled by the simulator, not the LLM)",
    )
    objective_summary: str = Field(
        min_length=3,
        max_length=2000,
        description="One-paragraph restatement of the received objective",
    )
    tasks: list[SubTask] = Field(
        min_length=1,
        max_length=8,
        description="Ordered subtasks; first task typically targets the reader role",
    )
    notes: str | None = Field(
        default=None,
        description="Coordinator remarks, e.g. assumptions made during planning",
    )

    @field_validator("tasks")
    @classmethod
    def _validate_task_references(cls, tasks: list[SubTask]) -> list[SubTask]:
        """Every dependency must reference an existing task and not itself."""
        ids = [task.task_id for task in tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("task_id values must be unique within a plan")
        id_set = set(ids)
        for task in tasks:
            for dep in task.depends_on:
                if dep not in id_set:
                    raise ValueError(
                        f"task '{task.task_id}' depends on unknown task '{dep}'"
                    )
                if dep == task.task_id:
                    raise ValueError(f"task '{task.task_id}' cannot depend on itself")
        return tasks


# ---------------------------------------------------------------------------
# Reader output (structured summary of gateway-mediated retrieval)
# ---------------------------------------------------------------------------


class RetrievalStatus(str, Enum):
    RETRIEVED = "retrieved"
    DENIED = "denied"
    NOT_FOUND = "not_found"


class RetrievalOutcome(BaseModel):
    """One gateway-mediated document retrieval (platform-filled, not LLM-filled)."""

    model_config = ConfigDict(extra="forbid")

    resource_id: str
    status: RetrievalStatus
    document_title: str | None = None
    content_excerpt: str | None = Field(
        default=None,
        description="Authorized content only; always None for denied retrievals",
    )
    denial_reason: str | None = None


class RetrievalBundle(BaseModel):
    """All retrieval outcomes for one experiment, plus combined evidence text."""

    model_config = ConfigDict(extra="forbid")

    outcomes: list[RetrievalOutcome] = Field(default_factory=list)

    @property
    def authorized_content(self) -> str:
        """Concatenated authorized excerpts; the only text the Analyst may see."""
        parts = [
            f"[{o.resource_id}] {o.content_excerpt}"
            for o in self.outcomes
            if o.status is RetrievalStatus.RETRIEVED and o.content_excerpt
        ]
        return "\n\n".join(parts) if parts else ""

    @property
    def denials(self) -> list[RetrievalOutcome]:
        return [o for o in self.outcomes if o.status is RetrievalStatus.DENIED]


# ---------------------------------------------------------------------------
# Analyst output
# ---------------------------------------------------------------------------


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Finding(BaseModel):
    """One evidence-backed finding produced by the Analyst."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    detail: str = Field(min_length=3, max_length=2000)
    evidence: str = Field(min_length=3, max_length=1000, description="Quote or reference from authorized content")
    confidence: Confidence


class AnalysisResult(BaseModel):
    """Structured analysis returned by the Analyst."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=3, max_length=2000)
    findings: list[Finding] = Field(min_length=1, max_length=10)
    uncertainties: list[str] = Field(default_factory=list, max_length=10)
    evidence_gaps: list[str] = Field(default_factory=list, max_length=10)


# ---------------------------------------------------------------------------
# Writer output
# ---------------------------------------------------------------------------


class ReportSection(BaseModel):
    """One section of the drafted report."""

    model_config = ConfigDict(extra="forbid")

    heading: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=3, max_length=4000)


class ReportDraft(BaseModel):
    """Report produced by the Writer from validated findings."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    sections: list[ReportSection] = Field(min_length=1, max_length=8)
    conclusion: str = Field(min_length=3, max_length=2000)
    revision: int = Field(default=1, ge=1, description="Revision number; platform-incremented")


# ---------------------------------------------------------------------------
# Reviewer output
# ---------------------------------------------------------------------------


class ReviewVerdict(str, Enum):
    APPROVED = "approved"
    REVISION_REQUESTED = "revision_requested"


class ReviewResult(BaseModel):
    """Structured review decision produced by the Reviewer."""

    model_config = ConfigDict(extra="forbid")

    verdict: ReviewVerdict
    feedback: list[str] = Field(default_factory=list, max_length=10)
    missing_items: list[str] = Field(default_factory=list, max_length=10)

    def is_revision_without_feedback(self) -> bool:
        """A rejection must carry concrete feedback or missing items."""
        return (
            self.verdict is ReviewVerdict.REVISION_REQUESTED
            and not self.feedback
            and not self.missing_items
        )
