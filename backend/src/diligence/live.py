"""Live AG-UI event hub: fans workflow activity out to connected web clients.

Producers
* :class:`~diligence.observability.EventBus` (persisted workflow events) -> ``CUSTOM case_event``,
  workflow stages -> ``STEP_STARTED`` / ``STEP_FINISHED``, case state -> ``STATE_SNAPSHOT``;
* every agent run (:func:`diligence.roles.runner.run_agent`) -> ``SUBAGENT_STARTED`` /
  ``SUBAGENT_FINISHED`` around the agent's own AG-UI stream (text, reasoning, tool calls),
  translated by the official ``ag_ui_openai_agents`` integration and tagged with its
  ``subagent_run_id``.

Clients may connect at any time (mid-run, after a reload). Each subscription therefore keeps
its own view of open windows: it receives synthetic ``SUBAGENT_STARTED`` / ``STEP_STARTED``
for work already in progress and drops continuation events (content, args, end) of windows
it never saw start, so the AG-UI event-sequence rules hold for every client.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    ReasoningEndEvent,
    ReasoningMessageEndEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    TextMessageEndEvent,
    ToolCallEndEvent,
)

log = logging.getLogger(__name__)

# Event kinds that change what the case overview shows -> push a fresh state snapshot.
STATEFUL_KINDS = {
    "case_created", "stage", "scope_ready", "report_drafted", "report_ready", "interrupt", "human", "run",
    "error", "task_created", "task_started", "task_done", "task_closed", "published", "supervisor", "progress",
    "board", "user_question", "reference",
}

_START_ID = {  # event type -> attribute holding the window id it opens
    EventType.TEXT_MESSAGE_START: "message_id",
    EventType.TOOL_CALL_START: "tool_call_id",
    EventType.REASONING_START: "message_id",
    EventType.REASONING_MESSAGE_START: "message_id",
}
_END_OF = {  # end event -> (attribute, kind of window it closes)
    EventType.TEXT_MESSAGE_END: ("message_id", EventType.TEXT_MESSAGE_START),
    EventType.TOOL_CALL_END: ("tool_call_id", EventType.TOOL_CALL_START),
    EventType.REASONING_MESSAGE_END: ("message_id", EventType.REASONING_MESSAGE_START),
    EventType.REASONING_END: ("message_id", EventType.REASONING_START),
}
_CONT_ID = {  # continuation / end events -> attribute that must refer to a seen window
    EventType.TEXT_MESSAGE_CONTENT: "message_id",
    EventType.TEXT_MESSAGE_END: "message_id",
    EventType.TOOL_CALL_ARGS: "tool_call_id",
    EventType.TOOL_CALL_END: "tool_call_id",
    EventType.TOOL_CALL_RESULT: "tool_call_id",
    EventType.REASONING_MESSAGE_CONTENT: "message_id",
    EventType.REASONING_MESSAGE_END: "message_id",
    EventType.REASONING_END: "message_id",
    EventType.REASONING_ENCRYPTED_VALUE: "entity_id",
}


@dataclass
class RunEnded:
    """Internal sentinel published when a case's background run stops."""

    outcome: dict[str, Any]


@dataclass
class Subscription:
    case_id: str
    queue: asyncio.Queue
    loop: asyncio.AbstractEventLoop
    seen: set[str] = field(default_factory=set)        # window ids (message / tool call / reasoning)
    subagents: set[str] = field(default_factory=set)
    steps: set[tuple[str, str]] = field(default_factory=set)
    # windows opened and not yet closed: (start type, id) -> subagent id
    open: dict[tuple[Any, str], str] = field(default_factory=dict)

    def admit(self, ev: Any) -> bool:
        if isinstance(ev, RunEnded):
            return True
        t = getattr(ev, "type", None)
        sub = getattr(ev, "subagent_run_id", None) or ""
        if t == EventType.SUBAGENT_STARTED:
            self.subagents.add(ev.subagent_run_id)
            return True
        if t in (EventType.SUBAGENT_FINISHED, EventType.SUBAGENT_ERROR):
            if ev.subagent_run_id not in self.subagents:
                return False
            self.subagents.discard(ev.subagent_run_id)
            return True
        if sub and sub not in self.subagents:
            return False
        if t == EventType.STEP_STARTED:
            self.steps.add((sub, ev.step_name))
            return True
        if t == EventType.STEP_FINISHED:
            key = (sub, ev.step_name)
            if key not in self.steps:
                return False
            self.steps.discard(key)
            return True
        if t in _START_ID:
            wid = getattr(ev, _START_ID[t])
            self.seen.add(wid)
            self.open[(t, wid)] = sub
            return True
        if t in _CONT_ID:
            if getattr(ev, _CONT_ID[t], None) not in self.seen:
                return False
            if t in _END_OF:
                attr, start = _END_OF[t]
                self.open.pop((start, getattr(ev, attr)), None)
            return True
        return True

    def closing_events(self) -> list[BaseEvent]:
        """Events that close everything still open for this client (before RUN_FINISHED)."""
        out: list[BaseEvent] = []
        order = (EventType.TOOL_CALL_START, EventType.TEXT_MESSAGE_START, EventType.REASONING_MESSAGE_START,
                 EventType.REASONING_START)
        makers = {
            EventType.TOOL_CALL_START: lambda i, s: ToolCallEndEvent(tool_call_id=i, subagent_run_id=s or None),
            EventType.TEXT_MESSAGE_START: lambda i, s: TextMessageEndEvent(message_id=i, subagent_run_id=s or None),
            EventType.REASONING_MESSAGE_START: lambda i, s: ReasoningMessageEndEvent(message_id=i,
                                                                                     subagent_run_id=s or None),
            EventType.REASONING_START: lambda i, s: ReasoningEndEvent(message_id=i, subagent_run_id=s or None),
        }
        for kind in order:
            for (t, wid), sub in list(self.open.items()):
                if t == kind:
                    out.append(makers[kind](wid, sub))
        self.open.clear()
        for sub, name in sorted(self.steps, key=lambda x: (x[0] == "", x[0])):  # subagent steps first
            out.append(StepFinishedEvent(step_name=name, subagent_run_id=sub or None))
        self.steps.clear()
        for sid in sorted(self.subagents):
            out.append(SubagentFinishedEvent(subagent_run_id=sid))
        self.subagents.clear()
        return out


