"""Unit tests for the LLM provider adapter.

These tests verify configuration mapping and error handling only; they never
contact a real provider.

Owner: Aryan.
"""

from __future__ import annotations

import pytest

from agents.exceptions import AgentConfigurationError
from agents.llm_provider import create_chat_client, describe_client
from config import Settings


class TestCreateChatClient:
    def test_gemini_requires_api_key(self, settings) -> None:
        settings.llm_provider = "gemini"
        settings.llm_api_key = None
        with pytest.raises(AgentConfigurationError, match="LLM_API_KEY"):
            create_chat_client(settings)

    def test_gemini_client_created(self, settings) -> None:
        settings.llm_provider = "gemini"
        settings.llm_api_key = "stub-gemini-key"
        client = create_chat_client(settings)
        assert describe_client(client) == "GeminiChatClient"

    def test_openai_requires_api_key(self, monkeypatch) -> None:
        settings = Settings(llm_provider="openai", llm_api_key=None, _env_file=None)
        with pytest.raises(AgentConfigurationError, match="LLM_API_KEY"):
            create_chat_client(settings)

    def test_openai_client_created(self, settings) -> None:
        settings.llm_api_key = "stub-key"
        client = create_chat_client(settings)
        assert describe_client(client) == "OpenAIChatClient"

    def test_openai_compatible_requires_base_url(self, settings) -> None:
        settings.llm_provider = "openai-compatible"
        settings.llm_base_url = None
        with pytest.raises(AgentConfigurationError, match="LLM_BASE_URL"):
            create_chat_client(settings)

    def test_openai_compatible_client_created(self, settings) -> None:
        settings.llm_provider = "openai-compatible"
        settings.llm_base_url = "https://example.invalid/v1"
        client = create_chat_client(settings)
        assert describe_client(client) == "OpenAIChatClient"

    def test_unknown_provider_rejected(self, settings) -> None:
        settings.llm_provider = "skynet"
        with pytest.raises(AgentConfigurationError, match="Unknown LLM_PROVIDER"):
            create_chat_client(settings)

    def test_provider_validation_rejects_bad_value(self) -> None:
        with pytest.raises(ValueError, match="LLM_PROVIDER"):
            Settings(llm_provider="langchain", _env_file=None)
