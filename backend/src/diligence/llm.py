"""LLM provider wiring for the OpenAI Agents SDK.

Any OpenAI-compatible endpoint works: configure ``llm.base_url`` / ``llm.model``
in ``config.toml`` and the key in ``.env.local`` (``DILIGENCE_LLM__API_KEY``).

Tracing: the SDK's default exporter uploads traces to the OpenAI platform. We
replace it with :class:`~diligence.observability.SqliteTraceProcessor` so traces
stay local (and work with non-OpenAI endpoints).
"""

from __future__ import annotations

import re
from typing import Any

from agents import (
    ModelSettings,
    set_default_openai_api,
    set_default_openai_client,
    set_trace_processors,
)
from agents.retry import ModelRetrySettings, retry_policies
from openai import AsyncOpenAI
from openai.types.shared import Reasoning

from .config import Settings

_configured = False


class LLMConfigError(RuntimeError):
    pass


class _IndexedToolCallStream:
    """Chat Completions stream that gives every streamed tool call its own ``index``.

    Gemini's OpenAI-compatible API streams parallel tool calls with ``index=None`` (each with its
    own id). The SDK groups tool-call deltas by index, so ``None`` -> 0 merged them into one call
    with concatenated arguments, which then failed and made the next request a 400. Deltas that
    carry an index (OpenAI, DeepSeek ...) pass through unchanged.
    """

    def __init__(self, stream: Any):
        self._stream = stream

    def __getattr__(self, name: str) -> Any:   # close(), response ... of the underlying stream
        return getattr(self._stream, name)

    async def __aiter__(self):
        ids: dict[int, dict[str, int]] = {}
        current: dict[int, int] = {}
        async for chunk in self._stream:
            for choice in getattr(chunk, "choices", None) or []:
                delta = getattr(choice, "delta", None)
                for tc in (getattr(delta, "tool_calls", None) or []) if delta is not None else []:
                    if tc.index is not None:
                        continue
                    seen = ids.setdefault(choice.index, {})
                    if tc.id:
                        current[choice.index] = seen.setdefault(tc.id, len(seen))
                    tc.index = current.get(choice.index, 0)
            yield chunk


class _IndexedToolCallCompletions:
    def __init__(self, completions: Any):
        self._completions = completions

    def __getattr__(self, name: str) -> Any:
        return getattr(self._completions, name)

    async def create(self, *args: Any, **kwargs: Any) -> Any:
        ret = await self._completions.create(*args, **kwargs)
        return _IndexedToolCallStream(ret) if kwargs.get("stream") else ret


def fix_streamed_tool_call_indexes(client: AsyncOpenAI) -> AsyncOpenAI:
    """Patch ``client.chat.completions`` with :class:`_IndexedToolCallStream` (in place)."""
    client.chat.completions = _IndexedToolCallCompletions(client.chat.completions)  # type: ignore[misc]
    return client


def configure_llm(settings: Settings, trace_processors: list | None = None) -> AsyncOpenAI:
    """Configure the SDK-wide default client (idempotent)."""
    global _configured
    api_key = settings.resolved_api_key()
    if not api_key:
        raise LLMConfigError(
            "No API key configured. Set DILIGENCE_LLM__API_KEY in .env.local at the project root."
        )
    if trace_processors is not None:
        set_trace_processors(trace_processors)
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=settings.llm.base_url or None,
        timeout=settings.llm.request_timeout_s,
        max_retries=settings.llm.max_retries,
    )
    fix_streamed_tool_call_indexes(client)
    set_default_openai_client(client, use_for_tracing=False)
    set_default_openai_api(settings.llm.api)
    _configured = True
    return client


def describe_error(exc: BaseException) -> str:
    """A readable one-line error, with the provider's own message for API errors.

    Some providers (Gemini's OpenAI-compatible endpoint) return the error body as a JSON *list*,
    so the OpenAI SDK's message is only "Error code: 400"; the reason (e.g. "Please pass a valid
    API key") would be lost in the UI.
    """
    import openai

    text = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, openai.APIStatusError):
        detail = ""
        try:
            body = exc.response.json()
            if isinstance(body, list) and body:
                body = body[0]
            err = body.get("error", body) if isinstance(body, dict) else {}
            detail = (err.get("message") or "") if isinstance(err, dict) else str(err)
        except Exception:  # noqa: BLE001 - not JSON
            detail = (exc.response.text or "")[:300]
        text = f"{type(exc).__name__}: HTTP {exc.status_code} from the model provider" + (f": {detail}" if detail else "")
        if exc.status_code in (400, 401, 403) and re.search(r"api.?key|credential|permission|unauthori", detail, re.I):
            text += " (check DILIGENCE_LLM__API_KEY in .env.local, then restart the backend)"
    return text


TRANSIENT_STATUSES = (408, 409, 429, 500, 502, 503, 504)


def model_retry(attempts: int) -> ModelRetrySettings:
    return ModelRetrySettings(
        max_retries=attempts,
        backoff={"initial_delay": 2.0, "max_delay": 30.0, "multiplier": 2.0, "jitter": True},
        policy=retry_policies.any(
            retry_policies.provider_suggested(),
            retry_policies.retry_after(),
            retry_policies.network_error(),
            retry_policies.http_status(TRANSIENT_STATUSES),
        ),
    )


def model_settings(settings: Settings, role: str = "", **overrides) -> ModelSettings:
    """Model settings for an agent role.

    Only explicitly configured values are sent, so providers that reject a parameter
    (e.g. ``temperature`` on reasoning models) keep working with the defaults:

    * ``temperature``       -> ``llm.temperature``
    * reasoning effort      -> ``llm.role_reasoning_effort.<role>`` or ``llm.reasoning_effort``
                               (Chat Completions: ``reasoning_effort``; Responses: ``reasoning.effort``)
    * provider extra fields -> ``llm.extra_body``
    * transient-error retries -> ``llm.retry_attempts`` (runner-managed, streaming-safe: a stream
                               is only retried before it has produced output)
    * ``include_usage``     -> always on: streamed Chat Completions only report token usage with
                               ``stream_options.include_usage``, which the SDK requests by default
                               for api.openai.com only (Gemini, DeepSeek ... would report 0)
    """
    llm = settings.llm
    kwargs: dict = {}
    if llm.temperature is not None:
        kwargs["temperature"] = llm.temperature
    if effort := llm.reasoning_effort_for(role):
        kwargs["reasoning"] = Reasoning(effort=effort)
    if llm.extra_body:
        kwargs["extra_body"] = dict(llm.extra_body)
    if llm.retry_attempts > 0:
        kwargs["retry"] = model_retry(llm.retry_attempts)
    if llm.api != "responses":
        kwargs["include_usage"] = True
    kwargs.update(overrides)
    return ModelSettings(**kwargs)
