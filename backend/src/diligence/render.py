"""Markdown rendering of reports, briefs and plans."""

from __future__ import annotations

import re
from datetime import date

from .roles.synthesizer import cited_ids
from .schemas import FinalReport, ResearchBrief, ResearchPlan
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


def _link_citations(text: str) -> str:
    return re.sub(r"\[(F\d+)\]", lambda m: f"[[{m.group(1)}]](#{m.group(1).lower()})", text)


def render_report(store: CaseStore, case_id: str, report: FinalReport, version: int | None = None,
                  figures: list | None = None) -> str:
    """Markdown report. ``figures`` (selected FigureRecords) are embedded with paths relative to
    ``data/cases/<id>/reports/``."""
    figures = figures or []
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
            elif fig.datapoint_ids or fig.finding_ids:
                credit = f" Data: {', '.join(fig.datapoint_ids or fig.finding_ids)}."
            lines += [f"![{fig.alt_text or fig.title}](../{fig.path})", "",
                      f"*Figure {counter[0]}. {_link_citations(fig.caption or fig.title)}{credit}*", ""]
        return lines

    out: list[str] = [f"# {report.title}", ""]
    meta = f"**Subject:** {report.subject} · **Overall risk:** {RISK_LABEL.get(report.overall_risk, report.overall_risk)}"
    meta += f" · **Case:** `{case_id}`" + (f" v{version}" if version else "") + f" · **Date:** {date.today().isoformat()}"
    out += [meta, "", DISCLAIMER, "", "## Executive summary", "", _link_citations(report.executive_summary), ""]
    out += figs("executive_summary")

    if report.key_risks:
        out += ["## Key risks", "", "| Severity | Risk | Evidence |", "|---|---|---|"]
        for k in report.key_risks:
            refs = " ".join(f"[{f}](#{f.lower()})" for f in k.finding_ids)
            out.append(f"| {k.severity.upper()} | **{k.title}** — {_link_citations(k.description)} | {refs} |")
        out.append("")
    out += figs("key_risks")

    for s in report.sections:
        out += [f"## {s.heading}", "", _link_citations(s.body), ""]
        out += figs(s.heading)

    timeline_figs = figs("timeline")
    if report.timeline or timeline_figs:
        out += ["## Timeline", ""] + timeline_figs
    if report.timeline:
        out += ["| Date | Event | Evidence |", "|---|---|---|"]
        for t in report.timeline:
            refs = " ".join(f"[{f}](#{f.lower()})" for f in t.finding_ids)
            out.append(f"| {t.date} | {t.event} | {refs} |")
        out.append("")

    if report.information_gaps:
        out += ["## Information gaps & limitations", ""]
        out += [f"- {g}" for g in report.information_gaps]
        out.append("")

    # Evidence index: every cited finding with its verified quotes and sources.
    ids = cited_ids(report)
    findings = {f.id: f for f in store.list_findings(case_id)}
    sources = {s.id: s for s in store.list_sources(case_id)}
    used_sources: list[str] = []
    if ids:
        out += ["## Evidence index", ""]
        for fid in ids:
            f = findings.get(fid)
            if not f:
                continue
            out.append(f'<a id="{fid.lower()}"></a>**{fid}** · {f.status} · {f.confidence} confidence · {f.kind}  ')
            out.append(f"{f.statement}")
            for ev in store.get_evidence(case_id, f.evidence_ids):
                s = sources.get(ev.source_id)
                if s and s.id not in used_sources:
                    used_sources.append(s.id)
                label = f"[{ev.source_id}] {s.site} ({s.tier})" if s else f"[{ev.source_id}]"
                quote = " ".join(ev.quote.split())
                out.append(f"  - {label}: “{quote[:400]}{'…' if len(quote) > 400 else ''}”")
            if f.verifier_note:
                out.append(f"  - *Verifier:* {f.verifier_note}")
            out.append("")

    if used_sources:
        out += ["## Sources", ""]
        for sid in used_sources:
            s = sources[sid]
            pub = f", published {s.published}" if s.published else ""
            out.append(f"- **{s.id}** [{s.title}]({s.final_url}) — {s.site}, {s.tier}{pub}, accessed {s.fetched_at[:10]}")
        out.append("")

    appendix = figs("appendix")
    if appendix:
        out += ["## Additional figures", ""] + appendix

    if report.excluded_notes:
        out += ["## Editorial notes", "", f"*Excluded as low relevance:* {report.excluded_notes}", ""]
    return "\n".join(out)


def render_brief(brief: ResearchBrief) -> str:
    out = [f"# Research brief: {brief.subject_name}", "", brief.summary, ""]
    rows = [
        ("Entity type", brief.entity_type), ("Jurisdiction", brief.jurisdiction),
        ("Headquarters", brief.headquarters), ("Website", brief.website), ("Industry", brief.industry),
        ("Identifiers", ", ".join(f"{i.scheme}: {i.value}" for i in brief.identifiers)),
        ("Aliases", ", ".join(f"{a.name} ({a.kind})" for a in brief.aliases)),
        ("Purpose", brief.investigation_purpose), ("Focus areas", ", ".join(brief.focus_areas)),
    ]
    out += ["| Field | Value |", "|---|---|"] + [f"| {k} | {v or '-'} |" for k, v in rows] + [""]
    if brief.related_entities:
        out += ["## Related entities"] + [f"- **{r.name}** ({r.relation}) {r.detail}" for r in brief.related_entities] + [""]
    if brief.history:
        out += ["## History"] + [f"- {m.date or '?'}: {m.event}" for m in brief.history] + [""]
    if brief.key_features:
        out += ["## Key features"] + [f"- {k}" for k in brief.key_features] + [""]
    if brief.initial_red_flags:
        out += ["## Initial red flags (unverified)"] + [f"- {k}" for k in brief.initial_red_flags] + [""]
    if brief.proposed_topics:
        out += ["## Proposed research topics"] + [f"- {k}" for k in brief.proposed_topics] + [""]
    if brief.is_ambiguous and brief.candidates:
        out += ["## ⚠ Ambiguity: possible entities"]
        out += [f"{i}. **{c.name}** — {c.description} ({c.distinguishing_facts})" for i, c in enumerate(brief.candidates, 1)]
        out.append("")
    if brief.clarifying_questions:
        out += ["## Clarifying questions"] + [f"- {q}" for q in brief.clarifying_questions] + [""]
    out.append(f"*Sources: {', '.join(brief.source_ids) or '-'}*")
    return "\n".join(out)


def render_plan(plan: ResearchPlan) -> str:
    out = [f"# Research plan", "", f"**Objective:** {plan.objective}", ""]
    for t in plan.tasks:
        out += [
            f"### {t.id} · {t.title}  _(dimension: {t.dimension}, priority: {t.priority})_",
            f"- **Question:** {t.question}",
            f"- **Why:** {t.rationale}",
            f"- **Success criteria:** {t.success_criteria}",
            f"- **Seed queries:** {'; '.join(t.seed_queries)}",
            "",
        ]
    if plan.out_of_scope:
        out += ["**Out of scope:** " + "; ".join(plan.out_of_scope)]
    return "\n".join(out)
