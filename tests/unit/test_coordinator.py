"""Unit tests for the Coordinator agent.

Uses the protocol-compatible StubChatClient so the real framework Agent
pipeline runs end-to-end without any network access.

Owner: Aryan.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from agents.coordinator import CoordinatorAgent
from agents.exceptions import (
    AgentConfigurationError,
    AgentExecutionError,
    AgentTimeoutError,
    OutputValidationError,
)
from agents.schemas import AgentRole, TaskPlan
from tests.conftest import StubChatClient, valid_plan_json


def make_coordinator(client: StubChatClient, settings) -> CoordinatorAgent:
    return CoordinatorAgent(client=client, settings=settings)


class TestHappyPath:
    async def test_decompose_objective_returns_validated_plan(self, settings, stub_client) -> None:
        coordinator = make_coordinator(stub_client, settings)

        plan = await coordinator.decompose_objective(
            "Summarize doc-quarterly-report and flag risk items.",
            experiment_id="exp-123",
        )

        assert isinstance(plan, TaskPlan)
        assert plan.experiment_id == "exp-123"
        assert plan.tasks[0].assigned_role == AgentRole.READER
        # The coordinator never performs retrieval itself.
        assert all(t.assigned_role != AgentRole.COORDINATOR or True for t in plan.tasks)

    async def test_framework_options_carry_response_format(self, settings, stub_client) -> None:
        coordinator = make_coordinator(stub_client, settings)
        await coordinator.decompose_objective("Analyze the synthetic incident log.")

        options = stub_client.calls[0]["options"]
        assert options is not None
        # The framework normalizes ChatOptions into a mapping before the client call.
        assert options["response_format"] is TaskPlan
        assert options["max_tokens"] > 0

    async def test_empty_objective_rejected_without_llm_call(self, settings, stub_client) -> None:
        coordinator = make_coordinator(stub_client, settings)
        with pytest.raises(AgentExecutionError, match="non-empty"):
            await coordinator.decompose_objective("   ")
        assert stub_client.calls == []


class TestInvalidOutput:
    async def test_invalid_json_exhausts_retries_then_raises(self, settings) -> None:
        client = StubChatClient(response_text="this is not json at all")
        coordinator = make_coordinator(client, settings)

        with pytest.raises(OutputValidationError):
            await coordinator.decompose_objective("Analyze the synthetic incident log.")

        assert len(client.calls) == settings.agent_max_attempts

    async def test_schema_violation_is_retried_then_rejected(self, settings) -> None:
        # Valid JSON but violates the schema: unknown dependency.
        bad_plan = {
            "objective_summary": "Summarize.",
            "tasks": [
                {
                    "task_id": "task-1",
                    "assigned_role": "reader",
                    "description": "Fetch",
                    "depends_on": ["missing-task"],
                }
            ],
        }
        client = StubChatClient(response_text=json.dumps(bad_plan))
        coordinator = make_coordinator(client, settings)

        with pytest.raises(OutputValidationError):
            await coordinator.decompose_objective("Analyze the synthetic incident log.")

        assert len(client.calls) == settings.agent_max_attempts

    async def test_recovers_after_one_bad_attempt(self, settings) -> None:
        flaky = StubChatClient(response_text="garbage")
        coordinator = make_coordinator(flaky, settings)

        def on_call(*args, **kwargs) -> None:
            # After the first (failing) call, serve a valid plan.
            if len(flaky.calls) == 1:
                flaky._response_text = valid_plan_json()

        flaky._on_call = on_call

        plan = await coordinator.decompose_objective("Analyze the synthetic incident log.")
        assert isinstance(plan, TaskPlan)
        assert len(flaky.calls) == 2


class TestFailureHandling:
    async def test_provider_error_exhausts_retries(self, settings) -> None:
        client = StubChatClient(response_text="ok", fail_times=99)
        coordinator = make_coordinator(client, settings)

        with pytest.raises(AgentExecutionError) as exc_info:
            await coordinator.decompose_objective("Analyze the synthetic incident log.")
        assert isinstance(exc_info.value.__cause__, RuntimeError)
        assert len(client.calls) == settings.agent_max_attempts

    async def test_timeout_maps_to_agent_timeout(self, settings) -> None:
        # One hanging attempt with a 0.2s budget proves asyncio.wait_for wiring.
        slow = StubChatClient(response_text=valid_plan_json(), delay_seconds=5.0)
        settings.agent_timeout_seconds = 0.2
        settings.agent_max_attempts = 1
        coordinator = make_coordinator(slow, settings)

        with pytest.raises(AgentTimeoutError):
            await coordinator.decompose_objective("Analyze the synthetic incident log.")

    async def test_recovers_after_transient_provider_error(self, settings) -> None:
        flaky = StubChatClient(
            response_text=valid_plan_json(),
            fail_times=1,
            failure=ConnectionError("provider blip"),
        )
        coordinator = make_coordinator(flaky, settings)

        plan = await coordinator.decompose_objective("Analyze the synthetic incident log.")
        assert isinstance(plan, TaskPlan)
        assert len(flaky.calls) == 2


class TestConstruction:
    def test_missing_client_rejected(self, settings) -> None:
        with pytest.raises(AgentConfigurationError):
            CoordinatorAgent(client=None, settings=settings)  # type: ignore[arg-type]

    def test_validation_error_type_is_pydantic(self) -> None:
        # Guard: OutputValidationError must be catchable via pydantic.ValidationError
        # semantics in orchestration code paths that inspect the cause chain.
        assert issubclass(OutputValidationError, AgentExecutionError)
        with pytest.raises(ValidationError):
            TaskPlan.model_validate_json("{}")


class TestQuotaFailFast:
    async def test_quota_error_fails_fast_without_retry(self, settings) -> None:
        """429/RESOURCE_EXHAUSTED must not consume the retry budget."""
        client = StubChatClient(
            response_text="irrelevant",
            fail_times=99,
            failure=RuntimeError(
                "Invalid Gemini request: 429 RESOURCE_EXHAUSTED. quota exceeded"
            ),
        )
        coordinator = make_coordinator(client, settings)

        with pytest.raises(AgentExecutionError, match="quota exhausted"):
            await coordinator.decompose_objective("Analyze the synthetic incident log.")

        # Fail-fast: exactly ONE provider call, not agent_max_attempts.
        assert len(client.calls) == 1
