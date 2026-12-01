"""The investigation loop: supervisor rounds, parallel research tasks and reviews.

::

    ┌─► supervisor round (board + news) ── spawns / closes tasks, writes answers & claims
    │        │ next = review / finish ──► reviewer (tasks keep running) ── finish blocked? ─┐
    │        │ next = budget ──► drain running tasks ──► return "budget" (ask the user)      │
    │        ▼                                                                             │
    │   start queued tasks (parallel slots; none past the budget)                          │
    │   wait for a task to finish ──► its report becomes news                              │
    └──────────────────────────────────────────────────────────────────────────────────────┘

The loop state (round, the supervisor's plan, undelivered news) lives in the case meta, so a
stopped or crashed run resumes where it left off; tasks that were running are restarted.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from ..roles.board import budget_line, task_report_block
from ..roles.research import run_research
from ..roles.reviewer import run_review
from ..roles.supervisor import run_supervisor_round
from ..schemas import ReviewRecord

STATE_KEY = "investigation"


class Investigation:
    def __init__(self, services, case_id: str, *, emit: Callable[..., None],
                 pause_check: Callable[[], bool] = lambda: False):
        self.services = services
        self.store = services.store
        self.wf = services.settings.workflow
        self.case_id = case_id
        self.emit = emit
        self.pause_check = pause_check
        self.running: dict[str, asyncio.Task] = {}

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
        """Run until the supervisor finishes ("finish"), needs a budget decision ("budget") or the
        run is paused ("paused")."""
        for t in self.store.list_tasks(self.case_id, status="running"):  # interrupted earlier
            self.store.update_task(self.case_id, t["id"], status="pending")
        try:
            return await self._loop()
        except BaseException:
            for task_id, fut in self.running.items():
                fut.cancel()
                self.store.update_task(self.case_id, task_id, status="pending")
            raise

    async def _loop(self) -> str:
        while True:
            st = self.state()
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

            if round_no >= self.wf.supervisor_max_rounds and turn.next != "finish":
                self.emit("warning", f"supervisor round limit ({self.wf.supervisor_max_rounds}) reached; finishing",
                          stage="investigating")
                await self._stop_all()
                return "finish"

            periodic = self.wf.review_every_tasks and st["since_review"] >= self.wf.review_every_tasks
            if turn.next in ("review", "finish") or periodic:
                reason = {"finish": "The supervisor considers the investigation complete and wants to write the "
                                    "report. Check whether it is ready.",
                          "review": "The supervisor asks for your review."}.get(
                    turn.next, f"Periodic review after {st['since_review']} completed research task(s).")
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

            if turn.next == "budget":
                self.emit("stage", "supervisor requests a budget decision", stage="investigating")
                await self._drain()
                return "budget"
            if self.pause_check():
                await self._drain()
                return "paused"

            _, share = budget_line(self.services, self.case_id)
            over = self._budget_set() and share >= 1
            if not over:
                self._launch()
            if not self.running:
                pending = self.store.list_tasks(self.case_id, status="pending")
                if over and pending:
                    return "budget"
                st = self.state()
                st["idle"] += 1
                if st["idle"] >= 3:
                    self.save(st)
                    self.emit("warning", "no research running and none dispatched; finishing", stage="investigating")
                    return "finish"
                st["news"].append("No research is running or queued: dispatch research, or finish."
                                  + (" The budget is used up: set next=\"budget\" or finish." if over else ""))
                self.save(st)
                continue
            st = self.state()
            st["idle"] = 0
            self.save(st)
            await self._wait_any()

    # ------------------------------------------------------------------ helpers
    def _budget_set(self) -> bool:
        return int(self.store.get_meta(self.case_id).get("token_budget") or self.wf.token_budget) > 0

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
        if review.items:
            st["news"].append(f"Reviewer: {len(review.items)} new comment(s) on the board"
                              + (" (some blocking)" if any(i.blocking for i in review.items) else "")
                              + ". Respond to them with respond_review.")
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
            await run_research(self.services, self.case_id, task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the supervisor
            self.store.update_task(self.case_id, task.id, status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
            self.emit("error", f"{task.id} failed: {type(exc).__name__}: {exc}", stage="investigating")

    async def _wait_any(self) -> None:
        await asyncio.wait(list(self.running.values()), return_when=asyncio.FIRST_COMPLETED)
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
