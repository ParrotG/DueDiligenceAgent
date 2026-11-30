"""Background workflow runs, decoupled from HTTP connections.

One asyncio task per case drives :meth:`Orchestrator.advance` until the case needs a human,
pauses, fails or finishes. Web clients attach to the live hub to watch it; closing the browser
never stops the work. A run that dies with the server is simply resumed later: every stage
result is persisted.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..storage.store import CaseStatus as S
from ..workflow.orchestrator import ACTIONS, Orchestrator, Outcome

log = logging.getLogger(__name__)

WAITING = {S.AWAIT_BRIEF: "confirm_brief", S.AWAIT_PLAN: "approve_plan", S.AWAIT_REVIEW: "review_report"}


class Busy(RuntimeError):
    pass


def outcome_dict(out: Outcome) -> dict[str, Any]:
    if out.interrupt is not None:
        i = out.interrupt
        return {"type": "interrupt", "status": out.status,
                "interrupt": {"id": i.id, "kind": i.kind, "actions": i.actions, "payload": i.payload}}
    return {"type": "success", "status": out.status, "paused": out.paused, "message": out.message}


class RunManager:
    def __init__(self, services):
        self.services = services
        self._tasks: dict[str, asyncio.Task] = {}
        self._pause: set[str] = set()
        self.last_outcome: dict[str, dict[str, Any]] = {}

    # ---------------------------------------------------------------- queries
    def active(self, case_id: str) -> bool:
        task = self._tasks.get(case_id)
        return task is not None and not task.done()

    def pausing(self, case_id: str) -> bool:
        return case_id in self._pause

    def running_cases(self) -> list[str]:
        return [c for c in self._tasks if self.active(c)]

    def idle_outcome(self, case_id: str) -> dict[str, Any]:
        """Outcome describing a case nobody is working on right now."""
        store = self.services.store
        case = store.get_case(case_id)
        if case is None:
            return {"type": "error", "message": f"unknown case {case_id}"}
        pending = store.pending_interrupt(case_id)
        if pending and case["status"] in WAITING:
            return {"type": "interrupt", "status": case["status"],
                    "interrupt": {"id": pending["id"], "kind": pending["kind"], "actions": ACTIONS[pending["kind"]],
                                  "payload": pending["payload"]}}
        last = self.last_outcome.get(case_id)
        if last and last.get("type") in ("error", "cancelled"):
            return last
        return {"type": "success", "status": case["status"], "paused": case["status"] not in (S.DONE, *WAITING),
                "message": "investigation complete" if case["status"] == S.DONE else "idle"}

    # ---------------------------------------------------------------- control
    def start(self, case_id: str, response: dict[str, Any] | None = None) -> None:
        if self.active(case_id):
            raise Busy(f"case {case_id} is already running")
        case = self.services.store.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        if response is None and case["status"] == S.DONE:
            raise ValueError("case is complete")
        self._pause.discard(case_id)
        self.last_outcome.pop(case_id, None)
        self._tasks[case_id] = asyncio.create_task(self._drive(case_id, response), name=f"case-{case_id}")

    def pause(self, case_id: str) -> bool:
        if not self.active(case_id):
            return False
        self._pause.add(case_id)
        self.services.events.emit(case_id, "run", "pause requested: stopping after the current stage",
                                  agent="web", data={"pausing": True})
        return True

    def cancel(self, case_id: str) -> bool:
        task = self._tasks.get(case_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self, case_id: str) -> dict[str, Any]:
        """Wait for the case's current run (tests / CLI helpers)."""
        task = self._tasks.get(case_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        return self.last_outcome.get(case_id) or self.idle_outcome(case_id)

    # ---------------------------------------------------------------- worker
    async def _drive(self, case_id: str, response: dict[str, Any] | None) -> None:
        services = self.services
        options = services.store.get_meta(case_id).get("options") or {}
        orch = Orchestrator(services, auto=bool(options.get("auto")), pause_check=lambda: case_id in self._pause)
        services.events.emit(case_id, "run", "run started" + (" (with reviewer decision)" if response else ""),
                             agent="web", data={"running": True})
        outcome: dict[str, Any]
        try:
            out = await orch.advance(case_id, response)
            outcome = outcome_dict(out)
        except asyncio.CancelledError:
            outcome = {"type": "cancelled", "message": "run cancelled by the user"}
            services.events.emit(case_id, "run", "run cancelled", agent="web", data={"cancelled": True})
        except Exception as exc:  # noqa: BLE001 - reported to the client, case stays resumable
            log.exception("workflow run failed for %s", case_id)
            outcome = {"type": "error", "message": f"{type(exc).__name__}: {exc}"[:800]}
            services.events.emit(case_id, "error", f"run failed: {type(exc).__name__}: {exc}"[:800], agent="web")
        finally:
            self._pause.discard(case_id)
        self.last_outcome[case_id] = outcome
        self._tasks.pop(case_id, None)
        services.live.end_run(case_id, outcome)
