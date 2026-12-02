"""Per-case shared document library (the agentic-RAG corpus).

Every page an agent fetches is archived here once and becomes citable:

* the extracted text is written to ``data/cases/<case>/library/<S#>.txt``
  (plus ``<S#>.json`` metadata, ``<S#>.links.json`` hyperlinks of web pages and ``<S#>.pdf``
  for PDFs) so humans and sandboxed agents can read it;
* the text is indexed in the SQLite FTS5 table ``source_fts`` for BM25 search;
* :meth:`DocumentLibrary.locate_quote` verifies that a quote really occurs in an
  archived source — the deterministic anti-hallucination check used when
  agents record reference excerpts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from ..config import Settings
from ..schemas import SourceRecord
from ..web.fetch import FetchedDocument
from ..web.source_tier import classify_source
from .store import CaseStore

_QUOTE_TRANSLATION = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'",
        "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
        " ": " ", "…": "...",
    }
)


@dataclass
class QuoteMatch:
    start: int
    end: int
    text: str        # exact text from the source
    score: float     # 1.0 = exact (normalised) match


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Lower-case, unify punctuation and collapse whitespace, keeping an index map
    from each normalised character back to its position in ``text``."""
    out: list[str] = []
    index: list[int] = []
    prev_space = True
    for i, ch in enumerate(text.translate(_QUOTE_TRANSLATION)):
        if ch.isspace():
            if not prev_space:
                out.append(" ")
                index.append(i)
            prev_space = True
            continue
        out.append(ch.lower())
        index.append(i)
        prev_space = False
    return "".join(out), index


def _fts_query(query: str) -> str:
    tokens = [t for t in re.findall(r"\w+", query, flags=re.UNICODE) if len(t) > 1]
    return " OR ".join(f'"{t}"' for t in tokens[:24])


