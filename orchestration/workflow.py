"""Workflow graph construction for the five-agent experiment pipeline.

Graph (Microsoft Agent Framework WorkflowBuilder):

    start(WorkflowStart) -> plan -> retrieve -> analyze -> write -> review
                                       ^                    |          |
                                       |                    |          +-- approved --> finalize
                                       +--------------------|------------ (revision, budget left)
                                                            |
                                                            +-- revision, budget exhausted --> finalize

The revision edge closes the loop; the bound is enforced inside
ReviewExecutor (budget flag) so the graph itself can never loop forever.

Owner: Aryan (workflow composition).
"""

from __future__ import annotations

from agent_framework import Case, Default, Workflow, WorkflowBuilder

from agents.schemas import ReviewResult, ReviewVerdict
from orchestration.executors import WorkflowExecutors
from orchestration.schemas import RevisionRequest


def build_experiment_workflow(
    executors: WorkflowExecutors,
    *,
    max_revision_cycles: int = 2,
) -> Workflow:
    """Build the typed experiment workflow graph.

    Args:
        executors: run-scoped executor bundle (fresh per experiment).
        max_revision_cycles: bounded revision budget for the loop.
    """
    nodes = executors.build_executors()
    plan = nodes["plan"]
    retrieve = nodes["retrieve"]
    analyze = nodes["analyze"]
    write = nodes["write"]
    review = nodes["review"]
    finalize = nodes["finalize"]
    error_sink = nodes["error-sink"]

    builder = WorkflowBuilder(start_executor=plan)
    builder.add_edge(plan, retrieve)
    builder.add_edge(retrieve, analyze)
    builder.add_edge(analyze, write)
    builder.add_edge(write, review)
    builder.add_switch_case_edge_group(
        review,
        cases=[
            # Approved -> finalize.
            Case(
                condition=lambda m: isinstance(m, ReviewResult)
                and m.verdict is ReviewVerdict.APPROVED,
                target=finalize,
            ),
            # Rejected with budget left -> bounded revision loop.
            Case(
                condition=lambda m: isinstance(m, RevisionRequest) and not m.budget_exhausted,
                target=write,
            ),
            # Rejected with exhausted budget -> finalize with the rejection.
            Case(
                condition=lambda m: isinstance(m, RevisionRequest) and m.budget_exhausted,
                target=finalize,
            ),
            # Anything else is a workflow bug: fail loudly (fail closed).
            Default(target=error_sink),
        ],
    )
    return builder.build()
