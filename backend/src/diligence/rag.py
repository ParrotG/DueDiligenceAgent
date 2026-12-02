"""Agentic RAG over the case library: chunk index, embeddings and hybrid retrieval.

Every archived source is split into overlapping chunks (about ``rag.chunk_chars`` characters, cut
at paragraph or sentence ends, with page numbers for PDFs). Each chunk is indexed twice:

* lexically in the SQLite FTS5 table ``chunk_fts`` (BM25; exact names, figures, identifiers);
* semantically as an embedding vector (``rag.embedding_model`` through the OpenAI-compatible
  ``/embeddings`` endpoint, e.g. Gemini's ``gemini-embedding-001``), stored in ``chunks.embedding``.

:meth:`Retriever.search` runs both and fuses the rankings with reciprocal rank fusion (RRF), so a
question finds passages that answer it in other words ("income" -> "revenue", "lawsuit" ->
"writ of summons") as well as passages with the exact terms. Agents call it through the
``ask_library`` tool and decide themselves when and with which question to retrieve (agentic RAG);
the exact tools (``find_in_source``, ``read_pdf_pages``) stay, and every quote an agent records is
still verified verbatim against the archived source.

Indexing starts in the background as soon as a page is archived; a search waits briefly for
pending indexing and falls back to BM25 when embeddings are unavailable.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from .web.pdf import PAGE_MARKER

log = logging.getLogger(__name__)
RRF_K = 60
CANDIDATES = 40
RETRY_AFTER_S = 600       # an embedding failure is retried after this long
EMBED_CONCURRENCY = 4     # embedding requests in flight (indexing a whole library at once stays polite)


@dataclass
class Passage:
    source_id: str
    idx: int
    start: int
    end: int
    page: int
    text: str
    score: float
    via: str             # "both" | "meaning" | "keywords"


def chunk_spans(text: str, size: int, overlap: int) -> list[tuple[int, int]]:
    """Overlapping (start, end) spans of about ``size`` characters, cut at paragraph / sentence ends."""
    n = len(text)
    if n == 0:
        return []
    size = max(200, size)
    overlap = max(0, min(overlap, size // 2))
    spans: list[tuple[int, int]] = []
    start = 0
    while start < n:
        end = min(n, start + size)
        if end < n:
            window = text[start + int(size * 0.6):end]
            cut = max(window.rfind("\n\n"), window.rfind("\n"), window.rfind(". "))
            if cut >= 0:
                end = start + int(size * 0.6) + cut + 1
        spans.append((start, end))
        if end >= n:
            break
        nxt = max(start + 1, end - overlap)
        space = text.find(" ", nxt, end)
        start = space + 1 if 0 <= space < end - 1 else nxt
    return spans


def document_spans(text: str, size: int, overlap: int) -> list[tuple[int, int]]:
    """Chunks of a document; a page-marked PDF text is chunked page by page (a chunk never spans two
    pages, so every passage has one page number to cite)."""
    marks = [m.start() for m in PAGE_MARKER.finditer(text)]
    if not marks:
        return chunk_spans(text, size, overlap)
    bounds = ([0] if marks[0] > 0 else []) + marks + [len(text)]
    spans: list[tuple[int, int]] = []
    for a, b in zip(bounds, bounds[1:]):
        if text[a:b].strip():
            spans += [(a + s, a + e) for s, e in chunk_spans(text[a:b], size, overlap)]
    return spans


def _pages(text: str) -> list[tuple[int, int]]:
    return [(m.start(), int(m.group(1))) for m in PAGE_MARKER.finditer(text)]


def _page_of(marks: list[tuple[int, int]], offset: int) -> int:
    page = 0
    for pos, p in marks:
        if pos > offset:
            break
        page = p
    return page


STOPWORDS = set("""a about above after again against all am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further had has have having he
her here hers him his how i if in into is it its itself just me more most my no nor not now of off on once only or
other our out over own same she should so some such than that the their them then there these they this those
through to too under until up very was we were what when where which while who whom why will with would you your
yours much many make made get got""".split())


def _fts_query(query: str) -> str:
    tokens = [t for t in re.findall(r"\w+", query, flags=re.UNICODE) if len(t) > 1 and t.lower() not in STOPWORDS]
    return " OR ".join(f'"{t}"' for t in tokens[:32])


class Embedder:
    """OpenAI-compatible embeddings client (batched, at most :data:`EMBED_CONCURRENCY` requests at once).

    Usage is recorded in ``llm_runs`` (agent ``embedding``, shown per agent) but not added to the case's
    token total: the budget measures generation; embedding a 400-page annual report alone is ~375k
    (much cheaper) tokens and would otherwise distort it."""

    def __init__(self, settings, store=None):
        from openai import AsyncOpenAI

        r = settings.rag
        self.model = r.embedding_model
        self.dimensions = r.dimensions
        self.batch = max(1, min(r.batch, 100))
        self.store = store
        self._sem = asyncio.Semaphore(EMBED_CONCURRENCY)
        self.client = AsyncOpenAI(api_key=settings.resolved_api_key(), base_url=r.base_url or settings.llm.base_url or None,
                                  timeout=settings.llm.request_timeout_s, max_retries=settings.llm.max_retries)

    async def embed(self, texts: list[str], *, case_id: str | None = None) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            part = texts[i:i + self.batch]
            t0 = time.monotonic()
            kwargs: dict[str, Any] = {"model": self.model, "input": part}
            if self.dimensions:
                kwargs["dimensions"] = self.dimensions
            async with self._sem:
                resp = await self.client.embeddings.create(**kwargs)
            data = list(resp.data)
            if all(isinstance(d.index, int) for d in data):   # Gemini leaves index empty (order is kept)
                data.sort(key=lambda d: d.index)
            if len(data) != len(part):
                raise RuntimeError(f"embedding endpoint returned {len(data)} vectors for {len(part)} texts")
            out.extend(d.embedding for d in data)
            usage = getattr(resp, "usage", None)
            tokens = getattr(usage, "prompt_tokens", 0) or sum(len(t) for t in part) // 4  # estimate if not reported
            if self.store is not None:
                self.store.record_llm_run(case_id=case_id, agent="embedding", task_id=None, model=self.model,
                                          requests=1, input_tokens=tokens, output_tokens=0, total_tokens=tokens,
                                          duration_ms=int((time.monotonic() - t0) * 1000), ok=True, error=None)
        return out


class Retriever:
    def __init__(self, services, embedder: Any = None):
        self.services = services
        self.embedder = embedder
        self._pending: dict[tuple[str, str], asyncio.Task] = {}
        self._failed_at: dict[tuple[str, str], float] = {}
        self._matrix: dict[str, tuple[int, np.ndarray, list[tuple[str, int]]]] = {}

    @property
    def settings(self):
        return self.services.settings.rag

    @property
    def db(self):
        return self.services.store.db

    @property
    def model_name(self) -> str:
        return getattr(self.embedder, "model", "") if self.embedder is not None else ""

    # ----------------------------------------------------------------- indexing
    def _state(self, case_id: str, source_id: str) -> str | None:
        row = self.db.query_one("SELECT model FROM chunk_index WHERE case_id=? AND source_id=?", (case_id, source_id))
        return None if row is None else row["model"]

    def chunk_now(self, case_id: str, source_id: str) -> int:
        """Split a source into chunks and index them lexically (synchronous, fast). Idempotent."""
        if self._state(case_id, source_id) is not None:
            return 0
        text = self.services.library.text(case_id, source_id)
        marks = _pages(text)
        spans = document_spans(text, self.settings.chunk_chars, self.settings.overlap_chars)
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM chunks WHERE case_id=? AND source_id=?", (case_id, source_id))
            conn.execute("DELETE FROM chunk_fts WHERE case_id=? AND source_id=?", (case_id, source_id))
            for i, (s, e) in enumerate(spans):
                conn.execute("INSERT INTO chunks(case_id, source_id, idx, start, end, page) VALUES (?,?,?,?,?,?)",
                             (case_id, source_id, i, s, e, _page_of(marks, s)))
                conn.execute("INSERT INTO chunk_fts(case_id, source_id, idx, content) VALUES (?,?,?,?)",
                             (case_id, source_id, i, text[s:e]))
            conn.execute("INSERT OR REPLACE INTO chunk_index(case_id, source_id, chunks, model) VALUES (?,?,?,'')",
                         (case_id, source_id, len(spans)))
        return len(spans)

    async def _embed_source(self, case_id: str, source_id: str) -> None:
        key = (case_id, source_id)
        if self.embedder is None or self._state(case_id, source_id) == self.model_name:
            return
        if time.monotonic() - self._failed_at.get(key, -RETRY_AFTER_S) < RETRY_AFTER_S:
            return
        text = self.services.library.text(case_id, source_id)
        rows = self.db.query("SELECT idx, start, end FROM chunks WHERE case_id=? AND source_id=? ORDER BY idx",
                             (case_id, source_id))
        try:
            vectors = await self.embedder.embed([text[r["start"]:r["end"]] for r in rows], case_id=case_id)
        except Exception as exc:  # noqa: BLE001 - BM25 keeps working
            self._failed_at[key] = time.monotonic()
            log.warning("embedding %s/%s failed: %s", case_id, source_id, exc)
            self.services.events.emit(case_id, "warning", f"embedding {source_id} failed ({type(exc).__name__}); "
                                      "keyword search only for it", agent="rag")
            return
        with self.db.transaction() as conn:
            for r, v in zip(rows, vectors):
                conn.execute("UPDATE chunks SET embedding=? WHERE case_id=? AND source_id=? AND idx=?",
                             (np.asarray(v, dtype=np.float32).tobytes(), case_id, source_id, r["idx"]))
            conn.execute("UPDATE chunk_index SET model=? WHERE case_id=? AND source_id=?",
                         (self.model_name, case_id, source_id))

    def schedule(self, case_id: str, source_id: str) -> asyncio.Task | None:
        """Index a source in the background (called when a page is archived)."""
        if not self.settings.enabled:
            return None
        key = (case_id, source_id)
        task = self._pending.get(key)
        if task is not None and not task.done():
            return task
        try:
            self.chunk_now(case_id, source_id)
        except KeyError:
            return None
        if self.embedder is None or self._state(case_id, source_id) == self.model_name:
            return None
        try:
            task = asyncio.get_running_loop().create_task(self._embed_source(case_id, source_id),
                                                          name=f"embed-{case_id}-{source_id}")
        except RuntimeError:  # no event loop (sync caller): indexed lazily on the next search
            return None
        self._pending[key] = task
        task.add_done_callback(lambda _t: self._pending.pop(key, None))
        return task

    async def ensure(self, case_id: str, source_ids: list[str] | None = None) -> None:
        ids = source_ids or [s.id for s in self.services.store.list_sources(case_id)]
        tasks = [t for sid in ids if (t := self.schedule(case_id, sid)) is not None]
        if tasks:
            await asyncio.wait(tasks, timeout=self.settings.index_timeout_s)

    # ----------------------------------------------------------------- search
    def _keyword(self, case_id: str, query: str, source_ids: list[str] | None) -> list[tuple[str, int]]:
        fts = _fts_query(query)
        if not fts:
            return []
        sql = "SELECT source_id, idx FROM chunk_fts WHERE chunk_fts MATCH ? AND case_id=?"
        params: list[Any] = [fts, case_id]
        if source_ids:
            sql += f" AND source_id IN ({','.join('?' * len(source_ids))})"
            params += source_ids
        sql += " ORDER BY bm25(chunk_fts) LIMIT ?"
        params.append(CANDIDATES)
        return [(r["source_id"], int(r["idx"])) for r in self.db.query(sql, tuple(params))]

    def _vectors(self, case_id: str) -> tuple[np.ndarray, list[tuple[str, int]]]:
        count = self.db.query_one("SELECT COUNT(*) AS n FROM chunks WHERE case_id=? AND embedding IS NOT NULL",
                                  (case_id,))["n"]
        cached = self._matrix.get(case_id)
        if cached and cached[0] == count:
            return cached[1], cached[2]
        rows = self.db.query("SELECT source_id, idx, embedding FROM chunks WHERE case_id=? AND embedding IS NOT NULL",
                             (case_id,))
        keys = [(r["source_id"], int(r["idx"])) for r in rows]
        if not rows:
            matrix = np.zeros((0, 1), dtype=np.float32)
        else:
            matrix = np.vstack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
            matrix /= np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9
        self._matrix[case_id] = (count, matrix, keys)
        return matrix, keys

    async def _semantic(self, case_id: str, query: str, source_ids: list[str] | None) -> list[tuple[str, int]]:
        if self.embedder is None:
            return []
        matrix, keys = self._vectors(case_id)
        if not keys:
            return []
        try:
            q = np.asarray((await self.embedder.embed([query], case_id=case_id))[0], dtype=np.float32)
        except Exception as exc:  # noqa: BLE001
            log.warning("query embedding failed: %s", exc)
            return []
        if q.shape[0] != matrix.shape[1]:
            return []
        scores = matrix @ (q / (np.linalg.norm(q) + 1e-9))
        allowed = set(source_ids) if source_ids else None
        order = np.argsort(-scores)
        out = []
        for i in order:
            if allowed is not None and keys[i][0] not in allowed:
                continue
            out.append(keys[i])
            if len(out) >= CANDIDATES:
                break
        return out

    async def search(self, case_id: str, query: str, *, source_ids: list[str] | None = None,
                     k: int | None = None) -> list[Passage]:
        k = k or self.settings.top_k
        await self.ensure(case_id, source_ids)
        lexical = self._keyword(case_id, query, source_ids)
        semantic = await self._semantic(case_id, query, source_ids)
        fused: dict[tuple[str, int], float] = {}
        via: dict[tuple[str, int], set[str]] = {}
        for name, ranking in (("keywords", lexical), ("meaning", semantic)):
            for rank, key in enumerate(ranking):
                fused[key] = fused.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
                via.setdefault(key, set()).add(name)
        best = sorted(fused.items(), key=lambda kv: -kv[1])
        passages: list[Passage] = []
        texts: dict[str, str] = {}
        taken: dict[str, list[tuple[int, int]]] = {}
        for (sid, idx), score in best:
            row = self.db.query_one("SELECT start, end, page FROM chunks WHERE case_id=? AND source_id=? AND idx=?",
                                    (case_id, sid, idx))
            if row is None:
                continue
            if any(s < row["end"] and row["start"] < e for s, e in taken.get(sid, [])):
                continue  # overlaps a better passage of the same source
            text = texts.get(sid)
            if text is None:
                text = texts[sid] = self.services.library.text(case_id, sid)
            taken.setdefault(sid, []).append((row["start"], row["end"]))
            v = via[(sid, idx)]
            passages.append(Passage(sid, idx, row["start"], row["end"], int(row["page"] or 0),
                                    text[row["start"]:row["end"]], round(score, 4),
                                    "both" if len(v) == 2 else next(iter(v))))
            if len(passages) >= k:
                break
        return passages

    def stats(self, case_id: str) -> dict[str, int]:
        row = self.db.query_one(
            "SELECT COUNT(*) AS chunks, SUM(embedding IS NOT NULL) AS embedded FROM chunks WHERE case_id=?", (case_id,))
        sources = self.db.query_one("SELECT COUNT(*) AS n FROM chunk_index WHERE case_id=?", (case_id,))["n"]
        return {"sources": sources, "chunks": row["chunks"] or 0, "embedded": row["embedded"] or 0}


def build_retriever(services, with_llm: bool) -> Retriever:
    embedder = None
    s = services.settings
    if with_llm and s.rag.enabled and s.rag.embedding_model and s.resolved_api_key():
        embedder = Embedder(s, services.store)
    return Retriever(services, embedder)