class DocumentLibrary:
    def __init__(self, store: CaseStore, settings: Settings):
        self.store = store
        self.settings = settings

    def _dir(self, case_id: str) -> Path:
        path = self.settings.case_dir(case_id) / "library"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def library_dir(self, case_id: str) -> Path:
        return self._dir(case_id)

    # ------------------------------------------------------------------ add
    def add(self, case_id: str, doc: FetchedDocument, added_by: str = "") -> tuple[SourceRecord, bool]:
        """Archive a fetched document. Returns ``(record, is_new)``; duplicates
        (same URL or identical text) return the existing record.

        With the injection firewall on (``guardrails.injection_scan``), suspected prompt-injection
        passages are cut out of the text first; the findings go to ``<S#>.flags.json`` and the
        source's ``flags``, which the reading tools and the UI show."""
        existing = self.store.find_source(case_id, url=doc.url, content_hash=doc.content_hash)
        if existing is None and doc.final_url != doc.url:
            existing = self.store.find_source(case_id, url=doc.final_url)
        if existing:
            return existing, False
        source_id = self.store.next_id(case_id, "S")
        folder = self._dir(case_id)
        flags, findings = self._screen(doc)
        if findings:
            (folder / f"{source_id}.flags.json").write_text(json.dumps(findings, ensure_ascii=False, indent=1), "utf-8")
        text_path = folder / f"{source_id}.txt"
        text_path.write_text(doc.text, "utf-8")
        if doc.links:
            (folder / f"{source_id}.links.json").write_text(json.dumps(doc.links, ensure_ascii=False), "utf-8")
        if doc.pdf is not None:
            (folder / f"{source_id}.pdf").write_bytes(doc.pdf)
        rec = SourceRecord(
            id=source_id,
            case_id=case_id,
            url=doc.url,
            final_url=doc.final_url,
            title=doc.title or doc.final_url,
            site=doc.site,
            published=doc.published,
            fetched_at=doc.fetched_at,
            method=doc.method,
            content_hash=doc.content_hash,
            tier=classify_source(doc.final_url),
            path=str(text_path),
            chars=len(doc.text),
            author=(doc.author or "").strip()[:200],
            pages=doc.pages,
            links=len(doc.links),
            added_by=added_by,
            flags=flags,
        )
        (folder / f"{source_id}.json").write_text(
            rec.model_dump_json(indent=2), "utf-8"
        )
        self.store.insert_source(rec)
        self.store.db.execute(
            "INSERT INTO source_fts(case_id, source_id, title, content) VALUES (?,?,?,?)",
            (case_id, source_id, rec.title, doc.text),
        )
        return rec, True

    def _screen(self, doc: FetchedDocument) -> tuple[str, list[dict]]:
        """Injection firewall: clean ``doc.text`` in place; return (flags, findings)."""
        g = self.settings.guardrails
        if not (g.enabled and g.injection_scan):
            return "", []
        from ..safety.injection import scan

        result = scan(doc.text)
        findings = [{"kind": f.kind, "excerpt": f.excerpt} for f in result.findings]
        if doc.hidden_removed:
            findings.insert(0, {"kind": "hidden_html", "excerpt": f"{doc.hidden_removed} hidden element(s) dropped"})
        if not result.findings:  # hidden menus etc. are common: dropping them is not a finding
            return "", []
        doc.text = result.text
        return "injection: " + result.summary(), findings

    def findings(self, case_id: str, source_id: str) -> list[dict]:
        path = self._dir(case_id) / f"{source_id}.flags.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else []

    # ----------------------------------------------------------------- read
    def links(self, case_id: str, source_id: str) -> list[dict]:
        path = self._dir(case_id) / f"{source_id}.links.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else []

    def pdf_bytes(self, case_id: str, source_id: str) -> bytes | None:
        path = self._dir(case_id) / f"{source_id}.pdf"
        return path.read_bytes() if path.exists() else None

    def text(self, case_id: str, source_id: str) -> str:
        rec = self.store.get_source(case_id, source_id)
        if rec is None:
            raise KeyError(f"unknown source {source_id}")
        return self._path(case_id, rec).read_text("utf-8")

    def _path(self, case_id: str, rec) -> Path:
        """Archived text path; resolved inside the case directory so that data created in the
        container (/app/data) and on the host (./data) stay interchangeable."""
        local = self.settings.case_dir(case_id) / "library" / f"{rec.id}.txt"
        return local if local.exists() else Path(rec.path)

    def read(self, case_id: str, source_id: str, offset: int = 0, length: int = 6000) -> dict:
        rec = self.store.get_source(case_id, source_id)
        if rec is None:
            raise KeyError(f"unknown source {source_id}")
        text = self._path(case_id, rec).read_text("utf-8")
        offset = max(0, min(offset, len(text)))
        chunk = text[offset : offset + length]
        return {
            "source_id": source_id,
            "title": rec.title,
            "url": rec.final_url,
            "tier": rec.tier,
            "published": rec.published,
            "offset": offset,
            "next_offset": offset + len(chunk) if offset + len(chunk) < len(text) else None,
            "total_chars": len(text),
            "text": chunk,
        }

    # --------------------------------------------------------------- search
    def search(self, case_id: str, query: str, limit: int = 8) -> list[dict]:
        fts = _fts_query(query)
        if not fts:
            return []
        rows = self.store.db.query(
            """SELECT source_id, title, snippet(source_fts, 3, '[', ']', ' … ', 40) AS snippet,
                      bm25(source_fts) AS score
               FROM source_fts WHERE source_fts MATCH ? AND case_id = ?
               ORDER BY score LIMIT ?""",
            (fts, case_id, limit),
        )
        results = []
        for r in rows:
            rec = self.store.get_source(case_id, r["source_id"])
            results.append(
                {
                    "source_id": r["source_id"],
                    "title": r["title"],
                    "url": rec.final_url if rec else "",
                    "tier": rec.tier if rec else "",
                    "snippet": r["snippet"],
                }
            )
        return results

    # ------------------------------------------------------- quote checking
    def locate_quote(self, case_id: str, source_id: str, quote: str, min_score: float = 0.85) -> QuoteMatch | None:
        """Find ``quote`` inside the archived source text.

        Matching is whitespace/case/punctuation-insensitive; if no exact match is
        found, a fuzzy match (difflib ratio >= ``min_score``) is accepted so that
        minor transcription differences do not reject genuine quotes. The returned
        ``text`` is always the *original* source text, never the agent's version.
        """
        try:
            text = self.text(case_id, source_id)
        except KeyError:
            return None
        return locate_in_text(text, quote, min_score)


def locate_in_text(text: str, quote: str, min_score: float = 0.85) -> QuoteMatch | None:
    norm_text, idx = _normalise_with_map(text)
    norm_quote, _ = _normalise_with_map(quote.strip().strip('"').strip("'"))
    if len(norm_quote) < 8 or not norm_text:
        return None
    pos = norm_text.find(norm_quote)
    if pos >= 0:
        start, end = idx[pos], idx[pos + len(norm_quote) - 1] + 1
        return QuoteMatch(start, end, text[start:end], 1.0)
    # Fuzzy: anchor on the longest common block, then score the surrounding window.
    matcher = SequenceMatcher(None, norm_text, norm_quote, autojunk=False)
    block = matcher.find_longest_match(0, len(norm_text), 0, len(norm_quote))
    if block.size < min(20, len(norm_quote) // 3):
        return None
    win_start = max(0, block.a - block.b)
    win_end = min(len(norm_text), win_start + len(norm_quote))
    best: tuple[float, int, int] = (0.0, win_start, win_end)
    for shift in range(-10, 11, 2):
        s = max(0, win_start + shift)
        e = min(len(norm_text), s + len(norm_quote))
        score = SequenceMatcher(None, norm_text[s:e], norm_quote, autojunk=False).ratio()
        if score > best[0]:
            best = (score, s, e)
    score, s, e = best
    if score < min_score or e <= s:
        return None
    start, end = idx[s], idx[e - 1] + 1
    return QuoteMatch(start, end, text[start:end], round(score, 3))
