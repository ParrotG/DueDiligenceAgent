"""Memory: lessons and preferences learned across runs.

How it works

* **Nomination.** Working agents decide themselves what is worth learning: they call
  ``note_lesson`` (the case assistant ``remember``) when the user states or reveals a preference,
  a method clearly works or fails, a source behaves in a way worth knowing, or a mistake recurs.
  There are no fixed learning checkpoints.
* **Curation.** Each nomination wakes the memory curator (in the background). It reads the
  nominations with the existing lessons and the user's own words, and adds, updates, merges or
  retires lessons, or skips the nomination. It decides the scope: ``case`` (this investigation
  only) or ``global`` (any investigation: it must survive swapping the subject).
* **Gate.** Deterministic rules applied to the curator's decisions:
  - a user quote counts only if it is found verbatim in what the user wrote in this case;
  - a global lesson must not mention the subject (name, aliases, related entities); otherwise it
    stays with the case;
  - inferred global lessons, and inferred changes to global lessons, wait for the user's
    approval (a *proposal*); only an explicit, verified request of the user changes global
    memory directly. Case lessons apply at once (``memory.auto_activate_case``).
* **Use.** Each role's prompt gets the active lessons for that role (case lessons first, then
  global ones, capped at ``memory.max_per_role``); the activity log records which ones.

Lessons are visible and editable in the web UI (Memory dialog, right panel card).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Iterable

from .schemas import (
    MEMORY_ROLES,
    CuratorDecision,
    CuratorTurn,
    LessonEvidence,
    LessonNote,
    LessonProposal,
    LessonRecord,
    UserQuestionRecord,
)
from .storage.lessons import LessonStore
from .storage.store import utcnow

log = logging.getLogger(__name__)

_CORP_WORDS = {"the", "inc", "inc.", "ltd", "ltd.", "limited", "group", "holdings", "company", "corp", "corp.",
               "corporation", "plc", "co", "co.", "llc", "sa", "ag", "gmbh", "bhd", "pte", "tbk"}


def norm(text: str) -> str:
    text = (text or "").lower().replace("“", '"').replace("”", '"').replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def clean_roles(roles: Iterable[str]) -> list[str]:
    out = []
    for r in roles or []:
        r = str(r).strip().lower()
        r = {"writer": "synthesizer", "report_writer": "synthesizer", "revision_editor": "editor",
             "case_assistant": "copilot", "assistant": "copilot", "research": "researcher"}.get(r, r)
        if r in MEMORY_ROLES and r not in out:
            out.append(r)
    return out


class Memory:
    def __init__(self, services):
        self.services = services
        self.lessons = LessonStore(services.db)
        self._task: asyncio.Task | None = None
        self._again = False

    @property
    def cfg(self):
        return self.services.settings.memory

    def _emit(self, case_id: str | None, message: str, data: dict | None = None, agent: str = "curator") -> None:
        self.services.events.emit(case_id or None, "memory", message, stage="memory", agent=agent, data=data)

    # ================================================================ use
    def for_role(self, role: str, case_id: str | None) -> list[LessonRecord]:
        if not self.cfg.enabled or role not in MEMORY_ROLES:
            return []
        rows = self.lessons.list(case_id=case_id or "", statuses=["active"], role=role)
        rows.sort(key=lambda x: (x.scope != "case", x.origin != "user", -x.uses, x.created_at))
        return rows[: max(0, self.cfg.max_per_role)]

    def prompt_block(self, role: str, case_id: str | None, *, agent_label: str = "") -> str:
        """The "Lessons and preferences" prompt section for one agent run (records the use)."""
        rows = self.for_role(role, case_id)
        if not rows:
            return ""
        lines = ["## Lessons and preferences",
                 "Learned from earlier work and from the user's feedback (memory). Follow them where they apply; "
                 "the instructions of this case and the user's latest requests take precedence, and lessons for "
                 "this case take precedence over general ones."]
        for x in rows:
            where = "this case" if x.scope == "case" else "all investigations"
            lines.append(f"- [{x.id}] ({x.kind}, {where}) {x.text}" + (f" When: {x.when}" if x.when else ""))
            if x.example_after:   # few-shot: show what following the lesson looks like
                lines.append("  Example" + (f" – instead of: \"{_clip(x.example_before)}\"" if x.example_before else "")
                             + f" – write: \"{_clip(x.example_after)}\"")
        ids = [x.id for x in rows]
        self.lessons.mark_used(ids)
        if case_id:
            self._emit(case_id, f"{agent_label or role} follows {len(ids)} lesson(s): {', '.join(ids)}",
                       {"type": "applied", "lessons": ids, "role": role}, agent=agent_label or role)
        return "\n".join(lines)

    # ========================================================= nomination
    def nominate(self, note: LessonNote) -> LessonNote:
        note.roles = clean_roles(note.roles) or clean_roles([note.by.split(":", 1)[0]])
        note.text, note.why = note.text.strip(), note.why.strip()
        note = self.lessons.add_note(note)
        self._emit(note.case_id, f"{note.by} noted a {note.kind}: {note.text[:160]}",
                   {"type": "noted", "note": note.id, "roles": note.roles}, agent=note.by or "agent")
        self.kick()
        return note

    def kick(self) -> None:
        """Wake the curator (background) if there are pending nominations."""
        if not self.cfg.enabled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is not None and not self._task.done():
            self._again = True
            return
        self._task = loop.create_task(self._drain())

    async def wait_idle(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)

    async def _drain(self) -> None:
        while True:
            self._again = False
            pending = self.lessons.list_notes(statuses=["pending"], limit=500)
            if not pending:
                if not self._again:
                    return
                continue
            case_id = pending[0].case_id
            batch = [n for n in pending if n.case_id == case_id][: max(1, self.cfg.curator_batch)]
            try:
                await self.curate(case_id, batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed batch must not block the queue
                log.exception("memory curator failed")
                for n in batch:
                    n.status, n.outcome = "failed", f"curator failed: {_describe(exc)}"[:300]
                    self.lessons.save_note(n)
                self.services.events.emit(case_id, "warning", f"memory curator failed: {exc}"[:300],
                                          stage="memory", agent="curator")

    async def curate(self, case_id: str, notes: list[LessonNote]) -> CuratorTurn:
        from .roles.curator import run_curator

        turn = await run_curator(self.services, case_id, notes)
        self.apply(case_id, notes, turn)
        return turn

    # ============================================================== gate
    def user_haystack(self, case_id: str, notes: Iterable[LessonNote] = ()) -> str:
        """Everything the user wrote in this case (normalised), to verify quotes."""
        store = self.services.store
        parts: list[str] = []
        case = store.get_case(case_id) or {}
        parts.append(case.get("request", ""))
        meta = store.get_meta(case_id)
        parts += [m.get("text", "") for m in meta.get("clarify") or [] if m.get("role") == "user"]
        for it in store.list_interrupts(case_id):
            parts += _strings(it.get("response"))
        parts += [n.comment for n in store.list_annotations(case_id)]
        parts += [u.answer for u in store.list_items(case_id, "user_question") if isinstance(u, UserQuestionRecord)]
        for m in store.get_chat(case_id):
            if m.get("role") == "user":
                parts += _strings(m.get("content"))
        parts += [n.user_context for n in notes]
        return norm("\n".join(p for p in parts if p))

    def verified(self, quote: str, haystack: str) -> bool:
        q = norm(quote).strip(" \"'.,;:!?。，；：！？「」")
        return len(q) >= 6 and q in haystack

    def subject_terms(self, case_id: str) -> list[str]:
        store = self.services.store
        terms: list[str] = []
        case = store.get_case(case_id) or {}
        names = [case.get("title", "")]
        row = store.latest_scope(case_id)
        if row:
            scope = row[1]
            names.append(scope.subject_name)
            terms += [a.name for a in scope.aliases] + [r.name for r in scope.related_entities]
        rep = store.latest_report(case_id)
        if rep:
            names.append(rep[1].subject)
        for name in names:
            name = (name or "").strip()
            if not name:
                continue
            terms.append(name)
            words = [w for w in re.split(r"[\s,()]+", name) if w]
            if words and words[0].lower() not in _CORP_WORDS:
                terms.append(words[0])
        return [t for t in dict.fromkeys(t.strip() for t in terms) if len(t) >= 4]

    @staticmethod
    def mentions(text: str, terms: list[str]) -> str:
        low = (text or "").lower()
        for t in terms:
            if re.search(r"(?<![\w])" + re.escape(t.lower()) + r"(?![\w])", low):
                return t
        return ""

    # ============================================================= apply
    def apply(self, case_id: str, notes: list[LessonNote], turn: CuratorTurn) -> list[str]:
        """Apply the curator's decisions under the gate rules. Returns readable outcome lines."""
        by_id = {n.id: n for n in notes}
        hay = self.user_haystack(case_id, notes)
        terms = self.subject_terms(case_id)
        handled: set[int] = set()
        out: list[str] = []
        for d in turn.decisions:
            ns = [by_id[i] for i in d.notes if i in by_id]
            handled.update(n.id for n in ns)
            try:
                lesson_id, outcome = self._apply_one(case_id, d, ns, hay, terms)
            except ValueError as exc:
                lesson_id, outcome = "", f"not applied: {exc}"
            for n in ns:
                n.status, n.outcome, n.lesson_id = "done", outcome, lesson_id
                self.lessons.save_note(n)
            out.append(outcome)
            self._emit(case_id, outcome, {"type": d.action, "lesson": lesson_id, "notes": [n.id for n in ns],
                                          "reason": d.reason})
        for n in notes:
            if n.id not in handled:
                n.status, n.outcome = "done", "not addressed by the curator"
                self.lessons.save_note(n)
        return out

    def _apply_one(self, case_id: str, d: CuratorDecision, ns: list[LessonNote], hay: str,
                   terms: list[str]) -> tuple[str, str]:
        if d.action == "skip":
            return "", "skipped: " + (d.reason or "not worth keeping")
        now = utcnow()
        roles = clean_roles(d.roles) or clean_roles(r for n in ns for r in n.roles) \
            or clean_roles(n.by.split(":", 1)[0] for n in ns)
        quote = d.user_quote.strip()
        verified = bool(quote) and self.verified(quote, hay)
        explicit = verified and d.explicit
        origin = "user" if verified else "inferred"
        evidence = [LessonEvidence(case_id=case_id, by=n.by, note=n.why or n.text, at=now,
                                   quote=quote if verified else "") for n in ns] \
            or [LessonEvidence(case_id=case_id, by="curator", note=d.why or d.reason, at=now,
                               quote=quote if verified else "")]
        text, when = d.text.strip(), d.when.strip()
        scope, note = d.scope, ""
        if scope == "global" and (hit := self.mentions(f"{text} {when}", terms)):
            scope, note = "case", f" (kept with this case: mentions '{hit}')"
        reason = d.why or d.reason

        if d.action == "add" or (d.action in ("update", "merge") and not self.lessons.get(d.target or "-")):
            if not text:
                raise ValueError("no lesson text")
            before, after = _example(ns)
            rec = LessonRecord(id=self.lessons.next_id(), kind=d.kind, scope="case", case_id=case_id, roles=roles,
                               text=text, when=when, why=d.why.strip(), origin=origin, evidence=evidence,
                               example_before=before, example_after=after,
                               status="active" if (self.cfg.auto_activate_case or explicit) else "proposed")
            if scope == "global":
                if explicit:
                    rec.scope, rec.status = "global", "active"
                else:
                    rec.proposal = LessonProposal(action="promote", reason=reason, created_at=now)
            self.lessons.save(rec, actor="curator", action="added", data={"decision": d.model_dump()})
            where = "for all investigations" if rec.scope == "global" else "for this case"
            ask = "; proposed for all investigations (needs your approval)" if rec.proposal else ""
            pending = " (waiting for approval)" if rec.status == "proposed" else ""
            return rec.id, f"added {rec.id} {where}{pending}{ask}{note}: {text[:160]}"

        target = self.lessons.get(d.target)
        assert target is not None
        if target.scope == "case" and target.case_id != case_id:
            raise ValueError(f"{target.id} belongs to another case")
        direct = target.scope == "case" or explicit
        if d.action in ("update", "merge"):
            changes = {"text": text or target.text, "when": when if d.when.strip() else target.when,
                       "roles": roles or target.roles, "kind": d.kind or target.kind}
            if direct:
                target = target.model_copy(update=changes)
                target.why = d.why.strip() or target.why
                target.evidence = (target.evidence + evidence)[-8:]
                before, after = _example(ns)
                if after:
                    target.example_before, target.example_after = before, after
                if verified:
                    target.origin = "user"
                msg = f"updated {target.id}"
            else:
                target.proposal = LessonProposal(action="update", reason=reason, created_at=now, **changes)
                msg = f"proposed a change to {target.id} (needs your approval)"
            if target.scope == "case" and scope == "global" and target.status != "retired":
                if explicit:
                    target.scope = "global"
                    msg += ", now for all investigations"
                elif target.proposal is None:
                    target.proposal = LessonProposal(action="promote", reason=reason, created_at=now)
                    msg += "; proposed for all investigations (needs your approval)"
            self.lessons.save(target, actor="curator", action="updated" if direct else "proposed update",
                              data={"decision": d.model_dump()})
            for mid in d.merge_from if d.action == "merge" else []:
                other = self.lessons.get(mid)
                if other is None or other.id == target.id or (other.scope == "case" and other.case_id != case_id):
                    continue
                if other.scope == "case" or explicit:
                    other.status = "retired"
                    self.lessons.save(other, actor="curator", action=f"merged into {target.id}")
                else:
                    other.proposal = LessonProposal(action="retire", reason=f"merged into {target.id}",
                                                    created_at=now)
                    self.lessons.save(other, actor="curator", action=f"proposed merge into {target.id}")
                msg += f"; merged {other.id}"
            return target.id, msg + note + f": {(text or target.text)[:160]}"

        # retire
        if direct:
            target.status = "retired"
            self.lessons.save(target, actor="curator", action="retired", data={"reason": reason})
            return target.id, f"retired {target.id}: {reason[:160]}"
        target.proposal = LessonProposal(action="retire", reason=reason, created_at=now)
        self.lessons.save(target, actor="curator", action="proposed retirement", data={"reason": reason})
        return target.id, f"proposed to retire {target.id} (needs your approval): {reason[:160]}"

    # ======================================================== user actions
    def create(self, *, text: str, kind: str = "preference", roles: list[str], scope: str = "global",
               case_id: str | None = None, when: str = "", why: str = "", example_before: str = "",
               example_after: str = "") -> LessonRecord:
        roles = clean_roles(roles)
        if not text.strip() or not roles:
            raise ValueError("a lesson needs text and at least one role")
        if scope == "case" and not case_id:
            raise ValueError("a case lesson needs a case")
        rec = LessonRecord(id=self.lessons.next_id(), kind=kind, scope=scope, case_id=case_id, roles=roles,
                           text=text.strip(), when=when.strip(), why=why.strip(), origin="user", status="active",
                           example_before=example_before.strip(), example_after=example_after.strip(),
                           evidence=[LessonEvidence(case_id=case_id or "", by="user", note="added by the user",
                                                    at=utcnow())])
        self.lessons.save(rec, actor="user", action="added")
        self._emit(case_id, f"you added {rec.id}: {rec.text[:160]}", {"type": "user", "lesson": rec.id}, agent="user")
        return rec

    def edit(self, lesson_id: str, **fields: Any) -> LessonRecord:
        rec = self._get(lesson_id)
        allowed = {k: v for k, v in fields.items() if v is not None and k in
                   ("text", "when", "why", "kind", "roles", "status", "scope", "case_id", "example_before",
                    "example_after")}
        if "roles" in allowed:
            allowed["roles"] = clean_roles(allowed["roles"])
            if not allowed["roles"]:
                raise ValueError("at least one role is required")
        if allowed.get("status") not in (None, "active", "retired"):
            raise ValueError("status must be active or retired")
        if allowed.get("scope") == "case":
            allowed["case_id"] = allowed.get("case_id") or rec.case_id or next(
                (e.case_id for e in rec.evidence if e.case_id), None)
            if not allowed["case_id"]:
                raise ValueError("a case lesson needs a case")
        before = rec.model_dump(include=set(allowed))
        rec = rec.model_copy(update=allowed)
        if rec.scope == "case" and not rec.case_id:
            raise ValueError("a case lesson needs a case")
        self.lessons.save(rec, actor="user", action="edited", data={"before": before, "after": allowed})
        return rec

    def decide(self, lesson_id: str, approve: bool) -> LessonRecord:
        """Approve / reject the lesson's pending proposal (or a lesson waiting for approval)."""
        rec = self._get(lesson_id)
        p = rec.proposal
        if p is not None:
            if approve:
                if p.action == "promote":
                    rec.scope = "global"
                elif p.action == "update":
                    rec.text, rec.when = p.text or rec.text, p.when
                    rec.roles = clean_roles(p.roles) or rec.roles
                    rec.kind = p.kind if p.kind in ("preference", "lesson") else rec.kind
                elif p.action == "retire":
                    rec.status = "retired"
                if rec.status == "proposed":
                    rec.status = "active"
            rec.proposal = None
            self.lessons.save(rec, actor="user", action=f"{'approved' if approve else 'rejected'} {p.action}",
                              data=p.model_dump())
        elif rec.status == "proposed":
            rec.status = "active" if approve else "rejected"
            self.lessons.save(rec, actor="user", action="approved" if approve else "rejected")
        else:
            raise ValueError(f"{rec.id} has nothing to approve")
        return rec

    def delete(self, lesson_id: str) -> None:
        if not self.lessons.delete(self._get(lesson_id).id):
            raise KeyError(lesson_id)

    def pending_for(self, case_id: str) -> list[LessonRecord]:
        """Lessons that wait for the user's decision and concern this case."""
        rows = self.lessons.list(case_id=case_id, statuses=["proposed", "active"])
        return [x for x in rows if x.status == "proposed" or x.proposal is not None
                if x.scope == "case" or any(e.case_id == case_id for e in x.evidence)]

    def export(self) -> list[dict]:
        return [x.model_dump() for x in self.lessons.list()]

    def import_(self, items: list[dict]) -> int:
        n = 0
        for raw in items:
            rec = LessonRecord.model_validate({**raw, "id": self.lessons.next_id(), "uses": 0, "last_used": ""})
            rec.roles = clean_roles(rec.roles)
            if not rec.roles or not rec.text.strip() or (rec.scope == "case" and not rec.case_id):
                continue
            self.lessons.save(rec, actor="user", action="imported", data={"from": raw.get("id")})
            n += 1
        return n

    def _get(self, lesson_id: str) -> LessonRecord:
        rec = self.lessons.get(lesson_id)
        if rec is None:
            raise KeyError(lesson_id)
        return rec


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _clip(text: str, n: int = 320) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _example(notes) -> tuple[str, str]:
    """The worked example (before, after) of the first nomination that carries one."""
    for n in notes:
        if (n.example_after or "").strip():
            return (n.example_before or "").strip()[:1500], n.example_after.strip()[:1500]
    return "", ""


def _describe(exc: BaseException) -> str:
    from .llm import describe_error

    return describe_error(exc)
