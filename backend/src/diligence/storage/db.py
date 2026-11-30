"""SQLite connection management and schema for the investigation store (``cases.db``).

Conversation memory lives in a *separate* database (``sessions.db``) managed by
the Agents SDK ``SQLiteSession``; the two are linked only by ``case_id``.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 3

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
    counters      TEXT NOT NULL DEFAULT '{}',   -- JSON: per-prefix id counters (S, E, F)
    meta          TEXT NOT NULL DEFAULT '{}',   -- JSON: intake result, reviewer notes/feedback
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- Versioned research briefs (stage 2).
CREATE TABLE IF NOT EXISTS briefs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    version     INTEGER NOT NULL,
    data        TEXT NOT NULL,                 -- JSON ResearchBrief
    confirmed   INTEGER NOT NULL DEFAULT 0,
    user_notes  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

-- Versioned research plans (stage 3).
CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL REFERENCES cases(id),
    version     INTEGER NOT NULL,
    data        TEXT NOT NULL,                 -- JSON ResearchPlan
    approved    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

-- Research tasks assigned to workers (stage 4).
CREATE TABLE IF NOT EXISTS tasks (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    id          TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    data        TEXT NOT NULL,                 -- JSON ResearchTask
    status      TEXT NOT NULL,                 -- pending | running | done | failed | skipped
    result      TEXT,                          -- JSON SubReport
    rounds      INTEGER NOT NULL DEFAULT 0,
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
    method       TEXT NOT NULL,                -- httpx | playwright | pdf | snippet
    content_hash TEXT NOT NULL,
    tier         TEXT NOT NULL,                -- official | major_media | reference | other
    path         TEXT NOT NULL,
    chars        INTEGER NOT NULL,
    added_by     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (case_id, id)
);
CREATE INDEX IF NOT EXISTS ix_sources_url ON sources(case_id, url);
CREATE INDEX IF NOT EXISTS ix_sources_hash ON sources(case_id, content_hash);

CREATE VIRTUAL TABLE IF NOT EXISTS source_fts USING fts5(
    case_id UNINDEXED, source_id UNINDEXED, title, content,
    tokenize = 'porter unicode61'
);

-- Verbatim quotes extracted from sources (verified against the archived text).
CREATE TABLE IF NOT EXISTS evidence (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    id          TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    quote       TEXT NOT NULL,
    char_start  INTEGER,
    char_end    INTEGER,
    note        TEXT NOT NULL DEFAULT '',
    task_id     TEXT,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- Findings (claims) produced by workers and checked by the verifier.
CREATE TABLE IF NOT EXISTS findings (
    case_id       TEXT NOT NULL REFERENCES cases(id),
    id            TEXT NOT NULL,
    task_id       TEXT NOT NULL,
    statement     TEXT NOT NULL,
    kind          TEXT NOT NULL,               -- fact | allegation | assessment
    significance  TEXT NOT NULL,               -- high | medium | low
    risk_flag     INTEGER NOT NULL DEFAULT 0,
    confidence    TEXT NOT NULL,               -- high | medium | low
    evidence_ids  TEXT NOT NULL,               -- JSON list
    status        TEXT NOT NULL,               -- draft | supported | partial | unsupported | contradicted | dropped
    verifier_note TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

-- Quantitative datapoints (metric/value/period) backed by one evidence quote.
CREATE TABLE IF NOT EXISTS datapoints (
    case_id     TEXT NOT NULL REFERENCES cases(id),
    id          TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    unit        TEXT NOT NULL,
    period      TEXT NOT NULL,
    entity      TEXT NOT NULL DEFAULT '',
    evidence_id TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    task_id     TEXT,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);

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
    kind        TEXT NOT NULL,                 -- confirm_brief | approve_plan | review_report | budget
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

-- Learned skills / preferences (human-gated, used by the learning agent).
CREATE TABLE IF NOT EXISTS learnings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    kind           TEXT NOT NULL,              -- skill | preference
    scope          TEXT NOT NULL,              -- agent role or 'global'
    title          TEXT NOT NULL,
    content        TEXT NOT NULL,
    rationale      TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL,              -- proposed | approved | rejected
    source_case_id TEXT,
    uses           INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    decided_at     TEXT
);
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
