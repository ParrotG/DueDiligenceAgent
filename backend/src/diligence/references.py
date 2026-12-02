"""The case's reference library: one :class:`ReferenceRecord` per cited source.

A reference is created the first time an agent records an excerpt of an archived source and
gets the next citation number ``[n]`` of the case. Later excerpts and assessments of the same
source (from any agent) are appended to it. Quotes are verified against the archived text
(:meth:`DocumentLibrary.locate_quote`) and stored in the source's exact wording; summaries are
allowed but stored as such.

Also: APA-style reference entries and the compact reference digests used in agent prompts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .schemas import Assessment, Excerpt, ReferenceRecord, SourceRecord
from .web.pdf import page_at

MIN_QUOTE, MAX_QUOTE = 15, 1500
MAX_SUMMARY = 1200
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


@dataclass
class RecordResult:
    ref: ReferenceRecord | None
    added: list[Excerpt] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    new: bool = False
    error: str = ""


def _private(services, text: str) -> str:
    """PII guardrail: excerpts leave the library (UI, report, other agents) with personal data redacted.
    The quote was verified against the archived source before; the archive itself stays verbatim."""
    g = services.settings.guardrails
    if not (g.enabled and g.pii_redaction):
        return text
    from .safety.pii import redact

    return redact(text).text


def record_reference(services, case_id: str, source_id: str, *, quotes: list[str], summary: str = "",
                     note: str = "", assessment: str = "", reliability: str = "medium",
                     primary: bool | None = None, by: str = "", task_id: str = "") -> RecordResult:
    store, library = services.store, services.library
    src = store.get_source(case_id, source_id)
    if src is None:
        return RecordResult(None, error=f"Unknown source {source_id}. Fetch the page first.")
    text = library.text(case_id, source_id)
    existing = store.reference_for_source(case_id, source_id)
    known = {(e.start, e.end) for e in existing.excerpts} if existing else set()
    added: list[Excerpt] = []
    rejected: list[str] = []
    for q in quotes or []:
        q = (q or "").strip()
        if not q:
            continue
        if len(q) < MIN_QUOTE or len(q) > MAX_QUOTE:
            rejected.append(f"{q[:60]!r}: quotes must be {MIN_QUOTE}-{MAX_QUOTE} characters")
            continue
        m = library.locate_quote(case_id, source_id, q)
        if m is None:
            rejected.append(f"{q[:80]!r}: not found in {source_id} (copy it verbatim)")
            continue
        if (m.start, m.end) in known:
            continue
        known.add((m.start, m.end))
        added.append(Excerpt(text=_private(services, m.text), kind="quote", start=m.start, end=m.end,
                             page=page_at(text, m.start) if src.pages else None, note=note.strip(), added_by=by))
    summary = (summary or "").strip()
    if summary:
        added.append(Excerpt(text=_private(services, summary[:MAX_SUMMARY]), kind="summary", note=note.strip(), added_by=by))
    if not added and (rejected or not (assessment.strip() and existing)):
        # (an assessment alone may extend an existing reference, but not when its quotes failed)
        return RecordResult(existing, rejected=rejected,
                            error="Nothing recorded: give at least one verbatim quote (or a summary).")
    rel = reliability if reliability in ("high", "medium", "low") else "medium"
    ref = existing
    is_new = ref is None
    if ref is None:
        n = int(store.next_id(case_id, "R")[1:])
        ref = ReferenceRecord(n=n, case_id=case_id, source_id=source_id)
    ref.excerpts.extend(added)
    if assessment.strip():
        ref.assessments.append(Assessment(text=assessment.strip(), reliability=rel, primary=primary, by=by,
                                          task_id=task_id))
    store.save_reference(ref)
    return RecordResult(ref, added=added, rejected=rejected, new=is_new)


# --------------------------------------------------------------------------- APA
def _apa_date(published: str | None) -> str:
    if not published:
        return "n.d."
    p = published.strip()[:10]
    try:
        d = date.fromisoformat(p)
        return f"{d.year}, {_MONTHS[d.month - 1]} {d.day}"
    except ValueError:
        return p[:4] if p[:4].isdigit() else "n.d."


def apa(src: SourceRecord) -> str:
    """APA 7-style reference entry (Markdown italics for the title)."""
    title = " ".join((src.title or src.final_url).split()).rstrip(".")
    author = " ".join((src.author or "").split()).rstrip(".")
    site = " ".join((src.site or "").split()).rstrip(".")
    when = _apa_date(src.published)
    if author:
        out = f"{author}. ({when}). *{title}*."
        if site and site.lower() != author.lower():
            out += f" {site}."
    else:
        out = f"*{title}*. ({when})."
        if site:
            out += f" {site}."
    if src.published:
        return f"{out} {src.final_url}"
    try:
        accessed = date.fromisoformat(src.fetched_at[:10])
        return f"{out} Retrieved {_MONTHS[accessed.month - 1]} {accessed.day}, {accessed.year}, from {src.final_url}"
    except ValueError:
        return f"{out} {src.final_url}"


# --------------------------------------------------------------------------- digests
def _short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def reliability(ref: ReferenceRecord) -> str:
    vals = [a.reliability for a in ref.assessments]
    return vals[-1] if vals else "unassessed"


def ref_header(ref: ReferenceRecord, src: SourceRecord | None) -> str:
    if src is None:
        return f"[{ref.n}] {ref.source_id}"
    primary = next((a.primary for a in reversed(ref.assessments) if a.primary is not None), None)
    tags = [src.tier, (src.published or "")[:10] or "undated", f"reliability {reliability(ref)}"]
    if primary is not None:
        tags.append("primary" if primary else "secondary")
    return f"[{ref.n}] {_short(src.title, 110)} — {src.site} ({', '.join(t for t in tags if t)}) {src.id}"


def ref_digest(ref: ReferenceRecord, src: SourceRecord | None, *, excerpt_chars: int = 280,
               max_excerpts: int = 3, assessment_chars: int = 300) -> str:
    lines = [ref_header(ref, src)]
    for e in ref.excerpts[:max_excerpts]:
        page = f"p.{e.page} " if e.page else ""
        kind = "summary: " if e.kind == "summary" else ""
        lines.append(f"    - {page}{kind}\"{_short(e.text, excerpt_chars)}\"" + (f" ({_short(e.note, 100)})" if e.note else ""))
    if len(ref.excerpts) > max_excerpts:
        lines.append(f"    - … {len(ref.excerpts) - max_excerpts} more excerpt(s) (read_reference)")
    if ref.assessments:
        lines.append(f"    assessment: {_short(ref.assessments[-1].text, assessment_chars)}")
    return "\n".join(lines)


def ref_detail(ref: ReferenceRecord, src: SourceRecord | None) -> str:
    lines = [ref_header(ref, src)]
    if src is not None:
        lines.append(f"    APA: {apa(src)}")
    for i, e in enumerate(ref.excerpts, 1):
        page = f" p.{e.page}" if e.page else ""
        lines.append(f"  ({i}){page} [{e.kind}, by {e.added_by or '?'}] \"{e.text}\"" + (f"\n      note: {e.note}" if e.note else ""))
    for a in ref.assessments:
        prim = "" if a.primary is None else (" primary" if a.primary else " secondary")
        lines.append(f"  assessment by {a.by or '?'} ({a.reliability}{prim}): {a.text}")
    return "\n".join(lines)


def digest(services, case_id: str, numbers=None, **kw) -> str:
    store = services.store
    sources = {s.id: s for s in store.list_sources(case_id)}
    refs = store.list_references(case_id, numbers)
    return "\n".join(ref_digest(r, sources.get(r.source_id), **kw) for r in refs) or "(no references yet)"


def search(services, case_id: str, query: str, limit: int = 8) -> list[ReferenceRecord]:
    """Rank references by query-term overlap with title, excerpts and assessments."""
    import re

    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
    if not terms:
        return []
    store = services.store
    sources = {s.id: s for s in store.list_sources(case_id)}
    scored = []
    for r in store.list_references(case_id):
        src = sources.get(r.source_id)
        hay = " ".join([src.title if src else "", src.site if src else ""]
                       + [e.text + " " + e.note for e in r.excerpts] + [a.text for a in r.assessments]).lower()
        score = sum(hay.count(t) for t in terms) + 3 * sum(1 for t in terms if t in hay)
        if score:
            scored.append((score, r.n, r))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [r for _, _, r in scored[:limit]]
