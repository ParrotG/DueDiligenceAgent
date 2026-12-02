"""REST endpoints of the memory: lessons (L#), proposals, nominations, history, export / import."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/memory")


def _memory(request: Request):
    return request.app.state.services.memory


def _view(memory, rec) -> dict[str, Any]:
    d = rec.model_dump()
    d["cases"] = list(dict.fromkeys(e.case_id for e in rec.evidence if e.case_id))
    return d


class NewLesson(BaseModel):
    text: str = Field(min_length=3, max_length=1000)
    kind: Literal["preference", "lesson"] = "preference"
    roles: list[str]
    scope: Literal["case", "global"] = "global"
    case_id: str | None = None
    when: str = ""
    why: str = ""
    example_before: str = Field(default="", max_length=1500)
    example_after: str = Field(default="", max_length=1500)


class LessonPatch(BaseModel):
    text: str | None = Field(default=None, min_length=3, max_length=1000)
    kind: Literal["preference", "lesson"] | None = None
    roles: list[str] | None = None
    scope: Literal["case", "global"] | None = None
    case_id: str | None = None
    when: str | None = None
    why: str | None = None
    example_before: str | None = Field(default=None, max_length=1500)
    example_after: str | None = Field(default=None, max_length=1500)
    status: Literal["active", "retired"] | None = None


class Decision(BaseModel):
    approve: bool


@router.get("")
async def list_lessons(request: Request, case_id: str | None = None, scope: str = "", role: str = "",
                       status: str = "") -> list[dict[str, Any]]:
    """All lessons, or those visible from a case (its case lessons + global ones)."""
    memory = _memory(request)
    rows = memory.lessons.list(case_id=case_id, scope=scope, role=role,
                               statuses=[s for s in status.split(",") if s] or None)
    return [_view(memory, x) for x in reversed(rows)]


@router.get("/pending")
async def pending(request: Request, case_id: str) -> list[dict[str, Any]]:
    """Lessons waiting for the user's decision that concern a case."""
    memory = _memory(request)
    return [_view(memory, x) for x in memory.pending_for(case_id)]


@router.get("/notes")
async def notes(request: Request, case_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Nominations by the agents and what the curator did with them (latest last)."""
    return [n.model_dump() for n in _memory(request).lessons.list_notes(case_id=case_id, limit=limit)]


@router.get("/export")
async def export(request: Request) -> list[dict[str, Any]]:
    return _memory(request).export()


@router.post("/import")
async def import_(request: Request, items: list[dict[str, Any]]) -> dict[str, int]:
    return {"imported": _memory(request).import_(items)}


@router.post("")
async def create(request: Request, body: NewLesson) -> dict[str, Any]:
    memory = _memory(request)
    try:
        return _view(memory, memory.create(**body.model_dump()))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{lesson_id}")
async def get(request: Request, lesson_id: str) -> dict[str, Any]:
    memory = _memory(request)
    rec = memory.lessons.get(lesson_id)
    if rec is None:
        raise HTTPException(404, f"unknown lesson {lesson_id}")
    return {**_view(memory, rec), "history": memory.lessons.history(rec.id)}


@router.patch("/{lesson_id}")
async def edit(request: Request, lesson_id: str, body: LessonPatch) -> dict[str, Any]:
    memory = _memory(request)
    try:
        return _view(memory, memory.edit(lesson_id, **body.model_dump(exclude_unset=True)))
    except KeyError as exc:
        raise HTTPException(404, f"unknown lesson {lesson_id}") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{lesson_id}/decision")
async def decide(request: Request, lesson_id: str, body: Decision) -> dict[str, Any]:
    memory = _memory(request)
    try:
        return _view(memory, memory.decide(lesson_id, body.approve))
    except KeyError as exc:
        raise HTTPException(404, f"unknown lesson {lesson_id}") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/{lesson_id}")
async def delete(request: Request, lesson_id: str) -> dict[str, bool]:
    try:
        _memory(request).delete(lesson_id)
    except KeyError as exc:
        raise HTTPException(404, f"unknown lesson {lesson_id}") from exc
    return {"ok": True}
