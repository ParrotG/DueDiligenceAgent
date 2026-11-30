"""Case state snapshots and the mapping of workflow checkpoints onto AG-UI interrupts."""

from __future__ import annotations

from typing import Any

from ag_ui.core import Interrupt

from ..storage.store import CaseStatus as S
from ..workflow.orchestrator import ACTIONS

STAGE_ORDER = [
    ("briefing", "Brief", (S.NEW, S.BRIEFING, S.AWAIT_BRIEF)),
    ("planning", "Plan", (S.PLANNING, S.AWAIT_PLAN)),
    ("research", "Research", (S.RESEARCHING,)),
    ("verifying", "Verify", (S.VERIFYING,)),
    ("synthesizing", "Write", (S.SYNTHESIZING,)),
    ("illustrating", "Illustrate", (S.ILLUSTRATING,)),
    ("publishing", "Publish", (S.PUBLISHING,)),
    ("review", "Review", (S.AWAIT_REVIEW,)),
    ("done", "Done", (S.DONE,)),
]

INTERRUPT_MESSAGES = {
    "confirm_brief": "Confirm the research brief (who exactly is being investigated) or ask for a revision.",
    "approve_plan": "Approve the research plan, edit or drop tasks, or ask for a revision.",
    "review_report": "Review the report: accept it, request a revision (annotations), redo figures, "
                     "add research or return to the brief.",
}

_TEXT = {"type": "string"}
RESPONSE_SCHEMAS: dict[str, dict[str, Any]] = {
    "confirm_brief": {
        "type": "object", "required": ["action"],
        "properties": {"action": {"enum": ACTIONS["confirm_brief"]}, "notes": _TEXT, "feedback": _TEXT,
                       "brief": {"type": "object", "description": "Edited ResearchBrief (optional)"}},
    },
    "approve_plan": {
        "type": "object", "required": ["action"],
        "properties": {"action": {"enum": ACTIONS["approve_plan"]}, "feedback": _TEXT,
                       "drop_tasks": {"type": "array", "items": _TEXT},
                       "tasks": {"type": "array", "items": {"type": "object"},
                                 "description": "Edited task list (optional)"}},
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
        "pending": pending["kind"] if pending and case["status"] in (S.AWAIT_BRIEF, S.AWAIT_PLAN, S.AWAIT_REVIEW)
        else None,
        "overall_risk": latest[1].overall_risk if latest else None,
        "report_version": latest[0] if latest else None,
        "report_status": latest[3] if latest else None,
        "archived": bool(meta.get("archived")),
        "options": meta.get("options") or {},
    }


def case_state(services, runs, case_id: str) -> dict[str, Any]:
    """STATE_SNAPSHOT payload: everything the overview / header needs, without large documents."""
    store = services.store
    case = store.get_case(case_id)
    if case is None:
        return {"case_id": case_id, "missing": True}
    summary = case_summary(services, runs, case)
    findings = store.list_findings(case_id)
    by_status: dict[str, int] = {}
    for f in findings:
        by_status[f.status] = by_status.get(f.status, 0) + 1
    tasks = [{"id": t["id"], "title": t["task"].title, "dimension": t["task"].dimension, "status": t["status"],
              "priority": t["task"].priority} for t in store.list_tasks(case_id)]
    pending = store.pending_interrupt(case_id)
    interrupt = None
    if pending and case["status"] in (S.AWAIT_BRIEF, S.AWAIT_PLAN, S.AWAIT_REVIEW):
        interrupt = {"id": pending["id"], "kind": pending["kind"], "actions": ACTIONS[pending["kind"]],
                     "message": INTERRUPT_MESSAGES.get(pending["kind"], "")}
    stage = summary["stage"]
    reached = next((i for i, (k, _, _) in enumerate(STAGE_ORDER) if k == stage), 0)
    if case["status"] == S.DONE:
        reached = len(STAGE_ORDER)  # every stage completed
    return {
        "case_id": case_id, **summary,
        "budget_tokens": services.settings.workflow.max_case_tokens,
        "stages": [{"key": k, "label": label, "state": "done" if i < reached else ("current" if i == reached else "todo")}
                   for i, (k, label, _) in enumerate(STAGE_ORDER)],
        "counts": {
            "sources": len(store.list_sources(case_id)), "evidence": len(store.list_evidence(case_id)),
            "findings": len(findings), "findings_by_status": by_status,
            "datapoints": len(store.list_datapoints(case_id)),
            "annotations_open": len(store.list_annotations(case_id, statuses=["open"])),
        },
        "tasks": tasks,
        "interrupt": interrupt,
        "last_outcome": runs.last_outcome.get(case_id),
    }
