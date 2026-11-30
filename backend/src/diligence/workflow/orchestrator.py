"""Investigation orchestrator: a persisted, resumable state machine.

Control flow between stages is deterministic code (cheaper and more robust
than letting an LLM route); each stage *inside* is an LLM agent.

::

    NEW ─► BRIEFING ─► AWAIT_BRIEF ──confirm──► PLANNING ─► AWAIT_PLAN ──approve──► RESEARCHING
             ▲            │revise                  ▲           │revise                 │
             └────────────┘                        └───────────┘                       ▼
             ▲                                                                     VERIFYING
             │ rebrief                                                                 │
           AWAIT_REVIEW ◄── PUBLISHING ◄── ILLUSTRATING ◄── SYNTHESIZING ◄──────────────┘
             │accept   │revise ─► SYNTHESIZING     │research(questions) ─► planner(extend) ─► RESEARCHING
             ▼         │figures(feedback) ─► ILLUSTRATING
            DONE (final documents re-published)

Human-in-the-loop checkpoints are *interrupts*: ``advance()`` persists an open
interrupt and returns; the caller (CLI now, web API later) shows it to the
user and calls ``advance(case_id, response)`` with the decision. Because every
stage result is stored, a crashed or stopped case can be resumed at any time.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

from ..learning.gate import learn_from_case
from ..render import render_brief, render_plan, render_report
from ..report.blocks import apply_edits
from ..report.publisher import publish
from ..roles.brief import run_brief
from ..roles.illustrator import run_illustration
from ..roles.intake import classify_request
from ..roles.planner import run_planner
from ..roles.editor import run_editor
from ..roles.synthesizer import USABLE_STATUSES, clean_citations, run_synthesis
from ..roles.verifier import run_verification
from ..roles.worker import run_task
from ..schemas import AnnotationRecord, IntakeDecision, ResearchBrief, ResearchTask
from ..storage.store import CaseStatus as S

STAGES = ("brief", "plan", "research", "verify", "report")
_WAITING = (S.AWAIT_BRIEF, S.AWAIT_PLAN, S.AWAIT_REVIEW)
_PAUSE_AT = {"brief": S.PLANNING, "plan": S.RESEARCHING, "research": S.VERIFYING, "verify": S.SYNTHESIZING}


@dataclass
class Interrupt:
    id: int
    kind: str                      # confirm_brief | approve_plan | review_report
    payload: dict[str, Any]
    actions: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    case_id: str
    status: str
    interrupt: Interrupt | None = None
    paused: bool = False
    message: str = ""


class OutOfScope(Exception):
    def __init__(self, decision: IntakeDecision):
        super().__init__(decision.reply or "Request is out of scope.")
        self.decision = decision


ACTIONS = {
    "confirm_brief": ["confirm", "revise"],
    "approve_plan": ["approve", "revise"],
    "review_report": ["accept", "revise", "figures", "research", "rebrief"],
}


RETRYABLE_TASK_STATUSES = ("failed", "partial", "skipped")
_AFTER_PLAN = (S.RESEARCHING, S.VERIFYING, S.SYNTHESIZING, S.ILLUSTRATING, S.PUBLISHING, S.AWAIT_REVIEW,
               S.DONE, S.FAILED)


class Orchestrator:
    def __init__(self, services, *, auto: bool = False, stop_after: str | None = None,
                 pause_check: Callable[[], bool] | None = None):
        if stop_after and stop_after not in STAGES:
            raise ValueError(f"stop_after must be one of {STAGES}")
        self.services = services
        self.store = services.store
        self.wf = services.settings.workflow
        self.auto = auto
        self.stop_after = stop_after
        # Polled between stages: True = stop at the next stage boundary (web "pause" button).
        self.pause_check = pause_check or (lambda: False)

    # ------------------------------------------------------------------ start
    async def start(self, request: str) -> str:
        """Classify the request and create a case. Raises :class:`OutOfScope`."""
        decision = await classify_request(self.services, request)
        if decision.intent != "new_investigation" or not decision.subject:
            raise OutOfScope(decision)
        case_id = self.store.create_case(request, title=decision.subject)
        self.store.update_meta(case_id, intake=decision.model_dump())
        self._emit(case_id, "case_created", f"case {case_id} created for '{decision.subject}'",
                   data=decision.model_dump())
        return case_id

    # ---------------------------------------------------------------- advance
    async def advance(self, case_id: str, response: dict[str, Any] | None = None) -> Outcome:
        """Run the workflow until it needs human input, pauses, or finishes."""
        while True:
            case = self.store.get_case(case_id)
            if case is None:
                raise KeyError(f"unknown case {case_id}")
            status = case["status"]
            if self.stop_after and _PAUSE_AT.get(self.stop_after) == status:
                return Outcome(case_id, status, paused=True, message=f"paused after stage '{self.stop_after}'")
            if response is None and status not in _WAITING and status != S.DONE and self.pause_check():
                self._emit(case_id, "run", f"paused before stage '{status}'", data={"paused": True})
                return Outcome(case_id, status, paused=True, message=f"paused before stage '{status}'")

            if status in (S.NEW, S.BRIEFING):
                if (out := await self._brief(case_id)) is not None:
                    return out
            elif status == S.AWAIT_BRIEF:
                if response is None:
                    return self._pending(case_id, status)
                self._on_brief_response(case_id, response)
                response = None
            elif status == S.PLANNING:
                if (out := await self._plan(case_id)) is not None:
                    return out
            elif status == S.AWAIT_PLAN:
                if response is None:
                    return self._pending(case_id, status)
                self._on_plan_response(case_id, response)
                response = None
            elif status == S.RESEARCHING:
                await self._research(case_id)
            elif status == S.VERIFYING:
                await self._verify(case_id)
            elif status == S.SYNTHESIZING:
                await self._synthesize(case_id)
            elif status == S.ILLUSTRATING:
                await self._illustrate(case_id)
            elif status == S.PUBLISHING:
                if (out := await self._publish(case_id)) is not None:
                    return out
                if self.stop_after == "report":
                    return Outcome(case_id, self.store.get_case(case_id)["status"], paused=True,
                                   message="paused after stage 'report'")
            elif status == S.AWAIT_REVIEW:
                if response is None:
                    return self._pending(case_id, status)
                await self._on_review_response(case_id, response)
                response = None
            elif status == S.DONE:
                return Outcome(case_id, status, message="investigation complete")
            else:
                return Outcome(case_id, status, message=f"case is in state {status}")

    # ----------------------------------------------------------------- stages
    async def _brief(self, case_id: str) -> Outcome | None:
        self.store.set_status(case_id, S.BRIEFING)
        self._emit(case_id, "stage", "research brief: scoping the subject", stage="briefing")
        case = self.store.get_case(case_id)
        meta = self.store.get_meta(case_id)
        intake = IntakeDecision(**meta["intake"]) if meta.get("intake") else None
        feedback = meta.get("brief_feedback", "")
        previous = self.store.latest_brief(case_id)
        brief = await run_brief(
            self.services, case_id, case["request"], intake=intake, feedback=feedback,
            previous=previous[1] if (previous and feedback) else None,
        )
        version = self.store.save_brief(case_id, brief, user_notes=feedback)
        self.store.set_title(case_id, brief.subject_name)
        self.store.update_meta(case_id, brief_feedback=None)
        self.store.set_status(case_id, S.AWAIT_BRIEF)
        self._emit(case_id, "brief_ready", f"brief v{version} ready (ambiguous={brief.is_ambiguous})", stage="briefing")
        if self.wf.confirm_brief and not self.auto:
            return self._interrupt(case_id, "confirm_brief", {
                "version": version, "brief": brief.model_dump(), "markdown": render_brief(brief),
            })
        self._on_brief_response(case_id, {"action": "confirm", "notes": ""}, auto=True)
        return None

    def _on_brief_response(self, case_id: str, response: dict[str, Any], auto: bool = False) -> None:
        action = response.get("action")
        text = (response.get("notes") or response.get("feedback") or "").strip()
        version, _, _, _ = self.store.latest_brief(case_id)
        if action == "confirm":
            if response.get("brief"):  # reviewer edited the brief directly: store it as a new version
                edited = ResearchBrief.model_validate(response["brief"])
                version = self.store.save_brief(case_id, edited, user_notes="edited by reviewer")
                self.store.set_title(case_id, edited.subject_name)
                self._emit(case_id, "human", f"brief edited by reviewer (v{version})", stage="briefing")
            self.store.confirm_brief(case_id, version, text)
            self.store.update_meta(case_id, user_notes=text or None)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.PLANNING)
            self._emit(case_id, "human", f"brief v{version} confirmed" + (" (auto)" if auto else ""),
                       stage="briefing", data={"notes": text})
        elif action == "revise":
            if not text:
                raise ValueError("revise requires feedback text")
            self.store.update_meta(case_id, brief_feedback=text)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.BRIEFING)
            self._emit(case_id, "human", "brief revision requested", stage="briefing", data={"feedback": text})
        else:
            raise ValueError(f"unknown brief action {action!r}; expected one of {ACTIONS['confirm_brief']}")

    async def _plan(self, case_id: str) -> Outcome | None:
        self._emit(case_id, "stage", "planning research tasks", stage="planning")
        _, brief, _, _ = self.store.latest_brief(case_id)
        meta = self.store.get_meta(case_id)
        notes = "\n".join(x for x in (meta.get("user_notes", ""), meta.get("plan_feedback", "")) if x)
        plan = await run_planner(self.services, case_id, brief, user_notes=notes)
        version = self.store.save_plan(case_id, plan)
        self.store.update_meta(case_id, plan_feedback=None)
        self.store.set_status(case_id, S.AWAIT_PLAN)
        self._emit(case_id, "plan_ready", f"plan v{version}: {len(plan.tasks)} tasks", stage="planning")
        if self.wf.approve_plan and not self.auto:
            return self._interrupt(case_id, "approve_plan", {
                "version": version, "plan": plan.model_dump(), "markdown": render_plan(plan),
            })
        self._on_plan_response(case_id, {"action": "approve"}, auto=True)
        return None

    def _on_plan_response(self, case_id: str, response: dict[str, Any], auto: bool = False) -> None:
        action = response.get("action")
        version, plan, _ = self.store.latest_plan(case_id)
        if action == "approve":
            drop = set(response.get("drop_tasks") or [])
            if response.get("tasks") is not None:  # reviewer edited / added tasks
                edited = [ResearchTask.model_validate(t) for t in response["tasks"]]
                ids = [t.id for t in edited]
                if len(set(ids)) != len(ids) or not all(ids):
                    raise ValueError("edited tasks need unique, non-empty ids")
                plan = plan.model_copy(update={"tasks": edited})
                version = self.store.save_plan(case_id, plan)
                self._emit(case_id, "human", f"plan edited by reviewer (v{version}, {len(edited)} tasks)",
                           stage="planning")
            tasks = [t for t in plan.tasks if t.id not in drop]
            self.store.approve_plan(case_id, version)
            self.store.reset_research(case_id)
            self.store.upsert_tasks(case_id, version, tasks)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.RESEARCHING)
            self._emit(case_id, "human", f"plan v{version} approved with {len(tasks)} tasks" + (" (auto)" if auto else ""),
                       stage="planning", data={"dropped": sorted(drop)})
        elif action == "revise":
            text = (response.get("feedback") or response.get("notes") or "").strip()
            if not text:
                raise ValueError("revise requires feedback text")
            self.store.update_meta(case_id, plan_feedback=text)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.PLANNING)
            self._emit(case_id, "human", "plan revision requested", stage="planning", data={"feedback": text})
        else:
            raise ValueError(f"unknown plan action {action!r}; expected one of {ACTIONS['approve_plan']}")

    async def _research(self, case_id: str) -> None:
        _, brief, _, _ = self.store.latest_brief(case_id)
        pending = self.store.list_tasks(case_id, status="pending") + self.store.list_tasks(case_id, status="running")
        self._emit(case_id, "stage", f"researching {len(pending)} task(s)", stage="research")
        sem = asyncio.Semaphore(self.wf.max_parallel_workers)

        async def work(row: dict) -> None:
            task = row["task"]
            async with sem:
                try:
                    await run_task(self.services, case_id, brief, task)
                except Exception as exc:
                    self.store.update_task(case_id, task.id, status="failed", error=f"{type(exc).__name__}: {exc}")
                    self._emit(case_id, "error", f"{task.id} failed: {type(exc).__name__}: {exc}", stage="research")

        await asyncio.gather(*(work(r) for r in pending))
        self.store.set_status(case_id, S.VERIFYING)

    async def _verify(self, case_id: str) -> None:
        _, brief, _, _ = self.store.latest_brief(case_id)
        self._emit(case_id, "stage", "fact-checking findings", stage="verifying")
        stats = await run_verification(self.services, case_id, brief)
        self._emit(case_id, "verified", f"verification: {stats}", stage="verifying", data=stats)
        self.store.set_status(case_id, S.SYNTHESIZING)

    async def _synthesize(self, case_id: str) -> Outcome | None:
        _, brief, _, _ = self.store.latest_brief(case_id)
        meta = self.store.get_meta(case_id)
        instructions = meta.get("revision_instructions", "")
        previous = self.store.latest_report(case_id)
        if previous and meta.get("revision_light") and self.wf.light_revisions:
            if await self._light_revision(case_id, previous, meta):
                return None
        self.store.update_meta(case_id, revision_light=None, revision_feedback=None, revision_annotations=None)
        self._emit(case_id, "stage", "writing report" + (" (revision)" if instructions else ""), stage="synthesizing")
        report = await run_synthesis(
            self.services, case_id, brief, instructions=instructions,
            previous=previous[1] if previous else None, language=self.wf.report_language,
        )
        version_hint = (previous[0] + 1) if previous else 1
        markdown = render_report(self.store, case_id, report, version_hint)
        version = self.store.save_report(case_id, report, markdown)
        self.store.update_meta(case_id, revision_instructions=None)
        self._write_report_file(case_id, version, markdown)
        self.store.set_status(case_id, S.ILLUSTRATING)
        self._emit(case_id, "report_drafted", f"report v{version} drafted (overall risk: {report.overall_risk})",
                   stage="synthesizing")

    async def _light_revision(self, case_id: str, previous: tuple, meta: dict[str, Any]) -> bool:
        """Reviewer revision through the editor. True = done (new version, figures carried over);
        False = the editor routed to a full rewrite (or failed) and the synthesizer takes over."""
        old_version, report = previous[0], previous[1]
        notes = [n for n in (self.store.get_annotation(case_id, i) for i in meta.get("revision_annotations") or [])
                 if n is not None]
        figures = self.store.list_figures(case_id, report_version=old_version, statuses=["selected"])
        findings = self.store.list_findings(case_id, statuses=USABLE_STATUSES)
        self._emit(case_id, "stage", f"revising report v{old_version}: editor reviewing the requested changes",
                   stage="synthesizing")
        try:
            plan = await run_editor(self.services, case_id, report, old_version,
                                    feedback=meta.get("revision_feedback") or "", notes=notes, figures=figures,
                                    findings=findings, language=self.wf.report_language)
        except Exception as exc:  # noqa: BLE001 - the full rewrite is the fallback
            self._emit(case_id, "warning", f"editor failed ({type(exc).__name__}: {exc}); rewriting the report",
                       stage="synthesizing")
            return False
        if plan.route != "edit" or not plan.edits:
            self._emit(case_id, "stage", f"full rewrite: {plan.reason}", stage="synthesizing",
                       data={"route": plan.route, "reason": plan.reason})
            return False
        result = apply_edits(report, plan.edits, figures, {f.id for f in findings})
        if not result.applied:
            self._emit(case_id, "warning", f"no edit could be applied ({'; '.join(result.problems)[:300]}); "
                                           "rewriting the report", stage="synthesizing")
            return False
        removed = clean_citations(result.report, {f.id for f in findings})
        markdown = render_report(self.store, case_id, result.report, old_version + 1)
        version = self.store.save_report(case_id, result.report, markdown)
        for fig in figures:  # same files, new records for the new version
            if fig.id in result.dropped_figures:
                continue
            self.store.save_figure(fig.model_copy(update={
                "id": self.store.next_id(case_id, "G"), "report_version": version,
                "caption": result.captions.get(fig.id, fig.caption)}))
        self.store.update_meta(case_id, revision_instructions=None, revision_light=None, revision_feedback=None,
                               revision_annotations=None)
        self._write_report_file(case_id, version, markdown)
        self.store.set_status(case_id, S.PUBLISHING)
        problems = result.problems + ([f"removed {removed} citation(s) to unknown findings"] if removed else [])
        self._emit(case_id, "report_drafted",
                   f"report v{version} revised in place ({len(result.applied)} edit(s)): {plan.summary}",
                   stage="synthesizing",
                   data={"route": "edit", "reason": plan.reason, "summary": plan.summary,
                         "edits": [e.model_dump() for e in result.applied],
                         "unresolved": [u.model_dump() for u in plan.unresolved], "problems": problems})
        if plan.unresolved:
            self._emit(case_id, "warning", "not handled by the edit: " + "; ".join(
                f"{u.annotation_id}: {u.reason}" for u in plan.unresolved)[:600], stage="synthesizing")
        return True

    async def _illustrate(self, case_id: str) -> None:
        version, report, _, _ = self.store.latest_report(case_id)
        brief_row = self.store.latest_brief(case_id)
        feedback = self.store.get_meta(case_id).get("figure_feedback", "")
        self._emit(case_id, "stage", f"illustrating report v{version}" + (" (figure revision)" if feedback else ""),
                   stage="illustrating")
        await run_illustration(self.services, case_id, version, report, brief_row[1] if brief_row else None,
                               feedback=feedback)
        self.store.update_meta(case_id, figure_feedback=None)
        self.store.set_status(case_id, S.PUBLISHING)

    async def _publish(self, case_id: str) -> Outcome | None:
        version, report, _, _ = self.store.latest_report(case_id)
        needs_review = self.wf.review_report and not self.auto
        if not needs_review:  # accept first so the documents are published once, as final
            self.store.accept_report(case_id, version)
        self._emit(case_id, "stage", f"publishing report v{version}", stage="publishing")
        result = await publish(self.services, case_id, version,
                               emit=lambda k, m: self._emit(case_id, k, m, stage="publishing"))
        self.store.set_status(case_id, S.AWAIT_REVIEW)
        self._emit(case_id, "report_ready", f"report v{version} ready (overall risk: {report.overall_risk})",
                   stage="publishing", data={"files": result["files"]})
        if needs_review:
            return self._interrupt(case_id, "review_report", self._review_payload(case_id, version, result))
        await self._on_review_response(case_id, {"action": "accept"}, auto=True)
        return None

    def _review_payload(self, case_id: str, version: int, result: dict | None = None) -> dict[str, Any]:
        _, report, markdown, _ = self.store.get_report(case_id, version)
        files = (result or {}).get("files") or (self.store.get_meta(case_id).get("report_files") or {}).get(str(version), {})
        layout = (result or {}).get("layout") or (self.store.get_meta(case_id).get("layout_review") or {}).get(str(version), [])
        figures = [{"id": f.id, "kind": f.kind, "title": f.title, "section": f.section, "caption": f.caption}
                   for f in self.store.list_figures(case_id, report_version=version, statuses=["selected"])]
        return {"version": version, "markdown": markdown, "overall_risk": report.overall_risk,
                "files": files, "figures": figures, "layout_review": layout}

    async def _on_review_response(self, case_id: str, response: dict[str, Any], auto: bool = False) -> None:
        action = response.get("action")
        text = (response.get("feedback") or response.get("instructions") or "").strip()
        version = self.store.latest_report(case_id)[0]
        notes = self._annotations_for(case_id, version, response) if action in ("revise", "figures") else []
        if notes:
            text = "\n\n".join(x for x in (text, self._annotation_brief(notes)) if x)
        if action == "accept":
            already_final = self.store.latest_report(case_id)[3] == "accepted"
            self.store.accept_report(case_id, version)
            self._resolve(case_id, response)
            if not already_final:  # re-publish so the documents carry the "reviewed" status
                await publish(self.services, case_id, version, layout_review=False)
            self.store.set_status(case_id, S.DONE)
            self._emit(case_id, "human", f"report v{version} accepted" + (" (auto)" if auto else ""), stage="review")
            await self._learn(case_id)
        elif action == "revise":
            if not text:
                raise ValueError("revise requires instructions")
            raw = (response.get("feedback") or response.get("instructions") or "").strip()
            self.store.update_meta(case_id, revision_instructions=text, revision_light=True, revision_feedback=raw,
                                   revision_annotations=[n.id for n in notes])
            self._submit_annotations(notes, version)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.SYNTHESIZING)
            self._emit(case_id, "human", "report revision requested"
                       + (f" ({len(notes)} annotation(s))" if notes else ""), stage="review",
                       data={"instructions": text, "annotations": [n.id for n in notes]})
        elif action == "figures":
            if not text:
                raise ValueError("figures requires feedback")
            self.store.update_meta(case_id, figure_feedback=text)
            self._submit_annotations(notes, version)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.ILLUSTRATING)
            self._emit(case_id, "human", "figure revision requested", stage="review", data={"feedback": text})
        elif action == "research":
            questions = response.get("questions") or ([text] if text else [])
            if not questions:
                raise ValueError("research requires at least one question")
            _, brief, _, _ = self.store.latest_brief(case_id)
            existing = [t["task"] for t in self.store.list_tasks(case_id)]
            self._emit(case_id, "human", f"additional research requested: {questions}", stage="review")
            extension = await run_planner(self.services, case_id, brief, extra_questions=questions, existing=existing)
            plan_version = self.store.latest_plan(case_id)[0]
            self.store.upsert_tasks(case_id, plan_version, extension.tasks)
            self.store.update_meta(case_id, revision_instructions=f"Integrate the new research on: {'; '.join(questions)}")
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.RESEARCHING)
        elif action == "rebrief":
            if not text:
                raise ValueError("rebrief requires feedback")
            self.store.reset_research(case_id)
            self.store.update_meta(case_id, brief_feedback=text)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.BRIEFING)
            self._emit(case_id, "human", "returning to research brief", stage="review", data={"feedback": text})
        else:
            raise ValueError(f"unknown review action {action!r}; expected one of {ACTIONS['review_report']}")

    # ---------------------------------------------------------------- task retry
    def requeue_tasks(self, case_id: str) -> list[str]:
        """Queue failed / partial / skipped research tasks again (web "Retry failed tasks").

        The case returns to research; verification, writing and publishing follow as usual and
        produce a new report version that integrates the new results. Archived sources and
        recorded evidence are kept, so the re-run starts from the case library.
        """
        case = self.store.get_case(case_id)
        if case is None or case["status"] not in _AFTER_PLAN:
            raise ValueError("the research plan has not been approved yet")
        ids = [t["id"] for t in self.store.list_tasks(case_id) if t["status"] in RETRYABLE_TASK_STATUSES]
        if not ids:
            raise ValueError("there are no failed, partial or skipped tasks")
        for tid in ids:
            self.store.update_task(case_id, tid, status="pending")
        if self.store.latest_report(case_id):
            self.store.update_meta(case_id, revision_instructions=(
                f"Integrate the findings of the re-run research tasks ({', '.join(ids)})."))
        self._resolve(case_id, {"action": "retry_tasks", "tasks": ids})
        self.store.set_status(case_id, S.RESEARCHING)
        self._emit(case_id, "human", f"retrying research task(s): {', '.join(ids)}", stage="research",
                   data={"tasks": ids})
        return ids

    # ---------------------------------------------------------------- annotations
    def _annotations_for(self, case_id: str, version: int, response: dict[str, Any]) -> list[AnnotationRecord]:
        """Annotations carried by a revise/figures response (explicit ids, else all open ones)."""
        ids = response.get("annotation_ids")
        notes = self.store.list_annotations(case_id, report_version=version, statuses=["open"])
        if ids is not None:
            wanted = set(ids)
            notes = [n for n in notes if n.id in wanted]
        if response.get("action") == "figures":
            notes = [n for n in notes if n.kind == "figure" or n.block.startswith("fig.")]
        elif ids is None:
            notes = [n for n in notes if n.kind != "question"]
        return notes

    @staticmethod
    def _annotation_brief(notes: list[AnnotationRecord]) -> str:
        lines = ["Reviewer annotations:"]
        for n in notes:
            where = n.block + (f" (section '{n.section}')" if n.section else "")
            quote = f' on "{n.quote[:300]}"' if n.quote else ""
            lines.append(f"- [{n.id}] {n.kind.replace('_', ' ')} at {where}{quote}: {n.comment.strip()}")
        return "\n".join(lines)

    def _submit_annotations(self, notes: list[AnnotationRecord], version: int) -> None:
        for n in notes:
            n.status, n.submitted_in = "submitted", version
            self.store.save_annotation(n)

    # ---------------------------------------------------------------- learn stage
    async def _learn(self, case_id: str) -> None:
        """Draft lesson proposals and harvest exemplars from a finished case (never blocks the workflow)."""
        if not self.services.settings.learning.auto_learn:
            return
        try:
            await learn_from_case(self.services, case_id)
        except Exception as exc:  # noqa: BLE001 - learning is best-effort
            self._emit(case_id, "warning", f"learning failed: {type(exc).__name__}: {exc}", stage="learning")

    # ---------------------------------------------------------------- helpers
    def _interrupt(self, case_id: str, kind: str, payload: dict[str, Any]) -> Outcome:
        existing = self.store.pending_interrupt(case_id)
        if existing:
            self.store.resolve_interrupt(existing["id"], {"action": "superseded"})
        interrupt_id = self.store.open_interrupt(case_id, kind, payload)
        self._emit(case_id, "interrupt", f"waiting for human: {kind}", data={"interrupt_id": interrupt_id})
        status = self.store.get_case(case_id)["status"]
        return Outcome(case_id, status, interrupt=Interrupt(interrupt_id, kind, payload, ACTIONS[kind]))

    def _pending(self, case_id: str, status: str) -> Outcome:
        pending = self.store.pending_interrupt(case_id)
        if pending is None:  # e.g. config changed while paused: rebuild the checkpoint
            kind = {S.AWAIT_BRIEF: "confirm_brief", S.AWAIT_PLAN: "approve_plan", S.AWAIT_REVIEW: "review_report"}[status]
            return self._interrupt(case_id, kind, self._payload_for(case_id, kind))
        kind = pending["kind"]
        return Outcome(case_id, status, interrupt=Interrupt(pending["id"], kind, pending["payload"], ACTIONS[kind]))

    def _payload_for(self, case_id: str, kind: str) -> dict[str, Any]:
        if kind == "confirm_brief":
            v, brief, _, _ = self.store.latest_brief(case_id)
            return {"version": v, "brief": brief.model_dump(), "markdown": render_brief(brief)}
        if kind == "approve_plan":
            v, plan, _ = self.store.latest_plan(case_id)
            return {"version": v, "plan": plan.model_dump(), "markdown": render_plan(plan)}
        v = self.store.latest_report(case_id)[0]
        return self._review_payload(case_id, v)

    def _resolve(self, case_id: str, response: dict[str, Any]) -> None:
        pending = self.store.pending_interrupt(case_id)
        if pending:
            self.store.resolve_interrupt(pending["id"], response)

    def _write_report_file(self, case_id: str, version: int, markdown: str) -> None:
        path = self.services.settings.case_dir(case_id) / "reports" / f"report_v{version}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, "utf-8")

    def _emit(self, case_id: str, kind: str, message: str, *, stage: str = "", data: dict | None = None) -> None:
        self.services.events.emit(case_id, kind, message, stage=stage, agent="orchestrator", data=data)
