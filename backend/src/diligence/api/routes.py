"""REST endpoints: cases, scope, investigation board, references, reports, annotations, files, system checks."""

from __future__ import annotations

import difflib
import re
import shutil
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..report.html_builder import block_texts
from ..schemas import AnnotationKind, AnnotationRecord
from ..workflow.orchestrator import Orchestrator
from .agui_workflow import event_row
from .copilot import section_label
from .runs import WAITING, Busy
from .state import case_state, case_summary

router = APIRouter(prefix="/api")


def _svc(request: Request):
    return request.app.state.services


def _runs(request: Request):
    return request.app.state.runs


def _case(request: Request, case_id: str) -> dict[str, Any]:
    case = _svc(request).store.get_case(case_id)
    if case is None:
        raise HTTPException(404, f"unknown case {case_id}")
    return case


# ============================================================================ cases
class NewCase(BaseModel):
    request: str = Field(min_length=3, max_length=4000)
    auto: bool = False                # run without human checkpoints
    start: bool = True
    depth: str | None = None          # depth preset ("quick" | "standard" | "deep"); None = default
    token_budget: int | None = Field(default=None, ge=0)   # tokens for this case (0 = unlimited)


class CasePatch(BaseModel):
    title: str | None = None
    archived: bool | None = None
    auto: bool | None = None
    depth: str | None = None
    token_budget: int | None = Field(default=None, ge=0)


class Control(BaseModel):
    action: Literal["start", "pause", "cancel", "retry_tasks", "wrap_up"]


class SupervisorNote(BaseModel):
    text: str = Field(min_length=2, max_length=2000)


def _options(svc, body) -> dict[str, Any]:
    wf = svc.settings.workflow
    depth = body.depth or wf.depth
    if depth not in wf.presets:
        raise HTTPException(400, f"unknown depth {depth!r}; one of {sorted(wf.presets)}")
    return {"auto": body.auto, "depth": depth,
            "token_budget": wf.token_budget if body.token_budget is None else body.token_budget}


@router.get("/cases")
async def list_cases(request: Request, archived: bool = False) -> list[dict[str, Any]]:
    svc, runs = _svc(request), _runs(request)
    rows = [case_summary(svc, runs, c) for c in svc.store.list_cases(limit=500)]
    return [r for r in rows if archived or not r["archived"]]


@router.post("/cases", status_code=201)
async def create_case(body: NewCase, request: Request) -> dict[str, Any]:
    svc, runs = _svc(request), _runs(request)
    if svc.settings.guardrails.enabled:
        from ..safety.requests import rule_check

        if (verdict := rule_check(body.request)) is not None:
            svc.events.emit(None, "guardrail", f"request refused at creation ({verdict.category})", agent="web",
                            data={"guardrail": "request", "category": verdict.category})
            raise HTTPException(422, f"Request refused: {verdict.reason}")
    case_id = await Orchestrator(svc).start(body.request.strip())
    svc.store.update_meta(case_id, options=_options(svc, body))
    if body.start:
        runs.start(case_id)
    return case_summary(svc, runs, svc.store.get_case(case_id))


@router.get("/cases/{case_id}")
async def get_case(case_id: str, request: Request) -> dict[str, Any]:
    _case(request, case_id)
    return case_state(_svc(request), _runs(request), case_id)


