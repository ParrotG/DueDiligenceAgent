"""Investigation orchestrator: a persisted, resumable state machine.

Stage transitions are deterministic code; inside the investigation stage the supervisor agent
decides what to research (see :mod:`.investigation`).

::

    NEW ─► CLARIFYING ─► AWAIT_SCOPE ──confirm──► INVESTIGATING (supervisor, research, reviewer)
              ▲              │reply                    │ finish
              └──────────────┘                         ▼
                                                SYNTHESIZING (writer + illustrator sub-agent)
                                                       ▼
             DONE ◄──accept── AWAIT_REVIEW ◄── PUBLISHING ◄── ILLUSTRATING (figure revisions)
                                 │revise ─► SYNTHESIZING (editor: local edits, or rewrite)
                                 │figures ─► ILLUSTRATING
                                 │research(questions) ─► INVESTIGATING

Human-in-the-loop checkpoints are *interrupts*: ``advance()`` persists an open interrupt and
returns; the caller (CLI or web API) shows it and calls ``advance(case_id, response)`` with the
decision. Because every stage result is stored, a stopped case can be resumed at any time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..render import render_report, render_scope
from ..report.blocks import apply_edits, lint_report
from ..report.citations import clean_citations
from ..report.publisher import publish
from ..report.ownership import update_ownership_gaps
from ..roles.clarify import run_clarify
from ..roles.editor import fix_rendering, run_editor
from ..roles.illustrator import run_illustration
from ..roles.synthesizer import run_synthesis
from ..schemas import AnnotationRecord, CaseScope, QuestionRecord, ScopeQuestion
from ..storage.store import CaseStatus as S
from ..web.fetch import FetchError
from .investigation import Investigation

STAGES = ("scope", "investigation", "report")
WAITING = {S.AWAIT_SCOPE: "confirm_scope", S.AWAIT_SOURCE: "supply_source", S.AWAIT_REVIEW: "review_report"}
SOURCE_MESSAGE = "No readable original is available. Supply a public link to an official website or announcement."
# A status of earlier versions (token budget checkpoint); such cases resume the investigation.
_LEGACY_BUDGET = "await_budget_decision"
_PAUSE_AT = {"scope": S.INVESTIGATING, "investigation": S.SYNTHESIZING}


@dataclass
class Interrupt:
    id: int
    kind: str                      # confirm_scope | supply_source | review_report
    payload: dict[str, Any]
    actions: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    case_id: str
    status: str
    interrupt: Interrupt | None = None
    paused: bool = False
    message: str = ""


ACTIONS = {
    "supply_source": ["supply"],
    "confirm_scope": ["confirm", "reply"],
    "review_report": ["accept", "revise", "figures", "research"],
}
RETRYABLE_TASK_STATUSES = ("failed", "partial")
_AFTER_SCOPE = (S.INVESTIGATING, S.SYNTHESIZING, S.ILLUSTRATING, S.PUBLISHING, S.AWAIT_REVIEW,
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
        # Polled between stages / supervisor rounds: True = stop at the next boundary (web "pause").
        self.pause_check = pause_check or (lambda: False)

    # ------------------------------------------------------------------ start
    async def start(self, request: str) -> str:
        """Create a case for the user's request; the clarify agent takes it from there."""
        request = request.strip()
        if not request:
            raise ValueError("empty request")
        case_id = self.store.create_case(request, title=request[:80])
        self.store.update_meta(case_id, clarify=[{"role": "user", "text": request}])
        self._emit(case_id, "case_created", f"case {case_id} created", data={"request": request})
        return case_id

    # ---------------------------------------------------------------- advance
    async def advance(self, case_id: str, response: dict[str, Any] | None = None) -> Outcome:
        """Run the workflow until it needs human input, pauses, or finishes."""
        while True:
            case = self.store.get_case(case_id)
            if case is None:
                raise KeyError(f"unknown case {case_id}")
            status = case["status"]
            if status == _LEGACY_BUDGET:
                self._resolve(case_id, {"action": "continue"})
                self.store.set_status(case_id, S.INVESTIGATING)
                continue
            if self.stop_after and _PAUSE_AT.get(self.stop_after) == status and response is None:
                return Outcome(case_id, status, paused=True, message=f"paused after stage '{self.stop_after}'")
            if response is None and status not in WAITING and status != S.DONE and self.pause_check():
                self._emit(case_id, "run", f"paused before stage '{status}'", data={"paused": True})
                return Outcome(case_id, status, paused=True, message=f"paused before stage '{status}'")

            if status in (S.NEW, S.CLARIFYING):
                if (out := await self._clarify(case_id)) is not None:
                    return out
            elif status == S.AWAIT_SOURCE:
                if response is None:
                    return self._pending(case_id, status)
                if (out := await self._receive_source(case_id, response)) is not None:
                    return out
                response = None
            elif status == S.AWAIT_SCOPE:
                if response is None:
                    return self._pending(case_id, status)
                self._on_scope_response(case_id, response)
                response = None
            elif status == S.INVESTIGATING:
                if (out := await self._investigate(case_id)) is not None:
                    return out
            elif status == S.SYNTHESIZING:
                # Also protect cases paused at the writer boundary by an older version.
                if not self.store.list_sources(case_id):
                    return self._wait_for_source(case_id, S.INVESTIGATING)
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

    # ----------------------------------------------------------------- clarify
    async def _clarify(self, case_id: str) -> Outcome | None:
        self.store.set_status(case_id, S.CLARIFYING)
        self._emit(case_id, "stage", "clarify agent: scoping the subject and proposing questions", stage="clarifying")
        meta = self.store.get_meta(case_id)
        history = list(meta.get("clarify") or [])
        previous = self.store.latest_scope(case_id)
        turn = await run_clarify(self.services, case_id, history, previous[1] if previous else None)
        text = turn.message.strip()
        if turn.questions_for_user:
            text += "\n" + "\n".join(f"- {q}" for q in turn.questions_for_user)
        history.append({"role": "assistant", "text": text})
        version = self.store.save_scope(case_id, turn.scope)
        if turn.scope.subject_name.strip():
            self.store.set_title(case_id, turn.scope.subject_name.strip())
        self.store.update_meta(case_id, clarify=history)
        missing = self.store.get_meta(case_id).get("missing_scope_source")
        if missing and not self.store.list_sources(case_id):
            return self._wait_for_source(case_id, S.CLARIFYING, f"The original returned HTTP 404: {missing}")
        self.store.set_status(case_id, S.AWAIT_SCOPE)
        self._emit(case_id, "scope_ready", f"scope v{version}: {len(turn.scope.questions)} question(s) proposed",
                   stage="clarifying", data={"message": turn.message})
        if self.wf.confirm_scope and not self.auto:
            return self._interrupt(case_id, "confirm_scope", self._scope_payload(case_id))
        self._on_scope_response(case_id, {"action": "confirm"}, auto=True)
        return None

    def _scope_payload(self, case_id: str) -> dict[str, Any]:
        version, scope, _ = self.store.latest_scope(case_id)
        meta = self.store.get_meta(case_id)
        return {"version": version, "scope": scope.model_dump(), "markdown": render_scope(scope),
                "conversation": meta.get("clarify") or []}

    def _on_scope_response(self, case_id: str, response: dict[str, Any], auto: bool = False) -> None:
        action = response.get("action")
        if action == "reply":
            text = (response.get("text") or response.get("feedback") or "").strip()
            if not text:
                raise ValueError("reply requires text")
            history = list(self.store.get_meta(case_id).get("clarify") or [])
            history.append({"role": "user", "text": text})
            self.store.update_meta(case_id, clarify=history)
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.CLARIFYING)
            self._emit(case_id, "human", "reply to the clarify agent", stage="clarifying", data={"text": text})
            return
        if action != "confirm":
            raise ValueError(f"unknown scope action {action!r}; expected one of {ACTIONS['confirm_scope']}")
        _, scope, _ = self.store.latest_scope(case_id)
        proposed = {q.question.strip() for q in scope.questions}
        if response.get("scope"):
            scope = CaseScope.model_validate(response["scope"])
        if response.get("questions") is not None:  # the user's selection / edits / additions
            qs = []
            for i, q in enumerate(response["questions"], 1):
                text = (q.get("question") if isinstance(q, dict) else str(q)).strip()
                if text:
                    qs.append(ScopeQuestion(id=f"Q{i}", question=text, why=(q.get("why", "") if isinstance(q, dict) else "")))
            scope.questions = qs
        if response.get("purpose"):
            scope.purpose = str(response["purpose"]).strip()
        if not scope.questions:
            raise ValueError("select at least one question")
        version = self.store.save_scope(case_id, scope, confirmed=True)
        for q in scope.questions:
            qid = self.store.new_board_id(case_id, "question")
            self.store.save_item(case_id, "question", QuestionRecord(
                id=qid, question=q.question, why=q.why, origin="clarify" if q.question in proposed else "user"))
        notes = (response.get("notes") or "").strip()
        if notes:
            Investigation(self.services, case_id, emit=self._emit_fn(case_id)).add_news(f"Notes from the user: {notes}")
        self._resolve(case_id, response)
        self.store.set_status(case_id, S.INVESTIGATING)
        self._emit(case_id, "human", f"scope v{version} confirmed with {len(scope.questions)} question(s)"
                   + (" (auto)" if auto else ""), stage="clarifying")

    # ----------------------------------------------------------------- investigate
    async def _investigate(self, case_id: str) -> Outcome | None:
        self._emit(case_id, "stage", "investigation: supervisor directing research", stage="investigating")
        inv = Investigation(self.services, case_id, emit=self._emit_fn(case_id), pause_check=self.pause_check)
        result = await inv.run()
        if result == "paused":
            self._emit(case_id, "run", "paused during the investigation", data={"paused": True})
            return Outcome(case_id, S.INVESTIGATING, paused=True, message="paused during the investigation")
        if not self.store.list_sources(case_id):
            return self._wait_for_source(case_id, S.INVESTIGATING)
        self.store.set_status(case_id, S.SYNTHESIZING)
        self._emit(case_id, "stage", "investigation complete", stage="investigating")
        return None

    def _wait_for_source(self, case_id: str, resume_stage: str, detail: str = "") -> Outcome:
        payload = {"message": SOURCE_MESSAGE, "detail": detail, "resume_stage": resume_stage}
        with self.store.db.transaction():
            self.store.update_meta(case_id, source_request=payload)
            self.store.set_status(case_id, S.AWAIT_SOURCE)
            return self._interrupt(case_id, "supply_source", payload)

    async def _receive_source(self, case_id: str, response: dict[str, Any]) -> Outcome | None:
        request = self.store.get_meta(case_id)["source_request"]
        stage = request["resume_stage"]
        url = str(response.get("url") or "").strip()
        if response.get("action") != "supply" or not url:
            return self._wait_for_source(case_id, stage, "Enter a public HTTP(S) URL.")
        try:
            doc = await self.services.fetcher.fetch(url)
        except (FetchError, ValueError) as exc:
            return self._wait_for_source(case_id, stage, str(exc))
        if not doc.text.strip():
            return self._wait_for_source(case_id, stage, "No readable text at the supplied URL.")
        source, _ = self.services.library.add(case_id, doc, added_by="user")
        note = (f"The user supplied a replacement original: {source.id} ({source.final_url}). "
                "Read the archived source and cite the passages that answer the original questions.")
        with self.store.db.transaction():
            if stage == S.CLARIFYING:
                history = list(self.store.get_meta(case_id)["clarify"])
                history.append({"role": "user", "text": note})
                self.store.update_meta(case_id, clarify=history, missing_scope_source="")
            else:
                inv = Investigation(self.services, case_id, emit=self._emit_fn(case_id))
                state = inv.state()
                state.update(round=0, finish_reviews=0, idle=0, resume_with_source=True)
                state["news"].append(note)
                inv.save(state)
                for task in self.store.list_tasks(case_id):
                    if task["status"] != "cancelled" and not task["refs"]:
                        self.store.update_task(case_id, task["id"], status="pending")
            self._resolve(case_id, response)
            self.store.set_status(case_id, stage)
        self._emit(case_id, "source", note, data={"source_id": source.id, "url": source.final_url})
        return None

    # ----------------------------------------------------------------- report
    async def _synthesize(self, case_id: str) -> None:
        meta = self.store.get_meta(case_id)
        instructions = meta.get("revision_instructions", "")
        previous = self.store.latest_report(case_id)
        if previous and meta.get("revision_light") and self.wf.light_revisions:
            if await self._light_revision(case_id, previous, meta):
                return
        self.store.update_meta(case_id, revision_light=None, revision_feedback=None, revision_annotations=None)
        self._emit(case_id, "stage", "writing report" + (" (revision)" if instructions else ""), stage="synthesizing")
        version = (previous[0] + 1) if previous else 1
        report = await run_synthesis(self.services, case_id, version, instructions=instructions,
                                     previous=previous[1] if previous else None, language=self.wf.report_language)
        figures = self.store.list_figures(case_id, report_version=version, statuses=["selected"])
        fixed = await fix_rendering(self.services, case_id, report, figures, language=self.wf.report_language,
                                    emit=lambda k, m: self._emit(case_id, k, m, stage="synthesizing"))
        report = fixed.report
        for fig in figures:
            if fig.id in fixed.dropped_figures or fig.id in fixed.captions:
                fig = fig.model_copy(update={"caption": fixed.captions.get(fig.id, fig.caption),
                                             "status": "rejected" if fig.id in fixed.dropped_figures else fig.status})
                self.store.save_figure(fig)
        figures = self.store.list_figures(case_id, report_version=version, statuses=["selected"])
        update_ownership_gaps(self.services, case_id, report)
        markdown = render_report(self.store, case_id, report, version, figures=figures)
        saved = self.store.save_report(case_id, report, markdown)
        if saved != version:  # figures were made for the expected version number
            for fig in self.store.list_figures(case_id, report_version=version):
                self.store.save_figure(fig.model_copy(update={"report_version": saved}))
        self.store.update_meta(case_id, revision_instructions=None)
        self._write_report_file(case_id, saved, markdown)
        self.store.set_status(case_id, S.PUBLISHING)
        self._emit(case_id, "report_drafted", f"report v{saved} drafted (overall risk: {report.overall_risk})",
                   stage="synthesizing")

    async def _light_revision(self, case_id: str, previous: tuple, meta: dict[str, Any]) -> bool:
        """Reviewer revision through the editor. True = done (new version, figures carried over);
        False = the editor routed to a full rewrite (or failed) and the writer takes over."""
        old_version, report = previous[0], previous[1]
        layout = (meta.get("layout_review") or {}).get(str(old_version)) or []
        notes = [n for n in (self.store.get_annotation(case_id, i) for i in meta.get("revision_annotations") or [])
                 if n is not None]
        figures = self.store.list_figures(case_id, report_version=old_version, statuses=["selected"])
        self._emit(case_id, "stage", f"revising report v{old_version}: editor reviewing the requested changes",
                   stage="synthesizing")
        try:
            plan = await run_editor(self.services, case_id, report, old_version,
                                    feedback=meta.get("revision_feedback") or "", notes=notes, figures=figures,
                                    language=self.wf.report_language, layout=layout)
        except Exception as exc:  # noqa: BLE001 - the full rewrite is the fallback
            self._emit(case_id, "warning", f"editor failed ({type(exc).__name__}: {exc}); rewriting the report",
                       stage="synthesizing")
            return False
        if plan.route != "edit" or not plan.edits:
            self._emit(case_id, "stage", f"full rewrite: {plan.reason}", stage="synthesizing",
                       data={"route": plan.route, "reason": plan.reason})
            return False
        allowed = self.store.reference_numbers(case_id)
        result = apply_edits(report, plan.edits, figures, allowed)
        if not result.applied:
            self._emit(case_id, "warning", f"no edit could be applied ({'; '.join(result.problems)[:300]}); "
                                           "rewriting the report", stage="synthesizing")
            return False
        removed = clean_citations(result.report, allowed)
        fixed = await fix_rendering(self.services, case_id, result.report, figures, language=self.wf.report_language,
                                    edit_problems=result.problems,
                                    emit=lambda k, m: self._emit(case_id, k, m, stage="synthesizing"))
        result.report = fixed.report
        result.captions.update(fixed.captions)
        result.dropped_figures |= fixed.dropped_figures
        result.applied += fixed.applied
        new_version = old_version + 1
        carried = []
        for fig in figures:  # same files, new records for the new version
            if fig.id in result.dropped_figures:
                continue
            carried.append(fig.model_copy(update={
                "id": self.store.next_id(case_id, "G"), "report_version": new_version,
                "caption": result.captions.get(fig.id, fig.caption)}))
        update_ownership_gaps(self.services, case_id, result.report)
        markdown = render_report(self.store, case_id, result.report, new_version, figures=carried)
        version = self.store.save_report(case_id, result.report, markdown)
        for fig in carried:
            self.store.save_figure(fig.model_copy(update={"report_version": version}))
        self.store.update_meta(case_id, revision_instructions=None, revision_light=None, revision_feedback=None,
                               revision_annotations=None)
        self._write_report_file(case_id, version, markdown)
        self.store.set_status(case_id, S.PUBLISHING)
        problems = result.problems + ([f"removed {removed} citation(s) to unknown references"] if removed else []) \
            + [f"{b}: {m}" for b, m in fixed.remaining]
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
        """Figure-only revision of the latest report version."""
        version, report, _, _ = self.store.latest_report(case_id)
        scope_row = self.store.latest_scope(case_id)
        feedback = self.store.get_meta(case_id).get("figure_feedback", "")
        self._emit(case_id, "stage", f"illustrating report v{version}" + (" (figure revision)" if feedback else ""),
                   stage="illustrating")
        await run_illustration(self.services, case_id, version, report, scope_row[1] if scope_row else None,
                               feedback=feedback or "Revise the figures.")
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
        meta = self.store.get_meta(case_id)
        files = (result or {}).get("files") or (meta.get("report_files") or {}).get(str(version), {})
        layout = (result or {}).get("layout") or (meta.get("layout_review") or {}).get(str(version), [])
        figures = [{"id": f.id, "kind": f.kind, "title": f.title, "section": f.section, "caption": f.caption}
                   for f in self.store.list_figures(case_id, report_version=version, statuses=["selected"])]
        return {"version": version, "markdown": markdown, "overall_risk": report.overall_risk,
                "files": files, "figures": figures, "layout_review": layout,
                "render_issues": [{"block": b, "problem": m} for b, m in lint_report(report)]}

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
            questions = [q.strip() for q in (response.get("questions") or ([text] if text else [])) if q.strip()]
            if not questions:
                raise ValueError("research requires at least one question")
            ids = []
            for q in questions:
                qid = self.store.new_board_id(case_id, "question")
                self.store.save_item(case_id, "question", QuestionRecord(id=qid, question=q, origin="user"))
                ids.append(qid)
            inv = Investigation(self.services, case_id, emit=self._emit_fn(case_id))
            st = inv.state()
            st.update(finish_reviews=0, idle=0)
            st["news"].append(f"After reading report v{version}, the user asked for more research: "
                              + "; ".join(f"{i}: {q}" for i, q in zip(ids, questions)))
            inv.save(st)
            self.store.update_meta(case_id, revision_instructions=(
                "Integrate the additional research on: " + "; ".join(questions)))
            self._resolve(case_id, response)
            self.store.set_status(case_id, S.INVESTIGATING)
            self._emit(case_id, "human", f"additional research requested: {questions}", stage="review")
        else:
            raise ValueError(f"unknown review action {action!r}; expected one of {ACTIONS['review_report']}")

    # ---------------------------------------------------------------- task retry
    def requeue_tasks(self, case_id: str) -> list[str]:
        """Queue failed / partial research tasks again (web "Retry failed tasks").

        The case returns to the investigation; the supervisor receives the new results and the
        report is rewritten afterwards. Archived sources and references are kept.
        """
        case = self.store.get_case(case_id)
        if case is None or case["status"] not in _AFTER_SCOPE:
            raise ValueError("the investigation has not started yet")
        ids = [t["id"] for t in self.store.list_tasks(case_id) if t["status"] in RETRYABLE_TASK_STATUSES]
        if not ids:
            raise ValueError("there are no failed or partial tasks")
        for tid in ids:
            self.store.update_task(case_id, tid, status="pending")
        if self.store.latest_report(case_id):
            self.store.update_meta(case_id, revision_instructions=(
                f"Integrate the results of the re-run research tasks ({', '.join(ids)})."))
        inv = Investigation(self.services, case_id, emit=self._emit_fn(case_id))
        st = inv.state()
        st.update(finish_reviews=0, idle=0)
        st["news"].append(f"The user re-queued failed research tasks: {', '.join(ids)}.")
        inv.save(st)
        self._resolve(case_id, {"action": "retry_tasks", "tasks": ids})
        self.store.set_status(case_id, S.INVESTIGATING)
        self._emit(case_id, "human", f"retrying research task(s): {', '.join(ids)}", stage="investigating",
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
            kind = WAITING[status]
            return self._interrupt(case_id, kind, self._payload_for(case_id, kind))
        kind = pending["kind"]
        return Outcome(case_id, status, interrupt=Interrupt(pending["id"], kind, pending["payload"], ACTIONS[kind]))

    def _payload_for(self, case_id: str, kind: str) -> dict[str, Any]:
        if kind == "supply_source":
            return self.store.get_meta(case_id)["source_request"]
        if kind == "confirm_scope":
            return self._scope_payload(case_id)
        return self._review_payload(case_id, self.store.latest_report(case_id)[0])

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

    def _emit_fn(self, case_id: str):
        def emit(kind: str, message: str, *, stage: str = "", data: dict | None = None) -> None:
            self._emit(case_id, kind, message, stage=stage, data=data)

        return emit
