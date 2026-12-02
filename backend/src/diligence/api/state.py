"""Case state snapshots and the mapping of workflow checkpoints onto AG-UI interrupts."""

from __future__ import annotations

from typing import Any

from ag_ui.core import Interrupt

from ..storage.store import CaseStatus as S
from ..workflow.orchestrator import ACTIONS

STAGE_ORDER = [
    ("clarifying", "Scope", (S.NEW, S.CLARIFYING, S.AWAIT_SCOPE)),
    ("investigating", "Investigate", (S.INVESTIGATING,)),
    ("synthesizing", "Write", (S.SYNTHESIZING, S.ILLUSTRATING)),
    ("publishing", "Publish", (S.PUBLISHING,)),
    ("review", "Review", (S.AWAIT_REVIEW,)),
    ("done", "Done", (S.DONE,)),
]
WAITING_STATUSES = (S.AWAIT_SCOPE, S.AWAIT_REVIEW)

INTERRUPT_MESSAGES = {
    "confirm_scope": "Agree on the investigation: check who is investigated, select, edit or add questions, "
                     "or reply to the clarify agent.",
    "review_report": "Review the report: accept it, request a revision (annotations), redo figures or ask for "
                     "more research.",
}

_TEXT = {"type": "string"}
RESPONSE_SCHEMAS: dict[str, dict[str, Any]] = {
    "confirm_scope": {
        "type": "object", "required": ["action"],
        "properties": {"action": {"enum": ACTIONS["confirm_scope"]}, "text": _TEXT, "notes": _TEXT,
                       "purpose": _TEXT, "depth": _TEXT, "token_budget": {"type": "integer", "minimum": 0},
                       "questions": {"type": "array", "items": {"type": "object", "properties": {
                           "question": _TEXT, "why": _TEXT}}, "description": "Selected / edited questions"}},
    },
    "review_report": {
        "type": "object", "required": ["action"],
        "properties": {"action": {"enum": ACTIONS["review_report"]}, "instructions": _TEXT, "feedback": _TEXT,
                       "questions": {"type": "array", "items": _TEXT},
                       "annotation_ids": {"type": "array", "items": _TEXT}},
    },
}


def stage_of(status: str) -> str:
    for key, _, statuses in STAGE_ORDER:
        if status in statuses:
            return key
    return status


def to_agui_interrupt(case_id: str, interrupt: dict[str, Any]) -> Interrupt:
    kind = interrupt["kind"]
    return Interrupt(
        id=str(interrupt["id"]), reason=f"diligence:{kind}", message=INTERRUPT_MESSAGES.get(kind, kind),
        response_schema=RESPONSE_SCHEMAS.get(kind),
        metadata={"case_id": case_id, "kind": kind, "actions": interrupt.get("actions") or ACTIONS.get(kind, []),
                  "payload": interrupt.get("payload") or {}},
    )


def case_summary(services, runs, case: dict[str, Any]) -> dict[str, Any]:
    store = services.store
    case_id = case["id"]
    meta = store.get_meta(case_id)
    latest = store.latest_report(case_id)
    pending = store.pending_interrupt(case_id)
    return {
        "id": case_id, "title": case["title"], "request": case["request"], "status": case["status"],
        "stage": stage_of(case["status"]), "created_at": case["created_at"], "updated_at": case["updated_at"],
        "total_tokens": case["total_tokens"], "running": runs.active(case_id), "pausing": runs.pausing(case_id),
        "pending": pending["kind"] if pending and case["status"] in WAITING_STATUSES else None,
        "open_questions": len(store.list_items(case_id, "user_question", statuses=["open"])),
        "memory_pending": len(services.memory.pending_for(case_id)) if services.memory is not None else 0,
        "overall_risk": latest[1].overall_risk if latest else None,
        "report_version": latest[0] if latest else None,
        "report_status": latest[3] if latest else None,
        "archived": bool(meta.get("archived")),
        "options": meta.get("options") or {},
        "budget": _budget(services, case_id),
        "refusal": meta.get("refusal"),
    }


def _budget(services, case_id: str) -> dict[str, Any]:
    from ..workflow.budget import budget_state

    b = budget_state(services, case_id)
    wf = services.workflow_for(case_id)
    return {"used": b.used, "budget": b.budget, "phase": b.phase, "wrap_up_requested": b.requested,
            "depth": (services.store.get_meta(case_id).get("options") or {}).get("depth") or wf.depth,
            "estimate": wf.estimate_tokens((services.store.get_meta(case_id).get("options") or {}).get("depth")
                                           or wf.depth),
            "stopped_by": services.store.get_meta(case_id).get("stopped_by")}


def case_state(services, runs, case_id: str) -> dict[str, Any]:
    """STATE_SNAPSHOT payload: everything the overview / header needs, without large documents."""
    store = services.store
    case = store.get_case(case_id)
    if case is None:
        return {"case_id": case_id, "missing": True}
    summary = case_summary(services, runs, case)
    meta = store.get_meta(case_id)

    def by_status(items) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in items:
            out[it.status] = out.get(it.status, 0) + 1
        return out

    questions = store.list_items(case_id, "question")
    claims = store.list_items(case_id, "claim")
    refs = store.list_references(case_id)
    tasks = [{"id": t["id"], "question": t["task"].question, "status": t["status"], "refs": len(t["refs"]),
              "follow_up_of": t["task"].follow_up_of} for t in store.list_tasks(case_id)]
    user_questions = [u.model_dump() for u in store.list_items(case_id, "user_question", statuses=["open"])]
    inv = meta.get("investigation") or {}
    pending = store.pending_interrupt(case_id)
    interrupt = None
    if pending and case["status"] in WAITING_STATUSES:
        interrupt = {"id": pending["id"], "kind": pending["kind"], "actions": ACTIONS[pending["kind"]],
                     "message": INTERRUPT_MESSAGES.get(pending["kind"], "")}
    stage = summary["stage"]
    reached = next((i for i, (k, _, _) in enumerate(STAGE_ORDER) if k == stage), 0)
    if case["status"] == S.DONE:
        reached = len(STAGE_ORDER)  # every stage completed
    return {
        "case_id": case_id, **summary,
        "stages": [{"key": k, "label": label, "state": "done" if i < reached else ("current" if i == reached else "todo")}
                   for i, (k, label, _) in enumerate(STAGE_ORDER)],
        "counts": {
            "sources": len(store.list_sources(case_id)), "references": len(refs),
            "excerpts": sum(len(r.excerpts) for r in refs),
            "questions": len(questions), "questions_by_status": by_status(questions),
            "claims": len(claims), "claims_by_status": by_status(claims),
            "reviews_open": len(store.list_items(case_id, "review", statuses=["open"])),
            "annotations_open": len(store.list_annotations(case_id, statuses=["open"])),
        },
        "round": int(inv.get("round") or 0),
        "tasks": tasks,
        "user_questions": user_questions,
        "interrupt": interrupt,
        "last_outcome": runs.last_outcome.get(case_id),
    }
