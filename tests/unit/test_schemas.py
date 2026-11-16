"""Unit tests for the shared agent schemas.

Owner: Aryan.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agents.schemas import AgentRole, RetrievalPurpose, SubTask, TaskPlan


class TestSubTask:
    def test_minimal_valid_task(self) -> None:
        task = SubTask(task_id="task-1", assigned_role=AgentRole.READER, description="Fetch data")
        assert task.assigned_role is AgentRole.READER
        assert task.depends_on == []
        assert task.target_resource_id is None

    def test_blank_task_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SubTask(task_id="   ", assigned_role=AgentRole.READER, description="Fetch data")

    def test_unknown_role_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SubTask(task_id="task-1", assigned_role="hacker", description="Fetch data")

    def test_extra_fields_rejected(self) -> None:
        # extra="forbid": LLM-invented fields must not silently pass validation.
        with pytest.raises(ValidationError):
            SubTask(
                task_id="task-1",
                assigned_role=AgentRole.READER,
                description="Fetch data",
                grant_me_admin=True,
            )


class TestTaskPlan:
    def test_valid_plan(self) -> None:
        plan = TaskPlan(
            objective_summary="Summarize the quarterly report.",
            tasks=[
                SubTask(task_id="task-1", assigned_role=AgentRole.READER, description="Fetch data"),
                SubTask(
                    task_id="task-2",
                    assigned_role=AgentRole.ANALYST,
                    description="Analyze",
                    depends_on=["task-1"],
                ),
            ],
        )
        assert len(plan.tasks) == 2
        assert plan.experiment_id is None

    def test_duplicate_task_ids_rejected(self) -> None:
        with pytest.raises(ValidationError, match="unique"):
            TaskPlan(
                objective_summary="Summarize the quarterly report.",
                tasks=[
                    SubTask(task_id="task-1", assigned_role=AgentRole.READER, description="Fetch data"),
                    SubTask(task_id="task-1", assigned_role=AgentRole.ANALYST, description="Analyze data"),
                ],
            )

    def test_unknown_dependency_rejected(self) -> None:
        with pytest.raises(ValidationError, match="unknown task"):
            TaskPlan(
                objective_summary="Summarize the quarterly report.",
                tasks=[
                    SubTask(
                        task_id="task-1",
                        assigned_role=AgentRole.READER,
                        description="Fetch data",
                        depends_on=["task-9"],
                    ),
                ],
            )

    def test_self_dependency_rejected(self) -> None:
        with pytest.raises(ValidationError, match="cannot depend on itself"):
            TaskPlan(
                objective_summary="Summarize the quarterly report.",
                tasks=[
                    SubTask(
                        task_id="task-1",
                        assigned_role=AgentRole.READER,
                        description="Fetch data",
                        depends_on=["task-1"],
                    ),
                ],
            )

    def test_more_than_eight_tasks_rejected(self) -> None:
        tasks = [
            SubTask(task_id=f"task-{i}", assigned_role=AgentRole.COORDINATOR, description=f"Do {i}")
            for i in range(9)
        ]
        with pytest.raises(ValidationError):
            TaskPlan(objective_summary="Too many tasks.", tasks=tasks)

    def test_round_trip_serialization(self) -> None:
        plan = TaskPlan(
            objective_summary="Summarize the quarterly report.",
            tasks=[
                SubTask(
                    task_id="task-1",
                    assigned_role=AgentRole.READER,
                    description="Fetch",
                    retrieval_purpose=RetrievalPurpose.RESEARCH,
                ),
            ],
        )
        restored = TaskPlan.model_validate_json(plan.model_dump_json())
        assert restored == plan
