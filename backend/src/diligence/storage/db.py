"""SQLite connection management and schema for the investigation store (``cases.db``).

Conversation memory lives in a *separate* database (``sessions.db``) managed by
the Agents SDK ``SQLiteSession``; the two are linked only by ``case_id``.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 6
# Columns added after a table was first created: (table, column, definition).
ADDED_COLUMNS = [("sources", "flags", "TEXT NOT NULL DEFAULT ''")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- One row per investigation.
CREATE TABLE IF NOT EXISTS cases (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    request       TEXT NOT NULL,
    status        TEXT NOT NULL,
    total_tokens  INTEGER NOT NULL DEFAULT 0,
    counters      TEXT NOT NULL DEFAULT '{}',   -- JSON: per-prefix id counters (S, R, T, Q, C ...)
    meta          TEXT NOT NULL DEFAULT '{}',   -- JSON: clarify dialogue, loop state, revision notes ...
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Case scope agreed with the user (clarify stage), versioned.
CREATE TABLE IF NOT EXISTS scopes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    version     INTEGER NOT NULL,
    data        TEXT NOT NULL,                 -- JSON CaseScope
    confirmed   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

-- Research tasks delegated by the supervisor.
CREATE TABLE IF NOT EXISTS tasks (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    id          TEXT NOT NULL,
    data        TEXT NOT NULL,                 -- JSON ResearchTask
    status      TEXT NOT NULL,                 -- pending | running | done | partial | failed | cancelled
    result      TEXT,                          -- JSON ResearchReport
    refs        TEXT NOT NULL DEFAULT '[]',    -- JSON list of reference numbers recorded by the task
    error       TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- Shared document library: one row per archived web page / document.
CREATE TABLE IF NOT EXISTS sources (
    case_id      TEXT NOT NULL REFERENCES cases(id),
    id           TEXT NOT NULL,
    url          TEXT NOT NULL,
    final_url    TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    site         TEXT NOT NULL DEFAULT '',
    published    TEXT,
    fetched_at   TEXT NOT NULL,
    method       TEXT NOT NULL,                -- httpx | playwright | pdf
    content_hash TEXT NOT NULL,
    tier         TEXT NOT NULL,                -- official | major_media | reference | other
    path         TEXT NOT NULL,
    chars        INTEGER NOT NULL,
    author       TEXT NOT NULL DEFAULT '',
    pages        INTEGER NOT NULL DEFAULT 0,
    links        INTEGER NOT NULL DEFAULT 0,
    added_by     TEXT NOT NULL DEFAULT '',
    flags        TEXT NOT NULL DEFAULT '',     -- guardrail findings, e.g. "injection"
    PRIMARY KEY (case_id, id)
);
CREATE INDEX IF NOT EXISTS ix_sources_url ON sources(case_id, url);
CREATE INDEX IF NOT EXISTS ix_sources_hash ON sources(case_id, content_hash);

CREATE VIRTUAL TABLE IF NOT EXISTS source_fts USING fts5(
    case_id UNINDEXED, source_id UNINDEXED, title, content,
    tokenize = 'porter unicode61'
);

-- Web searches run in a case (shared query cache: agents do not repeat each other's searches).
CREATE TABLE IF NOT EXISTS search_log (
    case_id   TEXT NOT NULL,
    query     TEXT NOT NULL,              -- normalised query + flags
    agent     TEXT NOT NULL DEFAULT '',
    results   TEXT NOT NULL,
    ts        TEXT NOT NULL,
    PRIMARY KEY (case_id, query)
);

-- Retrieval chunks of archived sources (ask_library): position, page and embedding vector.
CREATE TABLE IF NOT EXISTS chunks (
    case_id    TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    start      INTEGER NOT NULL,
    end        INTEGER NOT NULL,
    page       INTEGER NOT NULL DEFAULT 0,
    embedding  BLOB,                           -- float32 vector (NULL = not embedded)
    PRIMARY KEY (case_id, source_id, idx)
);
CREATE TABLE IF NOT EXISTS chunk_index (       -- sources whose chunks are complete
    case_id    TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    chunks     INTEGER NOT NULL,
    model      TEXT NOT NULL DEFAULT '',       -- embedding model ('' = BM25 only)
    PRIMARY KEY (case_id, source_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    case_id UNINDEXED, source_id UNINDEXED, idx UNINDEXED, content,
    tokenize = 'porter unicode61'
);

-- References: one per cited source, numbered [1], [2] ... per case (excerpts + assessments).
CREATE TABLE IF NOT EXISTS refs (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    n           INTEGER NOT NULL,
    source_id   TEXT NOT NULL,
    data        TEXT NOT NULL,                 -- JSON ReferenceRecord
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, n)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_refs_source ON refs(case_id, source_id);

-- Investigation board: questions (Q#), claims (C#), reviews (V#), questions to the user (U#).
CREATE TABLE IF NOT EXISTS board (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    kind        TEXT NOT NULL,                 -- question | claim | review | user_question
    id          TEXT NOT NULL,
    data        TEXT NOT NULL,                 -- JSON record of the kind
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);
CREATE INDEX IF NOT EXISTS ix_board_kind ON board(case_id, kind);

-- Figures (charts, diagrams, screenshots, reference images) for a report version.
CREATE TABLE IF NOT EXISTS figures (
    case_id        TEXT NOT NULL REFERENCES cases(id),
    id             TEXT NOT NULL,
    data           TEXT NOT NULL,              -- JSON FigureRecord
    status         TEXT NOT NULL,
    report_version INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- External / captured images with provenance and licence.
CREATE TABLE IF NOT EXISTS assets (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    id          TEXT NOT NULL,
    data        TEXT NOT NULL,                 -- JSON AssetRecord
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- Versioned final reports (stage 5).
CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    version     INTEGER NOT NULL,
    data        TEXT NOT NULL,                 -- JSON FinalReport
    markdown    TEXT NOT NULL,
    status      TEXT NOT NULL,                 -- draft | accepted
    created_at  TEXT NOT NULL
);

-- Reviewer annotations on a report version (anchored to data-block ids of the report HTML).
CREATE TABLE IF NOT EXISTS annotations (
    case_id        TEXT NOT NULL REFERENCES cases(id),
    id             TEXT NOT NULL,              -- N1, N2 ...
    report_version INTEGER NOT NULL,
    data           TEXT NOT NULL,              -- JSON AnnotationRecord
    status         TEXT NOT NULL,              -- open | submitted | resolved | orphaned
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- Conversation with the case assistant (AG-UI message history of the right-hand panel).
CREATE TABLE IF NOT EXISTS chat_threads (
    case_id     TEXT PRIMARY KEY REFERENCES cases(id),
    messages    TEXT NOT NULL,                 -- JSON list of AG-UI messages
    updated_at  TEXT NOT NULL
);

-- Human-in-the-loop checkpoints.
CREATE TABLE IF NOT EXISTS interrupts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    kind        TEXT NOT NULL,                 -- confirm_scope | review_report
    payload     TEXT NOT NULL,
    response    TEXT,
    status      TEXT NOT NULL,                 -- open | resolved
    created_at  TEXT NOT NULL,
    resolved_at TEXT
);

-- Workflow event log (stage transitions, tool calls, warnings).
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id  TEXT,
    ts       TEXT NOT NULL,
    stage    TEXT NOT NULL DEFAULT '',
    agent    TEXT NOT NULL DEFAULT '',
    kind     TEXT NOT NULL,
    message  TEXT NOT NULL,
    data     TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_case ON events(case_id, id);

-- Token usage per agent run.
CREATE TABLE IF NOT EXISTS llm_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id       TEXT,
    agent         TEXT NOT NULL,
    task_id       TEXT,
    model         TEXT NOT NULL,
    requests      INTEGER NOT NULL,
    input_tokens  INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    total_tokens  INTEGER NOT NULL,
    duration_ms   INTEGER NOT NULL,
    ok            INTEGER NOT NULL,
    error         TEXT,
    ts            TEXT NOT NULL
);

-- Agents SDK trace spans (observability).
CREATE TABLE IF NOT EXISTS spans (
    span_id    TEXT PRIMARY KEY,
    trace_id   TEXT NOT NULL,
    parent_id  TEXT,
    case_id    TEXT,
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL,
    started_at TEXT,
    ended_at   TEXT,
    data       TEXT,
    error      TEXT
);
CREATE INDEX IF NOT EXISTS ix_spans_trace ON spans(trace_id);

-- Memory: learned lessons / preferences (L#). case_id is set for scope 'case', NULL for 'global'.
DROP TABLE IF EXISTS learnings;
CREATE TABLE IF NOT EXISTS lessons (
    id          TEXT PRIMARY KEY,
    case_id     TEXT,
    scope       TEXT NOT NULL,                 -- case | global
    status      TEXT NOT NULL,                 -- proposed | active | rejected | retired
    data        TEXT NOT NULL,                 -- JSON LessonRecord
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_lessons_case ON lessons(case_id);

-- Nominations from working agents, processed by the memory curator.
CREATE TABLE IF NOT EXISTS lesson_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL,
    status      TEXT NOT NULL,                 -- pending | done | failed
    data        TEXT NOT NULL,                 -- JSON LessonNote
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_lesson_notes_status ON lesson_notes(status);

-- Change log of lessons (who changed what).
CREATE TABLE IF NOT EXISTS lesson_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id   TEXT NOT NULL,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,                 -- curator | user | system
    action      TEXT NOT NULL,
    data        TEXT
);
CREATE INDEX IF NOT EXISTS ix_lesson_history ON lesson_history(lesson_id, id);
"""


class Database:
    """Thread-safe wrapper around a single SQLite connection.

    The workflow runs inside one asyncio event loop; SQLite calls are short and
    synchronous, so a single connection guarded by a re-entrant lock is enough.
    """

    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        for table, column, definition in ADDED_COLUMNS:
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if column not in have:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute(sql, params).fetchone()

    def transaction(self) -> "_Transaction":
        return _Transaction(self)

    def close(self) -> None:
        with self.lock:
            self.conn.close()


class _Transaction:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self) -> sqlite3.Connection:
        self.db.lock.acquire()
        self.db.conn.execute("BEGIN")
        return self.db.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.db.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db.lock.release()
