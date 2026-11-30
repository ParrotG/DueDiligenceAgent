"""REST endpoints of the Learn stage: the learning inbox and on-demand learning for a case."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..learning.gate import learn_from_case
from ..learning.repo import LearningRepo

router = APIRouter(prefix="/api")
DECISIONS = {"approve": "approved", "reject": "rejected", "disable": "disabled"}


class Decision(BaseModel):
    action: Literal["approve", "reject", "disable"]
    title: str | None = None      # optional reviewer edit before approval
    content: str | None = None


def _repo(request: Request) -> LearningRepo:
    return LearningRepo(request.app.state.services.db)


@router.get("/learnings")
def list_learnings(request: Request, status: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
    return [item.as_dict() for item in _repo(request).list(status=status, kind=kind)]


@router.post("/learnings/{learning_id}")
def decide_learning(request: Request, learning_id: int, body: Decision) -> dict[str, Any]:
    try:
        item = _repo(request).decide(learning_id, DECISIONS[body.action], title=body.title, content=body.content)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return item.as_dict()


@router.post("/cases/{case_id}/learn")
async def learn_case(request: Request, case_id: str) -> dict[str, Any]:
    services = request.app.state.services
    if services.store.get_case(case_id) is None:
        raise HTTPException(404, f"unknown case {case_id}")
    return (await learn_from_case(services, case_id)).__dict__
