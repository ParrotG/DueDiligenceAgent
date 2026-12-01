"""Repository for the memory: lessons (L#), nominations and the lesson change log."""

from __future__ import annotations

import json
from typing import Any, Iterable

from ..schemas import LessonNote, LessonRecord
from .db import Database
from .store import utcnow


class LessonStore:
    def __init__(self, db: Database):
        self.db = db

    # ---------------------------------------------------------------- lessons
    def next_id(self) -> str:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='lesson_seq'").fetchone()
            n = int(row["value"]) + 1 if row else 1
            conn.execute("INSERT INTO meta(key, value) VALUES ('lesson_seq', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(n),))
        return f"L{n}"

    def save(self, rec: LessonRecord, *, actor: str = "", action: str = "", data: dict | None = None) -> LessonRecord:
        now = utcnow()
        rec.created_at = rec.created_at or now
        rec.updated_at = now
        if rec.scope == "global":
            rec.case_id = None
        self.db.execute(
            """INSERT INTO lessons(id, case_id, scope, status, data, created_at, updated_at) VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET case_id=excluded.case_id, scope=excluded.scope,
               status=excluded.status, data=excluded.data, updated_at=excluded.updated_at""",
            (rec.id, rec.case_id, rec.scope, rec.status, rec.model_dump_json(), rec.created_at, now),
        )
        if action:
            self.log(rec.id, actor or "system", action, data)
        return rec

    def get(self, lesson_id: str) -> LessonRecord | None:
        row = self.db.query_one("SELECT data FROM lessons WHERE id=?", (lesson_id.strip(),))
        return LessonRecord.model_validate_json(row["data"]) if row else None

    def list(self, *, case_id: str | None = None, include_global: bool = True, scope: str = "",
             statuses: Iterable[str] | None = None, role: str = "") -> list[LessonRecord]:
        """Lessons visible from ``case_id`` (its case lessons + global ones); all of them without a case."""
        sql, params = "SELECT data FROM lessons WHERE 1=1", []
        if case_id is not None:
            sql += " AND (case_id=?" + (" OR scope='global')" if include_global else ")")
            params.append(case_id)
        if scope:
            sql += " AND scope=?"
            params.append(scope)
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", tuple(params))
        out = [LessonRecord.model_validate_json(r["data"]) for r in rows]
        return [x for x in out if role in x.roles] if role else out

    def delete(self, lesson_id: str) -> bool:
        cur = self.db.execute("DELETE FROM lessons WHERE id=?", (lesson_id,))
        if cur.rowcount:
            self.log(lesson_id, "user", "deleted")
        return cur.rowcount > 0

    def mark_used(self, ids: list[str]) -> None:
        now = utcnow()
        for rec in (self.get(i) for i in ids):
            if rec is not None:
                rec.uses += 1
                rec.last_used = now
                self.db.execute("UPDATE lessons SET data=? WHERE id=?", (rec.model_dump_json(), rec.id))

    def delete_case(self, case_id: str) -> None:
        """Remove the case-scoped lessons and the nominations of a deleted case (global ones stay)."""
        ids = [r["id"] for r in self.db.query("SELECT id FROM lessons WHERE case_id=? AND scope='case'", (case_id,))]
        with self.db.transaction() as conn:
            for i in ids:
                conn.execute("DELETE FROM lesson_history WHERE lesson_id=?", (i,))
            conn.execute("DELETE FROM lessons WHERE case_id=? AND scope='case'", (case_id,))
            conn.execute("DELETE FROM lesson_notes WHERE case_id=?", (case_id,))

    # ---------------------------------------------------------------- history
    def log(self, lesson_id: str, actor: str, action: str, data: dict | None = None) -> None:
        self.db.execute(
            "INSERT INTO lesson_history(lesson_id, ts, actor, action, data) VALUES (?,?,?,?,?)",
            (lesson_id, utcnow(), actor, action, json.dumps(data, ensure_ascii=False, default=str) if data else None),
        )

    def history(self, lesson_id: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT ts, actor, action, data FROM lesson_history WHERE lesson_id=? ORDER BY id",
                             (lesson_id,))
        return [{**dict(r), "data": json.loads(r["data"]) if r["data"] else None} for r in rows]

    # ------------------------------------------------------------ nominations
    def add_note(self, note: LessonNote) -> LessonNote:
        note.created_at = note.created_at or utcnow()
        cur = self.db.execute(
            "INSERT INTO lesson_notes(case_id, status, data, created_at) VALUES (?,?,?,?)",
            (note.case_id, note.status, note.model_dump_json(), note.created_at),
        )
        note.id = int(cur.lastrowid)
        self.save_note(note)
        return note

    def save_note(self, note: LessonNote) -> None:
        self.db.execute("UPDATE lesson_notes SET status=?, data=? WHERE id=?",
                        (note.status, note.model_dump_json(), note.id))

    def list_notes(self, *, case_id: str | None = None, statuses: Iterable[str] | None = None,
                   limit: int = 200) -> list[LessonNote]:
        sql, params = "SELECT data FROM lesson_notes WHERE 1=1", []
        if case_id is not None:
            sql += " AND case_id=?"
            params.append(case_id)
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))
        return [LessonNote.model_validate_json(r["data"]) for r in rows][::-1]
