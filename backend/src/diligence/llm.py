"""LLM provider wiring for the OpenAI Agents SDK.

Any OpenAI-compatible endpoint works: configure ``llm.base_url`` / ``llm.model``
in ``config.toml`` and the key in ``.env.local`` (``DILIGENCE_LLM__API_KEY``).

Tracing: the SDK's default exporter uploads traces to the OpenAI platform. We
replace it with :class:`~diligence.observability.SqliteTraceProcessor` so traces
stay local (and work with non-OpenAI endpoints).
"""

from __future__ import annotations

from agents import (
    ModelSettings,
    set_default_openai_api,
    set_default_openai_client,
    set_trace_processors,
)
from openai import AsyncOpenAI

from .config import Settings

_configured = False


class LLMConfigError(RuntimeError):
    pass


def configure_llm(settings: Settings, trace_processors: list | None = None) -> AsyncOpenAI:
    """Configure the SDK-wide default client (idempotent)."""
    global _configured
    api_key = settings.resolved_api_key()
    if not api_key:
        raise LLMConfigError(
            "No API key configured. Set DILIGENCE_LLM__API_KEY in .env.local at the project root."
        )
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=settings.llm.base_url or None,
        timeout=settings.llm.request_timeout_s,
        max_retries=settings.llm.max_retries,
    )
    set_default_openai_client(client, use_for_tracing=False)
    set_default_openai_api(settings.llm.api)
    if trace_processors is not None:
        set_trace_processors(trace_processors)
    _configured = True
    return client


def model_settings(settings: Settings, **overrides) -> ModelSettings:
    """Default model settings for an agent; temperature only when configured."""
    kwargs = {}
    if settings.llm.temperature is not None:
        kwargs["temperature"] = settings.llm.temperature
    kwargs.update(overrides)
    return ModelSettings(**kwargs)