@router.patch("/cases/{case_id}")
async def patch_case(case_id: str, body: CasePatch, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    _case(request, case_id)
    if body.title is not None and body.title.strip():
        svc.store.set_title(case_id, body.title.strip()[:200])
    if body.archived is not None:
        svc.store.update_meta(case_id, archived=True if body.archived else None)
    options = dict(svc.store.get_meta(case_id).get("options") or {})
    if body.auto is not None:
        options["auto"] = body.auto
    if body.depth is not None:
        if body.depth not in svc.settings.workflow.presets:
            raise HTTPException(400, f"unknown depth {body.depth!r}")
        options["depth"] = body.depth
    if body.token_budget is not None:
        options["token_budget"] = body.token_budget
    if body.auto is not None or body.depth is not None or body.token_budget is not None:
        svc.store.update_meta(case_id, options=options)
        if body.depth is not None or body.token_budget is not None:
            svc.events.emit(case_id, "human", f"investigation settings changed: depth={options.get('depth')}, "
                            f"budget={options.get('token_budget') or 'unlimited'}", agent="web",
                            data={"options": options})
    return case_summary(svc, _runs(request), svc.store.get_case(case_id))


@router.delete("/cases/{case_id}", status_code=204)
async def delete_case(case_id: str, request: Request) -> None:
    svc = _svc(request)
    _case(request, case_id)
    if _runs(request).active(case_id):
        raise HTTPException(409, "stop the run before deleting the case")
    svc.store.delete_case(case_id)
    case_dir = svc.settings.case_dir(case_id)
    if case_dir.is_dir() and case_dir.parent == svc.settings.data_dir / "cases":
        shutil.rmtree(case_dir, ignore_errors=True)


@router.post("/cases/{case_id}/control")
async def control(case_id: str, body: Control, request: Request) -> dict[str, Any]:
    svc, runs = _svc(request), _runs(request)
    case = _case(request, case_id)
    if body.action == "start":
        if case["status"] in WAITING:
            raise HTTPException(409, "the case is waiting for a checkpoint decision")
        try:
            runs.start(case_id)
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    elif body.action == "retry_tasks":
        if runs.active(case_id):
            raise HTTPException(409, "stop the run before retrying tasks")
        try:
            Orchestrator(svc).requeue_tasks(case_id)
            runs.start(case_id)
        except (Busy, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
    elif body.action == "pause":
        if not runs.pause(case_id):
            raise HTTPException(409, "the case is not running")
    elif body.action == "wrap_up":
        if case["status"] != "investigating":
            raise HTTPException(409, "wrap-up is only possible during the investigation")
        svc.store.update_meta(case_id, wrap_up=True)
        svc.events.emit(case_id, "human", "wrap-up requested: research stops, the report is written from the "
                        "evidence gathered so far", agent="web", data={"wrap_up": True})
        if not runs.active(case_id):
            try:
                runs.start(case_id)
            except (Busy, ValueError) as exc:
                raise HTTPException(409, str(exc)) from exc
    elif not runs.cancel(case_id):
        raise HTTPException(409, "the case is not running")
    return case_state(svc, runs, case_id)


@router.get("/depths")
async def depths(request: Request) -> dict[str, Any]:
    """Investigation depth presets with their token estimates, and the defaults of new cases."""
    wf = _svc(request).settings.workflow
    return {"default": wf.depth, "token_budget": wf.token_budget, "budget_wrap_up": wf.budget_wrap_up,
            "presets": {name: {"estimate_tokens": wf.estimate_tokens(name),
                               "max_research_tasks": wf.for_case({"depth": name}).max_research_tasks,
                               "researcher_max_turns": wf.for_case({"depth": name}).researcher_max_turns}
                        for name in wf.presets}}


@router.post("/cases/{case_id}/supervisor_note")
async def supervisor_note(case_id: str, body: SupervisorNote, request: Request) -> dict[str, Any]:
    """A note from the user to the supervisor: delivered with its next round."""
    from ..workflow.investigation import Investigation

    svc = _svc(request)
    case = _case(request, case_id)
    if case["status"] not in ("investigating", "await_scope_confirmation", "clarifying", "new"):
        raise HTTPException(409, "notes reach the supervisor only before or during the investigation")
    text = body.text.strip()
    Investigation(svc, case_id, emit=lambda *a, **k: None).add_news(f"Note from the user: {text}")
    svc.events.emit(case_id, "human", f"note to the supervisor: {text[:300]}", agent="web", data={"text": text})
    return {"ok": True}


@router.post("/cases/{case_id}/tasks/{task_id}/close")
async def close_task(case_id: str, task_id: str, request: Request) -> dict[str, Any]:
    """The user closes a pending or running research task (its recorded references are kept)."""
    from ..workflow.investigation import Investigation

    svc = _svc(request)
    _case(request, case_id)
    row = svc.store.get_task(case_id, task_id)
    if row is None:
        raise HTTPException(404, f"unknown task {task_id}")
    if row["status"] not in ("pending", "running"):
        raise HTTPException(409, f"{task_id} is already {row['status']}")
    svc.store.update_task(case_id, task_id, status="cancelled", error="closed by the user")
    Investigation(svc, case_id, emit=lambda *a, **k: None).add_news(
        f"The user closed {task_id} ({row['task'].question[:160]}). Do not reopen it unless asked.")
    svc.events.emit(case_id, "task_closed", f"{task_id} closed by the user", agent="web", data={"task_id": task_id})
    return {"ok": True}


@router.get("/cases/{case_id}/events")
async def events(case_id: str, request: Request, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [event_row(r) for r in _svc(request).store.list_events(case_id, after_id=after, limit=min(limit, 5000))]


@router.get("/cases/{case_id}/interrupt")
async def pending_interrupt(case_id: str, request: Request) -> dict[str, Any] | None:
    case = _case(request, case_id)
    pending = _svc(request).store.pending_interrupt(case_id)
    if pending is None or case["status"] not in WAITING:
        return None
    from ..workflow.orchestrator import ACTIONS
    from .state import INTERRUPT_MESSAGES, RESPONSE_SCHEMAS

    return {"id": pending["id"], "kind": pending["kind"], "actions": ACTIONS[pending["kind"]],
            "message": INTERRUPT_MESSAGES.get(pending["kind"], ""), "payload": pending["payload"],
            "response_schema": RESPONSE_SCHEMAS.get(pending["kind"])}


@router.get("/cases/{case_id}/interrupts")
async def interrupt_history(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return _svc(request).store.list_interrupts(case_id)


@router.get("/cases/{case_id}/usage")
async def usage(case_id: str, request: Request) -> dict[str, Any]:
    case = _case(request, case_id)
    svc = _svc(request)
    return {"total_tokens": case["total_tokens"],
            "by_agent": svc.store.usage_summary(case_id), "by_model": svc.store.models_used(case_id)}


# ============================================================================ scope / board / tasks
@router.get("/cases/{case_id}/scope")
async def scope(case_id: str, request: Request) -> dict[str, Any] | None:
    _case(request, case_id)
    svc = _svc(request)
    row = svc.store.latest_scope(case_id)
    meta = svc.store.get_meta(case_id)
    if row is None:
        return {"version": 0, "confirmed": False, "scope": None, "conversation": meta.get("clarify") or []}
    v, sc, confirmed = row
    return {"version": v, "confirmed": confirmed, "scope": sc.model_dump(), "conversation": meta.get("clarify") or []}


@router.get("/cases/{case_id}/board")
async def board(case_id: str, request: Request) -> dict[str, Any]:
    _case(request, case_id)
    store = _svc(request).store
    inv = store.get_meta(case_id).get("investigation") or {}
    return {
        "questions": [q.model_dump() for q in store.list_items(case_id, "question")],
        "claims": [c.model_dump() for c in store.list_items(case_id, "claim")],
        "reviews": [v.model_dump() for v in store.list_items(case_id, "review")],
        "user_questions": [u.model_dump() for u in store.list_items(case_id, "user_question")],
        "plan": inv.get("plan", ""), "round": int(inv.get("round") or 0),
    }


class UserAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)


@router.post("/cases/{case_id}/user_questions/{item_id}")
async def answer_user_question(case_id: str, item_id: str, body: UserAnswer, request: Request) -> dict[str, Any]:
    """Answer a non-blocking question of the reviewer; the supervisor gets it in its next round."""
    from ..schemas import UserQuestionRecord
    from ..storage.store import utcnow
    from ..workflow.investigation import Investigation

    svc = _svc(request)
    _case(request, case_id)
    item = svc.store.get_item(case_id, item_id)
    if not isinstance(item, UserQuestionRecord):
        raise HTTPException(404, f"unknown question {item_id}")
    if item.status != "open":
        raise HTTPException(409, f"{item_id} is already {item.status}")
    item.answer, item.status, item.answered_at = body.answer.strip(), "answered", utcnow()
    svc.store.save_item(case_id, "user_question", item)
    Investigation(svc, case_id, emit=lambda *a, **k: None).add_news(
        f"The user answered {item.id} ({item.question}): {item.answer}")
    svc.events.emit(case_id, "user_question", f"{item.id} answered: {item.answer[:160]}", agent="web",
                    data={"item": item.id, "answered": True})
    return item.model_dump()


@router.get("/cases/{case_id}/tasks")
async def tasks(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    out = []
    for t in _svc(request).store.list_tasks(case_id):
        row = {k: v for k, v in t.items() if k not in ("task", "result", "data")}
        row["task"] = t["task"].model_dump()
        row["result"] = t["result"].model_dump() if t.get("result") is not None else None
        out.append(row)
    return out


# ============================================================================ library & references
@router.get("/cases/{case_id}/sources")
async def sources(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    svc = _svc(request)
    by_source = {r.source_id: r.n for r in svc.store.list_references(case_id)}
    return [{**s.model_dump(exclude={"path"}), "ref": by_source.get(s.id)} for s in svc.store.list_sources(case_id)]


@router.get("/cases/{case_id}/sources/{source_id}/text", response_class=PlainTextResponse)
async def source_text(case_id: str, source_id: str, request: Request) -> str:
    _case(request, case_id)
    try:
        return _svc(request).library.text(case_id, source_id)
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(404, f"no archived text for {source_id}") from exc


def _reference_row(svc, ref, src) -> dict[str, Any]:
    from .. import references as R

    return {**ref.model_dump(), "source": src.model_dump(exclude={"path"}) if src else None,
            "apa": R.apa(src) if src else "", "reliability": R.reliability(ref)}


@router.get("/cases/{case_id}/references")
async def references(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    svc = _svc(request)
    sources = {s.id: s for s in svc.store.list_sources(case_id)}
    return [_reference_row(svc, r, sources.get(r.source_id)) for r in svc.store.list_references(case_id)]


@router.get("/cases/{case_id}/references/{n}")
async def reference(case_id: str, n: int, request: Request) -> dict[str, Any]:
    _case(request, case_id)
    svc = _svc(request)
    ref = svc.store.get_reference(case_id, n)
    if ref is None:
        raise HTTPException(404, f"unknown reference [{n}]")
    return _reference_row(svc, ref, svc.store.get_source(case_id, ref.source_id))


@router.get("/cases/{case_id}/figures")
async def figures(case_id: str, request: Request, version: int | None = None) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [f.model_dump() for f in _svc(request).store.list_figures(case_id, report_version=version)]


@router.get("/cases/{case_id}/assets")
async def assets(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [a.model_dump() for a in _svc(request).store.list_assets(case_id)]


# ============================================================================ reports
def _report_html(svc, case_id: str, version: int) -> Path:
    return svc.settings.case_dir(case_id) / "reports" / f"report_v{version}.html"


@router.get("/cases/{case_id}/reports")
async def reports(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    svc = _svc(request)
    meta = svc.store.get_meta(case_id)
    files = meta.get("report_files") or {}
    layout = meta.get("layout_review") or {}
    out = []
    for r in svc.store.list_reports(case_id):
        v = str(r["version"])
        present = {k: Path(p).name for k, p in (files.get(v) or {}).items() if Path(p).is_file()}
        out.append({**r, "files": present, "layout_review": layout.get(v) or [],
                    "annotations": len(svc.store.list_annotations(case_id, report_version=r["version"]))})
    return out


@router.get("/cases/{case_id}/reports/{version}/blocks")
async def report_blocks(case_id: str, version: int, request: Request) -> dict[str, str]:
    _case(request, case_id)
    path = _report_html(_svc(request), case_id, version)
    if not path.is_file():
        raise HTTPException(404, f"report v{version} has no HTML page")
    return block_texts(path.read_text("utf-8"))


@router.post("/cases/{case_id}/reports/{version}/publish")
async def republish(case_id: str, version: int, request: Request) -> dict[str, Any]:
    """Re-render the documents of a version from stored data (no LLM)."""
    from ..report.publisher import publish

    svc = _svc(request)
    _case(request, case_id)
    if _runs(request).active(case_id):
        raise HTTPException(409, "the case is running")
    if svc.store.get_report(case_id, version) is None:
        raise HTTPException(404, f"no report v{version}")
    result = await publish(svc, case_id, version, layout_review=False)
    return {"files": {k: Path(p).name for k, p in result["files"].items()}, "warnings": result["warnings"]}


def _words(text: str) -> list[str]:
    return text.split(" ") if text else []


def _by_position(blocks: dict[str, str]) -> dict[str, str]:
    """Figure ids (G#) change between versions: compare figures by reading order instead."""
    out, n = {}, 0
    for key, text in blocks.items():
        if key.startswith("fig."):
            n += 1
            key = f"figure.{n}"
        out[key] = text
    return out


@router.get("/cases/{case_id}/reports/diff")
async def report_diff(case_id: str, request: Request, a: int, b: int) -> dict[str, Any]:
    """Block-level comparison of two report versions with word-level changes."""
    svc = _svc(request)
    _case(request, case_id)
    pa, pb = _report_html(svc, case_id, a), _report_html(svc, case_id, b)
    if not pa.is_file() or not pb.is_file():
        raise HTTPException(404, "both versions need a published HTML page")
    ba, bb = _by_position(block_texts(pa.read_text("utf-8"))), _by_position(block_texts(pb.read_text("utf-8")))
    order = list(bb) + [k for k in ba if k not in bb]
    rows, stats = [], {"same": 0, "changed": 0, "added": 0, "removed": 0}
    for key in order:
        ta, tb = ba.get(key), bb.get(key)
        if ta == tb:
            status = "same"
            segments = [{"op": "eq", "text": tb}]
        elif ta is None:
            status, segments = "added", [{"op": "ins", "text": tb}]
        elif tb is None:
            status, segments = "removed", [{"op": "del", "text": ta}]
        else:
            status = "changed"
            wa, wb = _words(ta), _words(tb)
            segments = []
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=wa, b=wb, autojunk=False).get_opcodes():
                if op == "equal":
                    segments.append({"op": "eq", "text": " ".join(wa[i1:i2])})
                else:
                    if i2 > i1:
                        segments.append({"op": "del", "text": " ".join(wa[i1:i2])})
                    if j2 > j1:
                        segments.append({"op": "ins", "text": " ".join(wb[j1:j2])})
        stats[status] += 1
        rows.append({"block": key, "section": section_label(svc.store, case_id, b if tb is not None else a, key),
                     "status": status, "segments": segments})
    return {"a": a, "b": b, "stats": stats, "blocks": rows}


# ============================================================================ annotations
class NewAnnotation(BaseModel):
    report_version: int
    block: str = Field(min_length=1, max_length=64)
    quote: str = Field(default="", max_length=2000)
    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)
    kind: AnnotationKind = "other"
    comment: str = Field(min_length=1, max_length=4000)


class AnnotationPatch(BaseModel):
    comment: str | None = Field(default=None, max_length=4000)
    kind: AnnotationKind | None = None
    status: Literal["open", "submitted", "resolved", "orphaned"] | None = None


@router.get("/cases/{case_id}/annotations")
async def annotations(case_id: str, request: Request, version: int | None = None,
                      status: str | None = None) -> list[dict[str, Any]]:
    _case(request, case_id)
    rows = _svc(request).store.list_annotations(case_id, report_version=version,
                                                statuses=status.split(",") if status else None)
    return [n.model_dump() for n in rows]


@router.post("/cases/{case_id}/annotations", status_code=201)
async def add_annotation(case_id: str, body: NewAnnotation, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    _case(request, case_id)
    path = _report_html(svc, case_id, body.report_version)
    if not path.is_file():
        raise HTTPException(404, f"report v{body.report_version} has no HTML page")
    blocks = block_texts(path.read_text("utf-8"))
    if body.block not in blocks:
        raise HTTPException(422, f"unknown block {body.block}")
    if body.quote and "".join(body.quote.split()) not in "".join(blocks[body.block].split()):
        raise HTTPException(422, "the quoted text does not occur in that block")
    rec = AnnotationRecord(
        id=svc.store.next_id(case_id, "N"), case_id=case_id, report_version=body.report_version, block=body.block,
        section=section_label(svc.store, case_id, body.report_version, body.block),
        quote=" ".join(body.quote.split()), prefix=body.prefix, suffix=body.suffix, kind=body.kind,
        comment=body.comment.strip(),
    )
    svc.store.save_annotation(rec)
    svc.events.emit(case_id, "annotation", f"{rec.id} added on {rec.block}", agent="web", data={"id": rec.id})
    return rec.model_dump()


@router.patch("/cases/{case_id}/annotations/{annotation_id}")
async def patch_annotation(case_id: str, annotation_id: str, body: AnnotationPatch, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    rec = svc.store.get_annotation(case_id, annotation_id)
    if rec is None:
        raise HTTPException(404, f"unknown annotation {annotation_id}")
    if body.comment is not None and body.comment.strip():
        rec.comment = body.comment.strip()
    if body.kind is not None:
        rec.kind = body.kind
    if body.status is not None:
        rec.status = body.status
    svc.store.save_annotation(rec)
    return rec.model_dump()


@router.delete("/cases/{case_id}/annotations/{annotation_id}", status_code=204)
async def delete_annotation(case_id: str, annotation_id: str, request: Request) -> None:
    if not _svc(request).store.delete_annotation(case_id, annotation_id):
        raise HTTPException(404, f"unknown annotation {annotation_id}")


# ============================================================================ chat history
@router.get("/cases/{case_id}/chat")
async def chat(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return _svc(request).store.get_chat(case_id)


@router.delete("/cases/{case_id}/chat", status_code=204)
async def clear_chat(case_id: str, request: Request) -> None:
    _case(request, case_id)
    _svc(request).store.save_chat(case_id, [])


# ============================================================================ files
@router.get("/cases/{case_id}/files/{path:path}")
async def case_file(case_id: str, path: str, request: Request, download: bool = False) -> FileResponse:
    svc = _svc(request)
    _case(request, case_id)
    root = svc.settings.case_dir(case_id).resolve()
    target = (root / path).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404, "file not found")
    if target.parts[len(root.parts)] not in ("reports", "figures", "assets"):
        raise HTTPException(404, "file not found")
    headers = {"Cache-Control": "no-cache"}
    name = report_download_name(svc, case_id, target.name)
    return FileResponse(target, filename=name if (download or name != target.name) else None, headers=headers,
                        content_disposition_type="attachment" if download else "inline")


_REPORT_FILE = re.compile(r"report_v(\d+)\.(pdf|html|md)")


def report_download_name(svc, case_id: str, filename: str) -> str:
    """``<subject>_report.<ext>`` for report documents (stored as ``report_v<N>.<ext>``)."""
    m = _REPORT_FILE.fullmatch(filename)
    if not m:
        return filename
    row = svc.store.get_report(case_id, int(m.group(1)))
    scope = svc.store.latest_scope(case_id)
    case = svc.store.get_case(case_id) or {}
    report_subject = re.split(r"[,;]", row[1].subject)[0] if row else ""
    subject = (scope[1].subject_name if scope else "") or report_subject or case.get("title", "")
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", subject.strip()).strip("._")[:80] or "subject"
    return f"{safe}_report.{m.group(2)}"


# ============================================================================ system
@router.get("/system/check")
async def system_check(request: Request, probe: bool = False) -> dict[str, Any]:
    from ..report import charts, icons
    from ..report.pdf import pdf_available

    svc = _svc(request)
    s = svc.settings
    pdf_ok, pdf_detail = pdf_available()
    out: dict[str, Any] = {
        "llm": {"api": s.llm.api, "model": s.llm.model, "base_url": s.llm.base_url,
                "api_key": bool(s.resolved_api_key()), "structured_output": s.llm.structured_output},
        "vision": {"mode": s.llm.vision.mode, "model": s.llm.vision.model or s.llm.model,
                   "effective": getattr(svc.vision, "mode", "off") if svc.vision else "off"},
        "tools": {"graphviz": charts.graphviz_available(), "pdf": pdf_ok, "pdf_detail": pdf_detail,
                  "icons": icons.exists("scale"), "sandbox": s.sandbox.backend},
        "running_cases": _runs(request).running_cases(),
    }
    if probe and svc.vision is not None:
        try:
            ok, answer = await svc.vision.probe()
            out["vision"]["probe"] = {"ok": ok, "answer": answer[:200]}
        except Exception as exc:  # noqa: BLE001
            out["vision"]["probe"] = {"ok": False, "answer": f"{type(exc).__name__}: {exc}"[:300]}
    if probe:
        from agents import Agent, RunConfig, Runner

        try:
            agent = Agent(name="ping", instructions="Reply with the single word: pong", model=s.llm.model)
            rc = RunConfig(model_provider=svc.model_provider) if svc.model_provider else None
            result = await Runner.run(agent, "ping", max_turns=1, run_config=rc)
            out["llm"]["probe"] = {"ok": True, "answer": str(result.final_output)[:120]}
        except Exception as exc:  # noqa: BLE001
            out["llm"]["probe"] = {"ok": False, "answer": f"{type(exc).__name__}: {exc}"[:300]}
    return out
