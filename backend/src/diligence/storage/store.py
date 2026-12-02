"""Repository for investigation data (cases, scope, tasks, sources, references, board, reports ...).

All JSON payloads are pydantic models serialised with ``model_dump_json``. The
store is intentionally dumb: no business rules beyond id allocation.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from pydantic import BaseModel

from ..schemas import (
    AnnotationRecord,
    AssetRecord,
    CaseScope,
    ClaimRecord,
    FigureRecord,
    FinalReport,
    QuestionRecord,
    ReferenceRecord,
    ResearchReport,
    ResearchTask,
    ReviewRecord,
    SourceRecord,
    UserQuestionRecord,
)
from .db import Database


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CaseStatus:
    """Workflow states persisted in ``cases.status``."""

    NEW = "new"
    CLARIFYING = "clarifying"
    AWAIT_SCOPE = "await_scope_confirmation"
    INVESTIGATING = "investigating"
    SYNTHESIZING = "synthesizing"
    ILLUSTRATING = "illustrating"
    PUBLISHING = "publishing"
    AWAIT_REVIEW = "await_report_review"
    DONE = "done"
    FAILED = "failed"
    REFUSED = "refused"          # the request guardrail refused the request


BOARD_KINDS: dict[str, tuple[str, type[BaseModel]]] = {
    # kind -> (id prefix, record model)
    "question": ("Q", QuestionRecord),
    "claim": ("C", ClaimRecord),
    "review": ("V", ReviewRecord),
    "user_question": ("U", UserQuestionRecord),
}


class CaseStore:
    def __init__(self, db: Database):
        self.db = db
        # Called as (case_id, new_total) after every token increment (live usage display).
        self.on_tokens: Callable[[str, int], None] | None = None

    # ------------------------------------------------------------------ cases
    def create_case(self, request: str, title: str = "") -> str:
        case_id = f"c{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(3)}"
        now = utcnow()
        self.db.execute(
            "INSERT INTO cases(id, title, request, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (case_id, title or request[:80], request, CaseStatus.NEW, now, now),
        )
        return case_id

    def get_case(self, case_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM cases WHERE id=?", (case_id,))
        return dict(row) if row else None

    def list_cases(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM cases ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def set_status(self, case_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE cases SET status=?, updated_at=? WHERE id=?", (status, utcnow(), case_id)
        )

    def set_title(self, case_id: str, title: str) -> None:
        self.db.execute("UPDATE cases SET title=?, updated_at=? WHERE id=?", (title, utcnow(), case_id))

    def add_tokens(self, case_id: str, tokens: int) -> int:
        with self.db.transaction() as conn:
            conn.execute("UPDATE cases SET total_tokens = total_tokens + ? WHERE id=?", (tokens, case_id))
            row = conn.execute("SELECT total_tokens FROM cases WHERE id=?", (case_id,)).fetchone()
        total = int(row["total_tokens"]) if row else 0
        if self.on_tokens is not None and row:
            self.on_tokens(case_id, total)
        return total

    def get_meta(self, case_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT meta FROM cases WHERE id=?", (case_id,))
        return json.loads(row["meta"]) if row else {}

    def update_meta(self, case_id: str, **values: Any) -> dict[str, Any]:
        """Merge ``values`` into the case meta JSON (``None`` deletes a key)."""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT meta FROM cases WHERE id=?", (case_id,)).fetchone()
            meta = json.loads(row["meta"]) if row else {}
            for k, v in values.items():
                if v is None:
                    meta.pop(k, None)
                else:
                    meta[k] = v
            conn.execute("UPDATE cases SET meta=?, updated_at=? WHERE id=?",
                         (json.dumps(meta, ensure_ascii=False), utcnow(), case_id))
        return meta

    def next_id(self, case_id: str, prefix: str) -> str:
        """Allocate the next short id (``S1``, ``E7`` ...) for a case atomically."""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT counters FROM cases WHERE id=?", (case_id,)).fetchone()
            counters = json.loads(row["counters"]) if row else {}
            counters[prefix] = counters.get(prefix, 0) + 1
            conn.execute("UPDATE cases SET counters=? WHERE id=?", (json.dumps(counters), case_id))
        return f"{prefix}{counters[prefix]}"

    # ----------------------------------------------------------------- scope
    def save_scope(self, case_id: str, scope: CaseScope, confirmed: bool = False) -> int:
        row = self.db.query_one("SELECT MAX(version) v FROM scopes WHERE case_id=?", (case_id,))
        version = (row["v"] or 0) + 1
        self.db.execute(
            "INSERT INTO scopes(case_id, version, data, confirmed, created_at) VALUES (?,?,?,?,?)",
            (case_id, version, scope.model_dump_json(), int(confirmed), utcnow()),
        )
        return version

    def latest_scope(self, case_id: str) -> tuple[int, CaseScope, bool] | None:
        row = self.db.query_one("SELECT * FROM scopes WHERE case_id=? ORDER BY version DESC LIMIT 1", (case_id,))
        if not row:
            return None
        return row["version"], CaseScope.model_validate_json(row["data"]), bool(row["confirmed"])

    # ------------------------------------------------------------------ tasks
    def add_task(self, case_id: str, task: ResearchTask) -> None:
        now = utcnow()
        self.db.execute(
            "INSERT INTO tasks(case_id, id, data, status, created_at, updated_at) VALUES (?,?,?, 'pending', ?, ?)",
            (case_id, task.id, task.model_dump_json(), now, now),
        )

    def get_task(self, case_id: str, task_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM tasks WHERE case_id=? AND id=?", (case_id, task_id))
        return self._task(row) if row else None

    def list_tasks(self, case_id: str, status: str | Iterable[str] | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM tasks WHERE case_id=?", [case_id]
        if status:
            statuses = [status] if isinstance(status, str) else list(status)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", tuple(params))
        return [self._task(r) for r in rows]

    @staticmethod
    def _task(r: Any) -> dict[str, Any]:
        d = dict(r)
        d["task"] = ResearchTask.model_validate_json(r["data"])
        d["result"] = ResearchReport.model_validate_json(r["result"]) if r["result"] else None
        d["refs"] = json.loads(r["refs"] or "[]")
        return d

    def update_task(self, case_id: str, task_id: str, *, status: str, result: ResearchReport | None = None,
                    refs: list[int] | None = None, error: str | None = None) -> None:
        self.db.execute(
            """UPDATE tasks SET status=?, result=COALESCE(?, result), refs=COALESCE(?, refs), error=?, updated_at=?
               WHERE case_id=? AND id=?""",
            (status, result.model_dump_json() if result else None, json.dumps(refs) if refs is not None else None,
             error, utcnow(), case_id, task_id),
        )

    # ---------------------------------------------------------------- sources
    def insert_source(self, rec: SourceRecord) -> None:
        self.db.execute(
            """INSERT INTO sources(case_id, id, url, final_url, title, site, published, fetched_at,
               method, content_hash, tier, path, chars, author, pages, links, added_by, flags)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rec.case_id, rec.id, rec.url, rec.final_url, rec.title, rec.site, rec.published,
                rec.fetched_at, rec.method, rec.content_hash, rec.tier, rec.path, rec.chars,
                rec.author, rec.pages, rec.links, rec.added_by, rec.flags,
            ),
        )

    def get_source(self, case_id: str, source_id: str) -> SourceRecord | None:
        row = self.db.query_one("SELECT * FROM sources WHERE case_id=? AND id=?", (case_id, source_id))
        return SourceRecord(**dict(row)) if row else None

    def find_source(self, case_id: str, url: str = "", content_hash: str = "") -> SourceRecord | None:
        row = self.db.query_one(
            """SELECT * FROM sources WHERE case_id=? AND
               (url=? OR final_url=? OR (content_hash=? AND ?<>'')) LIMIT 1""",
            (case_id, url, url, content_hash, content_hash),
        )
        return SourceRecord(**dict(row)) if row else None

    def list_sources(self, case_id: str) -> list[SourceRecord]:
        rows = self.db.query(
            "SELECT * FROM sources WHERE case_id=? ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", (case_id,)
        )
        return [SourceRecord(**dict(r)) for r in rows]

    # -------------------------------------------------------------- references
    def save_reference(self, rec: ReferenceRecord) -> ReferenceRecord:
        now = utcnow()
        rec.created_at = rec.created_at or now
        self.db.execute(
            """INSERT INTO refs(case_id, n, source_id, data, created_at, updated_at) VALUES (?,?,?,?,?,?)
               ON CONFLICT(case_id, n) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at""",
            (rec.case_id, rec.n, rec.source_id, rec.model_dump_json(), rec.created_at, now),
        )
        return rec

    def get_reference(self, case_id: str, n: int) -> ReferenceRecord | None:
        row = self.db.query_one("SELECT data FROM refs WHERE case_id=? AND n=?", (case_id, int(n)))
        return ReferenceRecord.model_validate_json(row["data"]) if row else None

    def reference_for_source(self, case_id: str, source_id: str) -> ReferenceRecord | None:
        row = self.db.query_one("SELECT data FROM refs WHERE case_id=? AND source_id=?", (case_id, source_id))
        return ReferenceRecord.model_validate_json(row["data"]) if row else None

    def list_references(self, case_id: str, numbers: Iterable[int] | None = None) -> list[ReferenceRecord]:
        sql, params = "SELECT data FROM refs WHERE case_id=?", [case_id]
        if numbers is not None:
            numbers = [int(n) for n in numbers]
            if not numbers:
                return []
            sql += f" AND n IN ({','.join('?' * len(numbers))})"
            params.extend(numbers)
        rows = self.db.query(sql + " ORDER BY n", tuple(params))
        return [ReferenceRecord.model_validate_json(r["data"]) for r in rows]

    def reference_numbers(self, case_id: str) -> set[int]:
        return {int(r["n"]) for r in self.db.query("SELECT n FROM refs WHERE case_id=?", (case_id,))}

    # ------------------------------------------------------------------ board
    def new_board_id(self, case_id: str, kind: str) -> str:
        return self.next_id(case_id, BOARD_KINDS[kind][0])

    def save_item(self, case_id: str, kind: str, rec: BaseModel) -> BaseModel:
        now = utcnow()
        self.db.execute(
            """INSERT INTO board(case_id, kind, id, data, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(case_id, id) DO UPDATE SET data=excluded.data, status=excluded.status,
               updated_at=excluded.updated_at""",
            (case_id, kind, rec.id, rec.model_dump_json(), getattr(rec, "status", ""), now, now),
        )
        return rec

    def get_item(self, case_id: str, item_id: str) -> BaseModel | None:
        row = self.db.query_one("SELECT kind, data FROM board WHERE case_id=? AND id=?", (case_id, item_id))
        if not row:
            return None
        return BOARD_KINDS[row["kind"]][1].model_validate_json(row["data"])

    def list_items(self, case_id: str, kind: str, statuses: Iterable[str] | None = None) -> list[Any]:
        sql, params = "SELECT data FROM board WHERE case_id=? AND kind=?", [case_id, kind]
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", tuple(params))
        model = BOARD_KINDS[kind][1]
        return [model.model_validate_json(r["data"]) for r in rows]

    # ---------------------------------------------------------------- figures
    def save_figure(self, rec: FigureRecord) -> None:
        now = utcnow()
        self.db.execute(
            """INSERT INTO figures(case_id, id, data, status, report_version, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(case_id, id) DO UPDATE SET data=excluded.data, status=excluded.status,
               report_version=excluded.report_version, updated_at=excluded.updated_at""",
            (rec.case_id, rec.id, rec.model_dump_json(), rec.status, rec.report_version, now, now),
        )

    def get_figure(self, case_id: str, figure_id: str) -> FigureRecord | None:
        row = self.db.query_one("SELECT data FROM figures WHERE case_id=? AND id=?", (case_id, figure_id))
        return FigureRecord.model_validate_json(row["data"]) if row else None

    def list_figures(self, case_id: str, report_version: int | None = None,
                     statuses: Iterable[str] | None = None) -> list[FigureRecord]:
        sql, params = "SELECT data FROM figures WHERE case_id=?", [case_id]
        if report_version is not None:
            sql += " AND report_version=?"
            params.append(report_version)
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", tuple(params))
        return [FigureRecord.model_validate_json(r["data"]) for r in rows]

    def update_figure(self, case_id: str, figure_id: str, **fields: Any) -> FigureRecord | None:
        rec = self.get_figure(case_id, figure_id)
        if rec is None:
            return None
        rec = rec.model_copy(update=fields)
        self.save_figure(rec)
        return rec

    def delete_figures(self, case_id: str, report_version: int) -> None:
        self.db.execute("DELETE FROM figures WHERE case_id=? AND report_version=?", (case_id, report_version))

    # ----------------------------------------------------------------- assets
    def save_asset(self, rec: AssetRecord) -> None:
        self.db.execute(
            """INSERT INTO assets(case_id, id, data, status, created_at) VALUES (?,?,?,?,?)
               ON CONFLICT(case_id, id) DO UPDATE SET data=excluded.data, status=excluded.status""",
            (rec.case_id, rec.id, rec.model_dump_json(), rec.status, utcnow()),
        )

    def get_asset(self, case_id: str, asset_id: str) -> AssetRecord | None:
        row = self.db.query_one("SELECT data FROM assets WHERE case_id=? AND id=?", (case_id, asset_id))
        return AssetRecord.model_validate_json(row["data"]) if row else None

    def list_assets(self, case_id: str) -> list[AssetRecord]:
        rows = self.db.query(
            "SELECT data FROM assets WHERE case_id=? ORDER BY CAST(SUBSTR(id,2) AS INTEGER)", (case_id,)
        )
        return [AssetRecord.model_validate_json(r["data"]) for r in rows]

    # ---------------------------------------------------------------- reports
    def save_report(self, case_id: str, report: FinalReport, markdown: str) -> int:
        row = self.db.query_one("SELECT MAX(version) v FROM reports WHERE case_id=?", (case_id,))
        version = (row["v"] or 0) + 1
        self.db.execute(
            "INSERT INTO reports(case_id, version, data, markdown, status, created_at) VALUES (?,?,?,?, 'draft', ?)",
            (case_id, version, report.model_dump_json(), markdown, utcnow()),
        )
        return version

    def latest_report(self, case_id: str) -> tuple[int, FinalReport, str, str] | None:
        row = self.db.query_one(
            "SELECT * FROM reports WHERE case_id=? ORDER BY version DESC LIMIT 1", (case_id,)
        )
        if not row:
            return None
        return row["version"], FinalReport.model_validate_json(row["data"]), row["markdown"], row["status"]

    def get_report(self, case_id: str, version: int) -> tuple[int, FinalReport, str, str] | None:
        row = self.db.query_one("SELECT * FROM reports WHERE case_id=? AND version=?", (case_id, version))
        if not row:
            return None
        return row["version"], FinalReport.model_validate_json(row["data"]), row["markdown"], row["status"]

    def update_report_markdown(self, case_id: str, version: int, markdown: str) -> None:
        self.db.execute("UPDATE reports SET markdown=? WHERE case_id=? AND version=?", (markdown, case_id, version))

    def models_used(self, case_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            """SELECT agent, model, COUNT(*) runs FROM llm_runs WHERE case_id=? AND ok=1
               GROUP BY agent, model ORDER BY agent""", (case_id,),
        )
        return [dict(r) for r in rows]

    def accept_report(self, case_id: str, version: int) -> None:
        self.db.execute(
            "UPDATE reports SET status='accepted' WHERE case_id=? AND version=?", (case_id, version)
        )

    # ------------------------------------------------------------ annotations
    def save_annotation(self, rec: AnnotationRecord) -> AnnotationRecord:
        now = utcnow()
        rec.created_at = rec.created_at or now
        rec.updated_at = now
        self.db.execute(
            """INSERT INTO annotations(case_id, id, report_version, data, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(case_id, id) DO UPDATE SET data=excluded.data, status=excluded.status,
                   report_version=excluded.report_version, updated_at=excluded.updated_at""",
            (rec.case_id, rec.id, rec.report_version, rec.model_dump_json(), rec.status, rec.created_at, now),
        )
        return rec

    def get_annotation(self, case_id: str, annotation_id: str) -> AnnotationRecord | None:
        row = self.db.query_one("SELECT data FROM annotations WHERE case_id=? AND id=?", (case_id, annotation_id))
        return AnnotationRecord.model_validate_json(row["data"]) if row else None

    def list_annotations(self, case_id: str, *, report_version: int | None = None,
                         statuses: Iterable[str] | None = None) -> list[AnnotationRecord]:
        sql, params = "SELECT data FROM annotations WHERE case_id=?", [case_id]
        if report_version is not None:
            sql += " AND report_version=?"
            params.append(report_version)
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        rows = self.db.query(sql + " ORDER BY created_at, id", tuple(params))
        return [AnnotationRecord.model_validate_json(r["data"]) for r in rows]

    def delete_annotation(self, case_id: str, annotation_id: str) -> bool:
        cur = self.db.execute("DELETE FROM annotations WHERE case_id=? AND id=?", (case_id, annotation_id))
        return cur.rowcount > 0

    # ------------------------------------------------------------------- chat
    def get_chat(self, case_id: str) -> list[dict[str, Any]]:
        row = self.db.query_one("SELECT messages FROM chat_threads WHERE case_id=?", (case_id,))
        return json.loads(row["messages"]) if row else []

    def save_chat(self, case_id: str, messages: list[dict[str, Any]]) -> None:
        self.db.execute(
            """INSERT INTO chat_threads(case_id, messages, updated_at) VALUES (?,?,?)
               ON CONFLICT(case_id) DO UPDATE SET messages=excluded.messages, updated_at=excluded.updated_at""",
            (case_id, json.dumps(messages, ensure_ascii=False, default=str), utcnow()),
        )

    # ------------------------------------------------------------------ search log
    def logged_search(self, case_id: str, key: str) -> dict | None:
        row = self.db.query_one("SELECT agent, results, ts FROM search_log WHERE case_id=? AND query=?", (case_id, key))
        return dict(row) if row else None

    def log_search(self, case_id: str, key: str, agent: str, results: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO search_log(case_id, query, agent, results, ts) VALUES (?,?,?,?,?)",
                        (case_id, key, agent, results, utcnow()))

    def recent_searches(self, case_id: str, limit: int = 30) -> list[dict]:
        rows = self.db.query("SELECT query, agent FROM search_log WHERE case_id=? ORDER BY ts DESC LIMIT ?",
                             (case_id, limit))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ cases (admin)
    def delete_case(self, case_id: str) -> None:
        tables = ("scopes", "tasks", "sources", "refs", "board", "figures", "assets", "reports", "annotations",
                  "chat_threads", "interrupts", "events", "llm_runs", "chunks", "chunk_index", "search_log")
        with self.db.transaction() as conn:
            for t in tables:
                conn.execute(f"DELETE FROM {t} WHERE case_id=?", (case_id,))
            conn.execute("DELETE FROM source_fts WHERE case_id=?", (case_id,))
            conn.execute("DELETE FROM chunk_fts WHERE case_id=?", (case_id,))
            conn.execute("DELETE FROM spans WHERE case_id=?", (case_id,))
            conn.execute("DELETE FROM cases WHERE id=?", (case_id,))
        from .lessons import LessonStore

        LessonStore(self.db).delete_case(case_id)

    def list_reports(self, case_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT version, status, created_at, data FROM reports WHERE case_id=? ORDER BY version", (case_id,))
        out = []
        for r in rows:
            data = json.loads(r["data"])
            out.append({"version": r["version"], "status": r["status"], "created_at": r["created_at"],
                        "title": data.get("title", ""), "overall_risk": data.get("overall_risk", "")})
        return out

    def list_interrupts(self, case_id: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT id, kind, status, response, created_at, resolved_at FROM interrupts "
                             "WHERE case_id=? ORDER BY id", (case_id,))
        return [{**dict(r), "response": json.loads(r["response"]) if r["response"] else None} for r in rows]

    # ------------------------------------------------------------- interrupts
    def open_interrupt(self, case_id: str, kind: str, payload: dict[str, Any]) -> int:
        cur = self.db.execute(
            "INSERT INTO interrupts(case_id, kind, payload, status, created_at) VALUES (?,?,?, 'open', ?)",
            (case_id, kind, json.dumps(payload, ensure_ascii=False), utcnow()),
        )
        return int(cur.lastrowid)

    def pending_interrupt(self, case_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM interrupts WHERE case_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (case_id,),
        )
        if not row:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        return d

    def resolve_interrupt(self, interrupt_id: int, response: dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE interrupts SET status='resolved', response=?, resolved_at=? WHERE id=?",
            (json.dumps(response, ensure_ascii=False), utcnow(), interrupt_id),
        )

    # ----------------------------------------------------------- observability
    def log_event(
        self,
        case_id: str | None,
        kind: str,
        message: str,
        *,
        stage: str = "",
        agent: str = "",
        data: dict[str, Any] | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO events(case_id, ts, stage, agent, kind, message, data) VALUES (?,?,?,?,?,?,?)",
            (
                case_id, utcnow(), stage, agent, kind, message,
                json.dumps(data, ensure_ascii=False, default=str) if data else None,
            ),
        )
        return int(cur.lastrowid)

    def list_events(self, case_id: str, after_id: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM events WHERE case_id=? AND id>? ORDER BY id LIMIT ?", (case_id, after_id, limit)
        )
        return [dict(r) for r in rows]

    def record_llm_run(
        self,
        *,
        case_id: str | None,
        agent: str,
        task_id: str | None,
        model: str,
        requests: int,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        duration_ms: int,
        ok: bool,
        error: str | None = None,
    ) -> None:
        self.db.execute(
            """INSERT INTO llm_runs(case_id, agent, task_id, model, requests, input_tokens,
               output_tokens, total_tokens, duration_ms, ok, error, ts)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                case_id, agent, task_id, model, requests, input_tokens, output_tokens,
                total_tokens, duration_ms, int(ok), error, utcnow(),
            ),
        )

    def usage_summary(self, case_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            """SELECT agent, COUNT(*) runs, SUM(requests) requests, SUM(input_tokens) input_tokens,
                      SUM(output_tokens) output_tokens, SUM(total_tokens) total_tokens,
                      SUM(duration_ms) duration_ms, SUM(1-ok) failures
               FROM llm_runs WHERE case_id=? GROUP BY agent ORDER BY agent""",
            (case_id,),
        )
        return [dict(r) for r in rows]

    def save_span(self, row: dict[str, Any]) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO spans(span_id, trace_id, parent_id, case_id, kind, name,
               started_at, ended_at, data, error)
               VALUES (:span_id, :trace_id, :parent_id, :case_id, :kind, :name, :started_at,
                       :ended_at, :data, :error)""",
            row,
        )
