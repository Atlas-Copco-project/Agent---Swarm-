"""Configurable LLM provider adapter.

Maps neutral AgentSwarm settings (``LLM_PROVIDER``, ``LLM_MODEL`` ...) to the
concrete Microsoft Agent Framework chat client. The rest of the codebase only
ever sees a client satisfying the framework's ``SupportsChatGetResponse``
protocol, so the provider can be swapped via configuration alone.

Adding a provider = one entry in ``_PROVIDER_FACTORIES``; no call-site changes.

Owner: Aryan (agent infrastructure) — changes require lead approval because
every agent depends on this module.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from agent_framework import SupportsChatGetResponse

from agents.exceptions import AgentConfigurationError
from config import Settings

logger = logging.getLogger(__name__)


def _build_gemini_client(settings: Settings) -> SupportsChatGetResponse:
    """Google Gemini (Developer API). Requires a Gemini API key."""
    from agent_framework.gemini import GeminiChatClient

    if not settings.llm_api_key:
        raise AgentConfigurationError(
            "LLM_PROVIDER=gemini requires LLM_API_KEY (a Google AI Studio key). "
            "Set it in your .env file (never commit the key)."
        )
    return GeminiChatClient(
        model=settings.llm_model,
        api_key=settings.llm_api_key,
    )


def _build_openai_client(settings: Settings) -> SupportsChatGetResponse:
    """OpenAI platform client (api.openai.com)."""
    from agent_framework.openai import OpenAIChatClient

    if not settings.llm_api_key:
        raise AgentConfigurationError(
            "LLM_PROVIDER=openai requires LLM_API_KEY. "
            "Set it in your .env file (never commit the key)."
        )
    return OpenAIChatClient(
        model=settings.llm_model,
        api_key=settings.llm_api_key,
    )


def _build_openai_compatible_client(settings: Settings) -> SupportsChatGetResponse:
    """Any endpoint speaking the OpenAI schema: OpenRouter, vLLM, LM Studio, ..."""
    from agent_framework.openai import OpenAIChatClient

    if not settings.llm_base_url:
        raise AgentConfigurationError(
            "LLM_PROVIDER=openai-compatible requires LLM_BASE_URL "
            "(e.g. https://openrouter.ai/api/v1)."
        )
    return OpenAIChatClient(
        model=settings.llm_model,
        api_key=settings.llm_api_key or "unused",
        base_url=settings.llm_base_url,
    )


def _build_ollama_client(settings: Settings) -> SupportsChatGetResponse:
    """Local Ollama server; the only provider that needs no API key."""
    from agent_framework.ollama import OllamaChatClient

    return OllamaChatClient(
        model=settings.llm_model,
        host=settings.llm_base_url or "http://localhost:11434",
    )


_PROVIDER_FACTORIES: dict[str, Callable[[Settings], SupportsChatGetResponse]] = {
    "gemini": _build_gemini_client,
    "openai": _build_openai_client,
    "openai-compatible": _build_openai_compatible_client,
    "ollama": _build_ollama_client,
}


def create_chat_client(settings: Settings) -> SupportsChatGetResponse:
    """Create the chat client configured by ``settings``.

    Raises:
        AgentConfigurationError: unknown provider or missing required settings.
    """
    factory = _PROVIDER_FACTORIES.get(settings.llm_provider)
    if factory is None:
        raise AgentConfigurationError(
            f"Unknown LLM_PROVIDER '{settings.llm_provider}'. "
            f"Supported: {', '.join(sorted(_PROVIDER_FACTORIES))}"
        )
    client = factory(settings)
    logger.info(
        "LLM client created",
        extra={"provider": settings.llm_provider, "model": settings.llm_model},
    )
    return client


def describe_client(client: Any) -> str:
    """Human-readable client identity for logs and diagnostics."""
    return type(client).__name__
