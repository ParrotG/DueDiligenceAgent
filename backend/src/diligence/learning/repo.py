"""Persistence for learned items (the ``learnings`` table created in ``storage/db.py``).

Kinds:
    preference  distilled from reviewer feedback (A)        human-gated
    tactic      distilled from the process retrospective (C) human-gated
    exemplar    reviewer-approved output used as a few-shot example (B)

Statuses: proposed -> approved | rejected; approved items can later be disabled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..storage.db import Database
from ..storage.store import utcnow

KINDS = ("preference", "tactic", "exemplar")
STATUSES = ("proposed", "approved", "rejected", "disabled")


@dataclass
class Learning:
    id: int
    kind: str
    scope: str            # agent role (planner, researcher, ...) or "global"
    title: str
    content: str
    rationale: str
    status: str
    source_case_id: str | None
    uses: int
    created_at: str
    decided_at: str | None

    @classmethod
    def from_row(cls, row: Any) -> "Learning":
        return cls(**{k: row[k] for k in cls.__dataclass_fields__})

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class LearningRepo:
    def __init__(self, db: Database):
        self.db = db

    def add(self, *, kind: str, scope: str, title: str, content: str, rationale: str = "",
            status: str = "proposed", source_case_id: str | None = None) -> int:
        if kind not in KINDS or status not in STATUSES:
            raise ValueError(f"invalid kind/status: {kind}/{status}")
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO learnings(kind, scope, title, content, rationale, status, source_case_id, created_at, "
            "decided_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (kind, scope, title, content, rationale, status, source_case_id, now,
             now if status != "proposed" else None),
        )
        return int(cur.lastrowid)

    def get(self, learning_id: int) -> Learning | None:
        row = self.db.query_one("SELECT * FROM learnings WHERE id=?", (learning_id,))
        return Learning.from_row(row) if row else None

    def list(self, *, status: str | None = None, kind: str | None = None, scope: str | None = None,
             case_id: str | None = None) -> list[Learning]:
        where, params = [], []
        for column, value in (("status", status), ("kind", kind), ("scope", scope), ("source_case_id", case_id)):
            if value is not None:
                where.append(f"{column}=?")
                params.append(value)
        sql = "SELECT * FROM learnings" + (" WHERE " + " AND ".join(where) if where else "")
        return [Learning.from_row(r) for r in self.db.query(sql + " ORDER BY id", tuple(params))]

    def active(self, role: str, kind: str) -> list[Learning]:
        """Approved items of ``kind`` for ``role`` (role-specific first, then global), most used first."""
        rows = self.db.query(
            "SELECT * FROM learnings WHERE status='approved' AND kind=? AND scope IN (?, 'global') "
            "ORDER BY scope='global', uses DESC, id DESC", (kind, role))
        return [Learning.from_row(r) for r in rows]

    def decide(self, learning_id: int, status: str, *, title: str | None = None,
               content: str | None = None) -> Learning:
        """Human decision from the inbox; an edit replaces title/content before approval."""
        item = self.get(learning_id)
        if item is None:
            raise KeyError(f"unknown learning {learning_id}")
        if status not in STATUSES:
            raise ValueError(f"invalid status {status!r}")
        self.db.execute(
            "UPDATE learnings SET status=?, title=?, content=?, decided_at=? WHERE id=?",
            (status, title or item.title, content or item.content, utcnow(), learning_id),
        )
        return self.get(learning_id)

    def mark_used(self, ids: list[int]) -> None:
        if ids:
            self.db.execute(f"UPDATE learnings SET uses = uses + 1 WHERE id IN ({','.join('?' * len(ids))})",
                            tuple(ids))
