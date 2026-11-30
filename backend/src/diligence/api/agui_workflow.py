"""AG-UI endpoint for the investigation workflow (``POST /api/agui/workflow``).

One AG-UI *run* = one attachment to a case (``thread_id`` = case id):

* ``RUN_STARTED`` -> ``STATE_SNAPSHOT`` (case state) -> replay of persisted workflow events newer
  than ``forwardedProps.after_seq`` as ``CUSTOM case_event`` (lets a reloaded page catch up);
* if the request carries ``resume`` entries, the reviewer's decision for the open checkpoint is
  applied and the case continues in the background; ``forwardedProps.command = "start"``
  continues an idle case;
* while the case's background run is active, live events stream through: workflow stages as
  ``STEP_*``, every agent run as ``SUBAGENT_*`` with its text / reasoning / tool-call events;
* the run finishes when the background run stops: ``RUN_FINISHED`` with
  ``outcome.type = "interrupt"`` (a workflow checkpoint, carrying a ``response_schema``),
  ``"success"`` (paused / complete) or ``"cancelled"``; failures end with ``RUN_ERROR``.

The background run never depends on this connection: closing the page only detaches.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
)
from ag_ui.core import RunFinishedCancelledOutcome, RunFinishedInterruptOutcome, RunFinishedSuccessOutcome
from ag_ui.encoder import EventEncoder
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..live import RunEnded
from .runs import WAITING, Busy
from .state import case_state, to_agui_interrupt

log = logging.getLogger(__name__)
router = APIRouter()
HEARTBEAT_S = 15.0


def event_row(row: dict[str, Any]) -> dict[str, Any]:
    data = row.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {"raw": data}
    return {"id": row["id"], "case_id": row["case_id"], "ts": row.get("ts", ""), "kind": row["kind"],
            "message": row["message"], "stage": row.get("stage", ""), "agent": row.get("agent", ""),
            "data": data or {}}


def finished(case_id: str, run_id: str, outcome: dict[str, Any]) -> BaseEvent:
    t = outcome.get("type")
    if t == "error":
        return RunErrorEvent(message=outcome.get("message") or "run failed", code="workflow_error")
    if t == "interrupt":
        return RunFinishedEvent(thread_id=case_id, run_id=run_id, outcome=RunFinishedInterruptOutcome(
            type="interrupt", interrupts=[to_agui_interrupt(case_id, outcome["interrupt"])]))
    if t == "cancelled":
        return RunFinishedEvent(thread_id=case_id, run_id=run_id, outcome=RunFinishedCancelledOutcome(type="cancelled"),
                                result={"message": outcome.get("message", "")})
    return RunFinishedEvent(thread_id=case_id, run_id=run_id, outcome=RunFinishedSuccessOutcome(type="success"),
                            result={k: v for k, v in outcome.items() if k != "type"})


async def workflow_events(app_state, run_input: RunAgentInput, request: Request | None = None) -> AsyncIterator[BaseEvent]:
    services, runs = app_state.services, app_state.runs
    case_id, run_id = run_input.thread_id, run_input.run_id
    props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    yield RunStartedEvent(thread_id=case_id, run_id=run_id)
    if services.store.get_case(case_id) is None:
        yield RunErrorEvent(message=f"unknown case {case_id}", code="not_found")
        return
    sub = services.live.subscribe(case_id)
    try:
        yield StateSnapshotEvent(snapshot=case_state(services, runs, case_id))
        after = props.get("after_seq")
        if after is not None:
            for row in services.store.list_events(case_id, after_id=int(after), limit=5000):
                yield CustomEvent(name="case_event", value=event_row(row))

        error = _apply_request(services, runs, case_id, run_input, props)
        if error:
            yield RunErrorEvent(message=error, code="rejected")
            return

        if not runs.active(case_id):
            yield StateSnapshotEvent(snapshot=case_state(services, runs, case_id))
            yield finished(case_id, run_id, runs.idle_outcome(case_id))
            return

        outcome: dict[str, Any] | None = None
        while outcome is None:
            try:
                ev = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_S)
            except asyncio.TimeoutError:
                if request is not None and await request.is_disconnected():
                    return
                yield CustomEvent(name="heartbeat", value={"running": runs.active(case_id)})
                if not runs.active(case_id) and sub.queue.empty():
                    outcome = runs.idle_outcome(case_id)
                continue
            if isinstance(ev, RunEnded):
                outcome = ev.outcome
                break
            yield ev
        for ev in sub.closing_events():
            yield ev
        yield StateSnapshotEvent(snapshot=case_state(services, runs, case_id))
        yield finished(case_id, run_id, outcome)
    finally:
        services.live.unsubscribe(sub)


def _apply_request(services, runs, case_id: str, run_input: RunAgentInput, props: dict) -> str | None:
    """Apply resume entries / commands. Returns an error message, or None."""
    resume = run_input.resume or []
    try:
        if resume:
            if runs.active(case_id):
                return "the case is running; wait for the next checkpoint"
            entry = resume[0]
            if entry.status != "resolved":
                return None  # cancelled answer: the checkpoint stays open
            pending = services.store.pending_interrupt(case_id)
            case = services.store.get_case(case_id)
            if pending is None or case["status"] not in WAITING or str(pending["id"]) != str(entry.interrupt_id):
                return f"interrupt {entry.interrupt_id} is not the open checkpoint of this case"
            payload = entry.payload if isinstance(entry.payload, dict) else {}
            if not payload.get("action"):
                return "resume payload needs an 'action'"
            runs.start(case_id, payload)
        elif props.get("command") == "start" and not runs.active(case_id):
            case = services.store.get_case(case_id)
            if case["status"] in WAITING:
                return None  # nothing to run: waiting for a decision
            runs.start(case_id)
    except Busy as exc:
        return str(exc)
    except ValueError as exc:
        return str(exc)
    return None


@router.post("/api/agui/workflow")
async def agui_workflow(run_input: RunAgentInput, request: Request) -> StreamingResponse:
    encoder = EventEncoder(accept=request.headers.get("accept"))

    async def stream():
        async for ev in workflow_events(request.app.state, run_input, request):
            yield encoder.encode(ev)

    return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
