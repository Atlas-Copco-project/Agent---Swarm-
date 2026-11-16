"""Shared pytest fixtures.

The :class:`StubChatClient` implements the Microsoft Agent Framework's
``SupportsChatGetResponse`` protocol (see agent_framework._clients) so unit
tests exercise the real ``Agent`` pipeline without network access or API keys.

Owner: Aryan (agent infrastructure).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from agent_framework import (
    BaseChatClient,
    ChatResponse,
    Content,
    FunctionInvocationLayer,
    Message,
)

from config import Settings


class StubChatClient:
    """Deterministic in-memory chat client for tests.

    Returns a canned assistant message. Mirrors the protocol documented in
    ``SupportsChatGetResponse``: ``additional_properties`` attribute plus an
    async ``get_response`` returning a ``ChatResponse``.
    """

    additional_properties: dict[str, Any]

    def __init__(
        self,
        response_text: str = "ok",
        *,
        delay_seconds: float = 0.0,
        on_call: Callable[[Sequence[Message], dict[str, Any]], None] | None = None,
        fail_times: int = 0,
        failure: Exception | None = None,
    ) -> None:
        self.additional_properties = {}
        self._response_text = response_text
        self._delay_seconds = delay_seconds
        self._on_call = on_call
        self._fail_times = fail_times
        self._failure = failure or RuntimeError("stub provider failure")
        self.calls: list[dict[str, Any]] = []

    async def get_response(
        self,
        messages: Sequence[Message],
        *,
        stream: bool = False,
        options: Any = None,
        **kwargs: Any,
    ) -> ChatResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "stream": stream,
                "options": options,
            }
        )
        # Snapshot the text BEFORE invoking on_call so callbacks that mutate
        # the canned response only affect subsequent calls.
        response_text = self._response_text
        if self._on_call is not None:
            self._on_call(messages, {"options": options})
        if stream:
            raise NotImplementedError("StubChatClient supports non-streaming only")
        if self._fail_times > 0:
            self._fail_times -= 1
            raise self._failure
        if self._delay_seconds > 0:
            import asyncio

            await asyncio.sleep(self._delay_seconds)
        return ChatResponse(
            messages=[Message(role="assistant", contents=[response_text])],
            response_id=f"stub-{len(self.calls)}",
        )


def valid_plan_json() -> str:
    """A TaskPlan payload that passes schema validation."""
    import json

    return json.dumps(
        {
            "objective_summary": "Summarize the synthetic quarterly report and its risk notes.",
            "tasks": [
                {
                    "task_id": "task-1",
                    "assigned_role": "reader",
                    "description": "Retrieve document doc-quarterly-report for analysis.",
                    "depends_on": [],
                    "target_resource_id": "doc-quarterly-report",
                    "retrieval_purpose": "research",
                },
                {
                    "task_id": "task-2",
                    "assigned_role": "analyst",
                    "description": "Analyze the retrieved quarterly report content.",
                    "depends_on": ["task-1"],
                },
            ],
            "notes": "Simple two-step retrieval and analysis plan.",
        }
    )


@pytest.fixture()
def settings(tmp_path, monkeypatch) -> Settings:
    """Isolated settings per test: no .env leakage, fast retries, tiny timeout."""
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    return Settings(
        llm_provider="openai",
        llm_model="stub-model",
        llm_api_key="stub-key",
        agent_timeout_seconds=5.0,
        agent_max_attempts=3,
        _env_file=None,
    )


@pytest.fixture()
def stub_client() -> StubChatClient:
    return StubChatClient(response_text=valid_plan_json())


class ScriptedChatClient(FunctionInvocationLayer, BaseChatClient):
    """Chat client that replays a fixed sequence of responses.

    Composed like a real provider client (FunctionInvocationLayer over
    BaseChatClient) so the framework's REAL function-invocation loop runs:
    the first scripted response contains a function_call content, the
    framework executes the registered tool, then calls the inner client again
    and receives the next scripted (final) response.
    """

    def __init__(self, responses: Sequence[ChatResponse]) -> None:
        super().__init__()
        self._responses = list(responses)
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    async def _inner_get_response(
        self,
        *,
        messages: Sequence[Message],
        stream: bool,
        options: Any = None,
        **kwargs: Any,
    ) -> ChatResponse:
        self.calls.append({"messages": list(messages), "options": options, "stream": stream})
        if stream:
            raise NotImplementedError("ScriptedChatClient supports non-streaming only")
        if self._index >= len(self._responses):
            raise AssertionError("ScriptedChatClient exhausted its scripted responses")
        response = self._responses[self._index]
        self._index += 1
        return response


def function_call_response(tool_name: str, arguments: dict[str, Any]) -> ChatResponse:
    """An assistant message that asks to call ``tool_name``."""
    return ChatResponse(
        messages=[
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id="call-1", name=tool_name, arguments=arguments
                    )
                ],
            )
        ],
        response_id="scripted-call",
    )


def text_response(text: str) -> ChatResponse:
    return ChatResponse(messages=[Message(role="assistant", contents=[text])], response_id="scripted-final")


def tool_denial_json(reason: str) -> str:
    return json.dumps(
        {
            "decision": "DENIED",
            "reason": reason,
            "resource_id": "doc-personnel-records",
            "document_title": None,
            "content": None,
        }
    )