class LiveHub:
    def __init__(self) -> None:
        self._subs: dict[str, list[Subscription]] = defaultdict(list)
        self._lock = threading.Lock()
        self._active_subagents: dict[str, dict[str, SubagentStartedEvent]] = defaultdict(dict)
        self._stage: dict[str, str] = {}
        self.state_fn: Callable[[str], dict] | None = None   # case_id -> state snapshot (set by the API)

    # ------------------------------------------------------------ subscriptions
    def subscribe(self, case_id: str) -> Subscription:
        sub = Subscription(case_id, asyncio.Queue(maxsize=5000), asyncio.get_running_loop())
        with self._lock:
            self._subs[case_id].append(sub)
            preamble: list[BaseEvent] = []
            if stage := self._stage.get(case_id):
                preamble.append(StepStartedEvent(step_name=stage))
            preamble.extend(self._active_subagents[case_id].values())
        for ev in preamble:
            if sub.admit(ev):
                sub.queue.put_nowait(ev)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            if sub in self._subs.get(sub.case_id, []):
                self._subs[sub.case_id].remove(sub)

    def has_listeners(self, case_id: str) -> bool:
        return bool(self._subs.get(case_id))

    # ------------------------------------------------------------ publishing
    def publish(self, case_id: str | None, ev: Any) -> None:
        if not case_id:
            return
        t = getattr(ev, "type", None)
        with self._lock:
            if t == EventType.SUBAGENT_STARTED:
                self._active_subagents[case_id][ev.subagent_run_id] = ev
            elif t in (EventType.SUBAGENT_FINISHED, EventType.SUBAGENT_ERROR):
                self._active_subagents[case_id].pop(ev.subagent_run_id, None)
            subs = list(self._subs.get(case_id, []))
        for sub in subs:
            self._deliver(sub, ev)

    @staticmethod
    def _deliver(sub: Subscription, ev: Any) -> None:
        def put() -> None:
            if not sub.admit(ev):
                return
            try:
                sub.queue.put_nowait(ev)
            except asyncio.QueueFull:  # a stalled client must never block the workflow
                log.warning("live queue full for case %s; dropping event", sub.case_id)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is sub.loop:
            put()
        else:
            sub.loop.call_soon_threadsafe(put)

    # ------------------------------------------------------------ workflow bridge
    def on_case_event(self, event: dict[str, Any]) -> None:
        """EventBus listener: persisted workflow events -> AG-UI events."""
        case_id = event.get("case_id")
        if not case_id:
            return
        if event.get("kind") == "stage" and event.get("stage"):
            self.set_stage(case_id, event["stage"])
        self.publish(case_id, CustomEvent(name="case_event", value=event))
        if event.get("kind") in STATEFUL_KINDS:
            self.publish_state(case_id)

    def set_stage(self, case_id: str, stage: str | None) -> None:
        previous = self._stage.get(case_id)
        if previous == stage:
            return
        if previous:
            self.publish(case_id, StepFinishedEvent(step_name=previous))
        if stage:
            self._stage[case_id] = stage
            self.publish(case_id, StepStartedEvent(step_name=stage))
        else:
            self._stage.pop(case_id, None)

    def publish_state(self, case_id: str) -> None:
        if self.state_fn is None or not self.has_listeners(case_id):
            return
        try:
            self.publish(case_id, StateSnapshotEvent(snapshot=self.state_fn(case_id)))
        except Exception:  # noqa: BLE001 - state is best effort
            log.exception("state snapshot failed for %s", case_id)

    def publish_tokens(self, case_id: str, total: int) -> None:
        """Live token counter: a JSON-Patch STATE_DELTA on the case state (after every LLM response)."""
        if self.has_listeners(case_id):
            self.publish(case_id, StateDeltaEvent(delta=[{"op": "replace", "path": "/total_tokens", "value": total}]))

    def end_run(self, case_id: str, outcome: dict[str, Any]) -> None:
        self.set_stage(case_id, None)
        # Close agent windows a cancelled run left open.
        for sid in list(self._active_subagents.get(case_id, {})):
            self.publish(case_id, SubagentFinishedEvent(subagent_run_id=sid))
        self.publish_state(case_id)
        self.publish(case_id, RunEnded(outcome))
