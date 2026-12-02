"""Responsible-AI guardrails.

Three checkpoints around the agents (configured in ``[guardrails]``):

* **input** – :mod:`.requests`: is the request a legitimate due-diligence request? (rules + an LLM
  intent classifier running as an SDK input guardrail of the clarify agent);
* **web input** – :mod:`.injection`: hidden HTML and prompt-injection passages are removed before a
  page enters the case library;
* **output** – :mod:`.pii`, :func:`check_report` and :func:`check_cited_figures`: personal data is
  redacted from reference excerpts and the report, the report's claims must rest on references, and
  the figures of a cited sentence must occur in the sources it cites.
"""

from __future__ import annotations

import re

from ..report.citations import CITE, cited_in
from ..schemas import FinalReport


def check_report(report: FinalReport) -> list[str]:
    """Evidence guardrail on a drafted report: findings that are not backed by references."""
    problems: list[str] = []
    for i, risk in enumerate(report.key_risks, 1):
        if risk.severity != "unverified" and not risk.refs and not cited_in(risk.description):
            problems.append(f"risk.{i} '{risk.title}' ({risk.severity}) cites no reference")
    for i, s in enumerate(report.sections, 1):
        if len(s.body) > 400 and not cited_in(s.body):
            problems.append(f"section {i} '{s.heading}' makes statements without any citation")
    if report.executive_summary and report.key_risks and not cited_in(report.executive_summary) \
            and not any(r.refs for r in report.key_risks):
        problems.append("the executive summary and the key risks cite no reference")
    return problems


_FIGURE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?!\d)")
_SENTENCES = re.compile(r"(?<=[.!?\u3002\uff01\uff1f])\s+|\n+")


def figures(text: str) -> set[str]:
    """Numbers worth checking in ``text``: thousands separators and trailing decimal zeros removed;
    single digits and years are skipped (too common to tell anything)."""
    out = set()
    for m in _FIGURE.finditer(CITE.sub(" ", text or "")):
        whole, dec = m.group(1).replace(",", ""), (m.group(2) or "").rstrip("0")
        if not dec and (len(whole) < 2 or (len(whole) == 4 and 1900 <= int(whole) <= 2100)):
            continue
        out.add(f"{int(whole)}.{dec}" if dec else str(int(whole)))
    return out


def check_cited_figures(services, case_id: str, report: FinalReport) -> list[str]:
    """Hallucination check: every figure in a cited sentence should occur in one of the sources it cites
    (verbatim excerpts or the archived text). Figures the writer derived (sums, changes) are listed
    too, so the reviewer can confirm them; the report itself is not changed."""
    refs = {r.n: r for r in services.store.list_references(case_id)}
    known: dict[int, set[str]] = {}

    def source_figures(n: int) -> set[str]:
        if n not in known:
            ref = refs.get(n)
            text = " ".join(e.text for e in ref.excerpts) if ref else ""
            if ref:
                try:
                    text += " " + services.library.text(case_id, ref.source_id)
                except Exception:  # unreadable archive: the excerpts still count
                    pass
            known[n] = figures(text)
        return known[n]

    blocks = [("executive summary", report.executive_summary, [])]
    blocks += [(f"section '{s.heading}'", s.body, []) for s in report.sections]
    blocks += [(f"risk '{r.title}'", r.description, r.refs) for r in report.key_risks]
    blocks += [(f"timeline {e.date}", e.event, e.refs) for e in report.timeline]
    problems = []
    for where, text, extra_refs in blocks:
        for sentence in _SENTENCES.split(text or ""):
            cited = [n for n in dict.fromkeys(cited_in(sentence) + list(extra_refs)) if n in refs]
            wanted = figures(sentence) if cited else set()
            if not wanted:
                continue
            found = set().union(*(source_figures(n) for n in cited))
            missing = sorted(wanted - found, key=lambda v: float(v))
            if missing:
                cites = "".join(f"[{n}]" for n in cited)
                problems.append(f"{where}: {', '.join(missing)} not found in {cites}: "
                                f"\"{' '.join(sentence.split())[:160]}\"")
    return problems


def output_guardrails(services, case_id: str, report: FinalReport, emit=None) -> list[str]:
    """Redact personal data in ``report`` (in place) and check its evidence; returns the problems found."""
    g = services.settings.guardrails
    if not g.enabled:
        return []
    notes: list[str] = []
    if g.pii_redaction:
        from .pii import redact_model

        counts = redact_model(report)
        if counts:
            msg = "personal data redacted from the report: " + ", ".join(f"{k} x{n}" for k, n in counts.items())
            notes.append(msg)
            if emit:
                emit("guardrail", msg, {"guardrail": "pii", "counts": counts})
    problems = check_report(report)
    if problems and emit:
        emit("guardrail", "evidence check: " + "; ".join(problems)[:600],
             {"guardrail": "evidence", "problems": problems})
    if g.figure_check:
        unmatched = check_cited_figures(services, case_id, report)
        if unmatched and emit:
            emit("guardrail", f"figure check: {len(unmatched)} cited sentence(s) with figures not found in "
                              "their sources (derived or to verify): " + "; ".join(unmatched)[:500],
                 {"guardrail": "figures", "problems": unmatched})
        problems = problems + unmatched
    return notes + problems
