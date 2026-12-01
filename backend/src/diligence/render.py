"""Markdown rendering of reports and of the case scope."""

from __future__ import annotations

from datetime import date

from . import references as R
from .report.blocks import parse_markdown, render_markdown, risk_order
from .report.citations import renumber, report_citations
from .schemas import CaseScope, FinalReport
from .storage.store import CaseStore

RISK_LABEL = {
    "high": "HIGH", "elevated": "ELEVATED", "moderate": "MODERATE", "low": "LOW",
    "insufficient_information": "INSUFFICIENT INFORMATION",
}
DISCLAIMER = (
    "> Preliminary screening based solely on publicly available sources collected automatically. "
    "It is not legal, financial or investment advice. Allegations are reported as allegations. "
    "Verify material points with primary records before relying on them."
)


def render_report(store: CaseStore, case_id: str, report: FinalReport, version: int | None = None,
                  figures: list | None = None) -> str:
    """Markdown report with citations renumbered by first appearance and an APA reference list.
    ``figures`` (selected FigureRecords) are embedded with paths relative to ``reports/``."""
    figures = figures or []
    refs = {r.n: r for r in store.list_references(case_id)}
    sources = {s.id: s for s in store.list_sources(case_id)}
    order = [n for n in report_citations(report, figures) if n in refs]
    mapping = {n: i for i, n in enumerate(order, 1)}

    def cite(text: str) -> str:
        return renumber(text, mapping)

    def nums(values) -> str:
        return "".join(f"[{d}]" for d in sorted({mapping[n] for n in values if n in mapping}))

    counter = [0]

    def figs(section: str) -> list[str]:
        lines = []
        for fig in figures:
            if fig.section.strip().lower() != section.strip().lower():
                continue
            counter[0] += 1
            credit = ""
            if fig.asset_id and (asset := store.get_asset(case_id, fig.asset_id)):
                credit = f" Source: {asset.attribution or asset.title} ({asset.license})."
            elif fig.refs:
                credit = f" Data: {nums(fig.refs)}."
            lines += [f"![{fig.alt_text or fig.title}](../{fig.path})", "",
                      f"*Figure {counter[0]}. {cite(fig.caption or fig.title)}{credit}*", ""]
        return lines

    out: list[str] = [f"# {report.title}", ""]
    meta = f"**Subject:** {report.subject} · **Overall risk:** {RISK_LABEL.get(report.overall_risk, report.overall_risk)}"
    meta += f" · **Case:** `{case_id}`" + (f" v{version}" if version else "") + f" · **Date:** {date.today().isoformat()}"
    def body(text: str) -> str:  # normalised: tables of earlier versions are rebuilt
        return cite(render_markdown(parse_markdown(text)))

    out += [meta, "", DISCLAIMER, "", "## Executive summary", "", body(report.executive_summary), ""]
    out += figs("executive_summary")

    if report.key_risks:
        out += ["## Key risks", "", "| Severity | Risk | References |", "|---|---|---|"]
        for i in risk_order(report):
            k = report.key_risks[i]
            out.append(f"| {k.severity.upper()} | **{k.title}** — {cite(k.description)} | {nums(k.refs)} |")
        out.append("")
    out += figs("key_risks")

    for s in report.sections:
        out += [f"## {s.heading}", "", body(s.body), ""]
        out += figs(s.heading)

    timeline_figs = figs("timeline")
    if report.timeline or timeline_figs:
        out += ["## Timeline", ""] + timeline_figs
    if report.timeline:
        out += ["| Date | Event | References |", "|---|---|---|"]
        for t in report.timeline:
            out.append(f"| {t.date} | {cite(t.event)} | {nums(t.refs)} |")
        out.append("")

    if report.information_gaps:
        out += ["## Unverified points and limitations", ""]
        out += [f"- {cite(g)}" for g in report.information_gaps]
        out.append("")

    appendix = figs("appendix")
    if appendix:
        out += ["## Additional figures", ""] + appendix

    if order:
        out += ["## References", ""]
        for n in order:
            ref = refs[n]
            src = sources.get(ref.source_id)
            if src is None:
                continue
            out.append(f"{mapping[n]}. {R.apa(src)}")
            for e in ref.excerpts[:2]:
                q = " ".join(e.text.split())
                page = f" (p. {e.page})" if e.page else ""
                out.append(f"   > “{q[:300]}{'…' if len(q) > 300 else ''}”{page}")
        out.append("")

    if report.excluded_notes:
        out += ["## Editorial notes", "", f"*Excluded as low relevance:* {report.excluded_notes}", ""]
    return "\n".join(out)


def render_scope(scope: CaseScope) -> str:
    out = [f"# Investigation scope: {scope.subject_name}", "", scope.summary, ""]
    rows = [
        ("Entity type", scope.entity_type), ("Jurisdiction", scope.jurisdiction),
        ("Headquarters", scope.headquarters), ("Website", scope.website), ("Industry", scope.industry),
        ("Identifiers", ", ".join(f"{i.scheme}: {i.value}" for i in scope.identifiers)),
        ("Aliases", ", ".join(f"{a.name} ({a.kind})" for a in scope.aliases)),
        ("Purpose", scope.purpose),
    ]
    out += ["| Field | Value |", "|---|---|"] + [f"| {k} | {v or '-'} |" for k, v in rows] + [""]
    if scope.related_entities:
        out += ["## Related entities"] + [f"- **{r.name}** ({r.relation}) {r.detail}" for r in scope.related_entities] + [""]
    if scope.key_signals:
        out += ["## Signals noted while scoping (unverified)"] + [f"- {k}" for k in scope.key_signals] + [""]
    if scope.is_ambiguous and scope.candidates:
        out += ["## ⚠ Ambiguity: possible entities"]
        out += [f"{i}. **{c.name}** — {c.description} ({c.distinguishing_facts})" for i, c in enumerate(scope.candidates, 1)]
        out.append("")
    out += ["## Questions"] + [f"- **{q.id}** {q.question}  \n  _{q.why}_" for q in scope.questions]
    return "\n".join(out)
