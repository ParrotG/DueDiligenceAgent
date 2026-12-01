"""Observability: workflow event bus and a local SQLite trace processor.

* :class:`EventBus` persists human-readable workflow events (stage changes,
  tool calls, warnings) to ``events`` and fans them out to live subscribers
  (the CLI printer now, an SSE stream later).
* :class:`SqliteTraceProcessor` receives Agents SDK spans (agent runs, LLM
  generations, tool calls) and stores them in ``spans`` keyed by case id
  (passed as the trace ``group_id``).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from agents.tracing import Span, Trace, TracingProcessor

from .storage.store import CaseStore

log = logging.getLogger(__name__)

EventListener = Callable[[dict[str, Any]], None]


class EventBus:
    def __init__(self, store: CaseStore):
        self.store = store
        self._listeners: list[EventListener] = []

    def subscribe(self, listener: EventListener) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: EventListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def emit(
        self,
        case_id: str | None,
        kind: str,
        message: str,
        *,
        stage: str = "",
        agent: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        event_id = self.store.log_event(case_id, kind, message, stage=stage, agent=agent, data=data)
        from .storage.store import utcnow

        event = {
            "id": event_id, "case_id": case_id, "ts": utcnow(), "kind": kind, "message": message,
            "stage": stage, "agent": agent, "data": data or {},
        }
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # a broken listener must never break the workflow
                log.exception("event listener failed")


class SqliteTraceProcessor(TracingProcessor):
    def __init__(self, store: CaseStore):
        self.store = store
        self._trace_case: dict[str, str | None] = {}

    def on_trace_start(self, trace: Trace) -> None:
        exported = trace.export() or {}
        self._trace_case[trace.trace_id] = exported.get("group_id")

    def on_trace_end(self, trace: Trace) -> None:
        self._trace_case.pop(trace.trace_id, None)

    def on_span_start(self, span: Span[Any]) -> None:
        return None

    def on_span_end(self, span: Span[Any]) -> None:
        try:
            exported = span.export() or {}
            data = exported.get("span_data") or {}
            kind = data.get("type", "unknown")
            name = data.get("name") or kind
            self.store.save_span(
                {
                    "span_id": span.span_id,
                    "trace_id": span.trace_id,
                    "parent_id": span.parent_id,
                    "case_id": self._trace_case.get(span.trace_id),
                    "kind": kind,
                    "name": str(name),
                    "started_at": span.started_at,
                    "ended_at": span.ended_at,
                    "data": json.dumps(data, ensure_ascii=False, default=str)[:20000],
                    "error": json.dumps(span.error, default=str) if span.error else None,
                }
            )
        except Exception:
            log.exception("failed to persist span")

    def shutdown(self) -> None:
        return None

    def force_flush(self) -> None:
        return None
