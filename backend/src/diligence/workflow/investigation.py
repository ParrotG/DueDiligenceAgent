"""The investigation loop: supervisor rounds, parallel research tasks and reviews.

::

    ┌─► supervisor round (board + news) ── spawns / closes tasks, writes answers & claims
    │        │ next = review / finish ──► reviewer (tasks keep running) ── finish blocked? ─┐
    │        ▼                                                                             │
    │   start queued tasks (parallel slots)                                                │
    │   wait for a task to finish ──► its report becomes news                              │
    └──────────────────────────────────────────────────────────────────────────────────────┘

The loop is bounded by ``supervisor_max_rounds`` (``max_research_tasks`` guides the supervisor), the
per-agent turn/search/fetch caps of the case's depth preset and, optionally, the case's token budget
(see :mod:`.budget`). The user can wrap up at any time: running research is stopped, the supervisor
settles its answers in one last round and the report is written from what exists.

The loop state (round, the supervisor's plan, undelivered news) lives in the case meta, so a
stopped or crashed run resumes where it left off; tasks that were running are restarted.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from ..roles.board import task_report_block
from ..roles.research import run_research
from ..roles.reviewer import run_review
from ..roles.supervisor import run_supervisor_round
from ..schemas import ReviewRecord
from .budget import budget_state

STATE_KEY = "investigation"
POLL_S = 2.0      # while research runs: how often closures, wrap-up and the budget are checked


class Investigation:
    def __init__(self, services, case_id: str, *, emit: Callable[..., None],
                 pause_check: Callable[[], bool] = lambda: False):
        self.services = services
        self.store = services.store
        self.case_id = case_id
        self.emit = emit
        self.pause_check = pause_check
        self.running: dict[str, asyncio.Task] = {}

    @property
    def wf(self):
        """The case's workflow settings (depth preset, budget), re-read so that changes apply at once."""
        return self.services.workflow_for(self.case_id)

    # ------------------------------------------------------------------ state
    def state(self) -> dict[str, Any]:
        st = dict(self.store.get_meta(self.case_id).get(STATE_KEY) or {})
        st.setdefault("round", 0)
        st.setdefault("plan", "")
        st.setdefault("news", [])
        st.setdefault("since_review", 0)
        st.setdefault("finish_reviews", 0)
        st.setdefault("idle", 0)
        return st

    def save(self, st: dict[str, Any]) -> None:
        self.store.update_meta(self.case_id, **{STATE_KEY: st})

    def add_news(self, text: str) -> None:
        st = self.state()
        st["news"].append(text)
        self.save(st)

    # ------------------------------------------------------------------ loop
    async def run(self) -> str:
        """Run until the supervisor finishes ("finish") or the run is paused ("paused")."""
        for t in self.store.list_tasks(self.case_id, status="running"):  # interrupted earlier
            self.store.update_task(self.case_id, t["id"], status="pending")
        try:
            return await self._loop()
        except BaseException:
            for task_id, fut in self.running.items():
                fut.cancel()
                self.store.update_task(self.case_id, task_id, status="pending")
            raise

    def _stop_reason(self) -> str | None:
        """'exhausted' (budget used up), 'wrap_up' (the user asked to wrap up) or None."""
        b = budget_state(self.services, self.case_id)
        if b.phase == "exhausted":
            return "exhausted"
        return "wrap_up" if b.requested else None

    async def _loop(self) -> str:
        while True:
            stop = self._stop_reason()
            if stop == "exhausted":
                b = budget_state(self.services, self.case_id)
                self.emit("warning", f"token budget used up ({b.used:,} of {b.budget:,}); research stops and the "
                                     "report is written from the evidence gathered", stage="investigating",
                          data={"budget": b.budget, "used": b.used})
                await self._stop_all()
                self.store.update_meta(self.case_id, wrap_up=None, stopped_by="budget")
                return "finish"
            st = self.state()
            final = stop == "wrap_up"
            if final:  # one last supervisor round to settle answers and claims; no new research
                await self._stop_all()
                st = self.state()
                st["news"].append("The user asked to wrap up: research has stopped. Record or refine your answers "
                                  "and claims from the evidence you have, then finish.")
            st["round"] += 1
            news, st["news"] = st["news"], []
            self.save(st)
            round_no = st["round"]
            self.emit("stage", f"supervisor round {round_no}", stage="investigating")
            turn = await run_supervisor_round(self.services, self.case_id, round_no, news, st["plan"])
            st = self.state()
            st["plan"] = turn.plan.strip() or st["plan"]
            self.save(st)
            self.emit("supervisor", turn.summary.strip() or f"round {round_no} done", stage="investigating",
                      data={"round": round_no, "next": turn.next, "plan": st["plan"]})
            self._apply_closures()
            if final:
                self.store.update_meta(self.case_id, wrap_up=None, stopped_by="user")
                self.emit("stage", "wrapped up at the user's request", stage="investigating")
                await self._stop_all()
                return "finish"

            if round_no >= self.wf.supervisor_max_rounds and turn.next != "finish":
                self.emit("warning", f"supervisor round limit ({self.wf.supervisor_max_rounds}) reached; finishing",
                          stage="investigating")
                await self._stop_all()
                return "finish"

            wf = self.wf
            periodic = bool(wf.review_every_tasks and st["since_review"] >= wf.review_every_tasks)
            done = sum(t["status"] in ("done", "partial") for t in self.store.list_tasks(self.case_id))
            midpoint = (wf.review_midpoint and not st.get("mid_review") and turn.next not in ("review", "finish")
                        and done >= max(2, wf.max_research_tasks // 2))
            if midpoint:
                st["mid_review"] = True
                self.save(st)
            if turn.next in ("review", "finish") or periodic or midpoint:
                reason = {"finish": "The supervisor considers the investigation complete and wants to write the "
                                    "report. Check whether it is ready.",
                          "review": "The supervisor asks for your review."}.get(
                    turn.next, f"Mid-point review: {done} research task(s) completed." if midpoint else
                    f"Periodic review after {st['since_review']} completed research task(s).")
                review = await self._review(round_no, reason)
                if turn.next == "finish":
                    blocking = [v for v in self.store.list_items(self.case_id, "review", statuses=["open"])
                                if isinstance(v, ReviewRecord) and v.blocking]
                    st = self.state()
                    if review.ready or not blocking or st["finish_reviews"] >= self.wf.max_finish_reviews:
                        await self._stop_all()
                        return "finish"
                    st["finish_reviews"] += 1
                    st["news"].append("The reviewer does not consider the investigation ready to report. Resolve "
                                      "the blocking comments (" + ", ".join(v.id for v in blocking) + ") first: "
                                      "research, revise your claims, or dismiss them with a reason.")
                    self.save(st)
                    continue
                if turn.next == "review":
                    self._launch()
                    continue  # respond to the review right away; launched tasks keep running

            if self.pause_check():
                await self._drain()
                return "paused"

            self._launch()
            if not self.running:
                st = self.state()
                st["idle"] += 1
                if st["idle"] >= 3:
                    self.save(st)
                    self.emit("warning", "no research running and none dispatched; finishing", stage="investigating")
                    return "finish"
                st["news"].append("No research is running or queued: dispatch research, or finish.")
                self.save(st)
                continue
            st = self.state()
            st["idle"] = 0
            self.save(st)
            await self._wait_any()

    # ------------------------------------------------------------------ helpers
    async def _review(self, round_no: int, reason: str):
        st = self.state()
        recent = st.get("recent_reports", [])[-4:]
        self.emit("stage", "reviewer checking the investigation", stage="investigating")
        try:
            review = await run_review(self.services, self.case_id, round_no, reason, recent)
        except Exception as exc:  # noqa: BLE001 - the investigation continues without this review
            self.emit("warning", f"review failed: {type(exc).__name__}: {exc}", stage="investigating")
            from ..schemas import ReviewerTurn

            review = ReviewerTurn(progress_note="", items=[], resolved_reviews=[], ready=True)
        st = self.state()
        st["since_review"] = 0
        st["recent_reports"] = []
        blocking = sum(i.blocking for i in review.items)
        if blocking:
            st["news"].append(f"Reviewer: {blocking} BLOCKING comment(s) on the board: resolve them with "
                              "respond_review before you finish.")
        if len(review.items) > blocking:
            st["news"].append(f"Reviewer: {len(review.items) - blocking} non-blocking note(s) on the board; they go "
                              "to the report writer as caveats (respond only if cheap and useful).")
        self.save(st)
        return review

    def _apply_closures(self) -> None:
        """Cancel running asyncio tasks the supervisor closed."""
        for task_id, fut in list(self.running.items()):
            row = self.store.get_task(self.case_id, task_id)
            if row and row["status"] == "cancelled":
                fut.cancel()
                self.running.pop(task_id, None)

    def _launch(self) -> None:
        slots = self.wf.max_parallel_research - len(self.running)
        if slots <= 0:
            return
        for row in self.store.list_tasks(self.case_id, status="pending")[:slots]:
            task = row["task"]
            self.store.update_task(self.case_id, task.id, status="running")
            self.running[task.id] = asyncio.create_task(self._work(task), name=f"research-{task.id}")

    async def _work(self, task) -> None:
        try:
            if self.wf.research_transport == "a2a":   # delegate over the Agent2Agent protocol
                from ..api.a2a import research_client

                await research_client(self.services).run_task(self.case_id, task)
            else:
                await run_research(self.services, self.case_id, task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the supervisor
            from ..llm import describe_error

            self.store.update_task(self.case_id, task.id, status="failed", error=describe_error(exc)[:500])
            self.emit("error", f"{task.id} failed: {describe_error(exc)}", stage="investigating")

    async def _wait_any(self) -> None:
        """Wait for a research task to finish; meanwhile apply the user's closures, wrap-up and the budget."""
        while self.running:
            done, _ = await asyncio.wait(list(self.running.values()), timeout=POLL_S,
                                         return_when=asyncio.FIRST_COMPLETED)
            if done:
                break
            self._apply_closures()
            if self._stop_reason() is not None:
                break
        self._collect()

    async def _drain(self) -> None:
        if self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)
        self._collect()

    def _collect(self) -> None:
        st = self.state()
        for task_id, fut in list(self.running.items()):
            if not fut.done():
                continue
            self.running.pop(task_id)
            row = self.store.get_task(self.case_id, task_id)
            if row is None or row["status"] == "cancelled":
                continue
            block = task_report_block(self.services, self.case_id, row)
            st["news"].append(block)
            st.setdefault("recent_reports", []).append(block[:3000])
            st["since_review"] = st.get("since_review", 0) + 1
        self.save(st)

    async def _stop_all(self) -> None:
        """Cancel queued and running research (the report is written from what exists)."""
        for task_id, fut in list(self.running.items()):
            fut.cancel()
        if self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)
        for row in self.store.list_tasks(self.case_id, status=("pending", "running")):
            self.store.update_task(self.case_id, row["id"], status="cancelled", error="investigation finished")
        self.running.clear()
