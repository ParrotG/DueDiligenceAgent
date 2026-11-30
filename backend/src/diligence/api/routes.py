"""REST endpoints: cases, evidence library, reports, annotations, files, system checks."""

from __future__ import annotations

import difflib
import shutil
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..report.html_builder import block_texts
from ..schemas import AnnotationKind, AnnotationRecord
from ..storage.store import CaseStatus as S
from ..workflow.orchestrator import Orchestrator, OutOfScope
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


class CasePatch(BaseModel):
    title: str | None = None
    archived: bool | None = None
    auto: bool | None = None


class Control(BaseModel):
    action: Literal["start", "pause", "cancel", "retry_tasks"]


@router.get("/cases")
async def list_cases(request: Request, archived: bool = False) -> list[dict[str, Any]]:
    svc, runs = _svc(request), _runs(request)
    rows = [case_summary(svc, runs, c) for c in svc.store.list_cases(limit=500)]
    return [r for r in rows if archived or not r["archived"]]


@router.post("/cases", status_code=201)
async def create_case(body: NewCase, request: Request) -> dict[str, Any]:
    svc, runs = _svc(request), _runs(request)
    try:
        case_id = await Orchestrator(svc).start(body.request.strip())
    except OutOfScope as exc:
        raise HTTPException(422, {"message": str(exc), "decision": exc.decision.model_dump()}) from exc
    svc.store.update_meta(case_id, options={"auto": body.auto})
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
    if body.auto is not None:
        options = dict(svc.store.get_meta(case_id).get("options") or {})
        options["auto"] = body.auto
        svc.store.update_meta(case_id, options=options)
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
    elif not runs.cancel(case_id):
        raise HTTPException(409, "the case is not running")
    return case_state(svc, runs, case_id)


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


# ============================================================================ brief / plan / tasks
@router.get("/cases/{case_id}/brief")
async def brief(case_id: str, request: Request) -> dict[str, Any] | None:
    _case(request, case_id)
    row = _svc(request).store.latest_brief(case_id)
    if row is None:
        return None
    v, b, confirmed, notes = row
    return {"version": v, "confirmed": confirmed, "notes": notes, "brief": b.model_dump()}


@router.get("/cases/{case_id}/plan")
async def plan(case_id: str, request: Request) -> dict[str, Any] | None:
    _case(request, case_id)
    row = _svc(request).store.latest_plan(case_id)
    if row is None:
        return None
    v, p, approved = row
    return {"version": v, "approved": approved, "plan": p.model_dump()}


@router.get("/cases/{case_id}/tasks")
async def tasks(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    svc = _svc(request)
    findings = svc.store.list_findings(case_id)
    out = []
    for t in svc.store.list_tasks(case_id):
        row = {k: v for k, v in t.items() if k not in ("task", "result", "data")}
        row["task"] = t["task"].model_dump()
        row["result"] = t["result"].model_dump() if t.get("result") is not None else None
        row["findings"] = sum(1 for f in findings if f.task_id == t["id"])
        out.append(row)
    return out


# ============================================================================ evidence library
@router.get("/cases/{case_id}/sources")
async def sources(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    svc = _svc(request)
    counts: dict[str, int] = {}
    for ev in svc.store.list_evidence(case_id):
        counts[ev.source_id] = counts.get(ev.source_id, 0) + 1
    return [{**s.model_dump(exclude={"path"}), "evidence_count": counts.get(s.id, 0)}
            for s in svc.store.list_sources(case_id)]


@router.get("/cases/{case_id}/sources/{source_id}/text", response_class=PlainTextResponse)
async def source_text(case_id: str, source_id: str, request: Request) -> str:
    _case(request, case_id)
    try:
        return _svc(request).library.text(case_id, source_id)
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(404, f"no archived text for {source_id}") from exc


@router.get("/cases/{case_id}/evidence")
async def evidence(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [e.model_dump() for e in _svc(request).store.list_evidence(case_id)]


@router.get("/cases/{case_id}/findings")
async def findings(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [f.model_dump() for f in _svc(request).store.list_findings(case_id)]


class FindingVerdict(BaseModel):
    status: Literal["supported", "partial", "unsupported", "contradicted"]
    note: str = ""


@router.patch("/cases/{case_id}/findings/{finding_id}")
async def judge_finding(case_id: str, finding_id: str, body: FindingVerdict, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    _case(request, case_id)
    f = next((x for x in svc.store.list_findings(case_id) if x.id == finding_id), None)
    if f is None:
        raise HTTPException(404, f"unknown finding {finding_id}")
    note = f"Reviewer: {body.status}" + (f" – {body.note.strip()}" if body.note.strip() else "")
    svc.store.update_finding(case_id, finding_id, status=body.status,
                             verifier_note=(f.verifier_note + " | " if f.verifier_note else "") + note)
    svc.events.emit(case_id, "human", f"{finding_id} marked {body.status} by the reviewer", agent="web",
                    data={"finding_id": finding_id, "status": body.status, "note": body.note})
    return next(x for x in svc.store.list_findings(case_id) if x.id == finding_id).model_dump()


@router.get("/cases/{case_id}/datapoints")
async def datapoints(case_id: str, request: Request) -> list[dict[str, Any]]:
    _case(request, case_id)
    return [d.model_dump() for d in _svc(request).store.list_datapoints(case_id)]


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
    return FileResponse(target, filename=target.name if download else None, headers=headers,
                        content_disposition_type="attachment" if download else "inline")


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
