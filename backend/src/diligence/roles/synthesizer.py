"""Stage 5b – Synthesizer: turn verified findings into a decision-oriented report."""

from __future__ import annotations

import re

from agents import Agent

from ..llm import model_settings
from ..schemas import FinalReport, FindingRecord, ResearchBrief
from .context import AgentContext
from .prompts import SYNTHESIZER, build_instructions
from .runner import run_agent
from .worker import brief_digest

USABLE_STATUSES = ("supported", "partial")
_CITE = re.compile(r"\[(F\d+)\]")


def build_synthesizer_agent(settings, language: str = "English") -> Agent[AgentContext]:
    from ..report.icons import SUGGESTED

    return Agent[AgentContext](
        name="report_editor",
        instructions=build_instructions(SYNTHESIZER, language=language, icons=", ".join(SUGGESTED)),
        model=settings.llm.model_for("synthesizer"),
        model_settings=model_settings(settings, "synthesizer"),
        output_type=FinalReport,
    )


def _synth_input(services, case_id: str, brief: ResearchBrief, findings: list[FindingRecord],
                 instructions: str, previous: FinalReport | None) -> str:
    store = services.store
    sources = {s.id: s for s in store.list_sources(case_id)}
    parts = [
        "## Subject profile\n" + brief_digest(brief),
        "## Focus areas\n" + (", ".join(brief.focus_areas) or "-"),
    ]
    task_lines = []
    for t in store.list_tasks(case_id):
        r = t["result"]
        if r is None:
            task_lines.append(f"- {t['id']} {t['task'].title}: status {t['status']} (no result)")
            continue
        task_lines.append(
            f"- {t['id']} {t['task'].title}: {r.answer_summary} (coverage {r.coverage_score}/10)"
            + (f" Gaps: {'; '.join(r.gaps)}" if r.gaps else "")
        )
    parts.append("## Research task summaries\n" + "\n".join(task_lines))
    f_lines = []
    for f in findings:
        srcs = []
        for ev in store.get_evidence(case_id, f.evidence_ids):
            s = sources.get(ev.source_id)
            if s:
                srcs.append(f"{s.id} {s.tier} {s.site} {(s.published or '')[:10]}".strip())
        flags = [f.status, f"{f.confidence} confidence", f.kind, f"significance {f.significance}"]
        if f.risk_flag:
            flags.append("RISK")
        f_lines.append(f"{f.id} ({', '.join(flags)}; task {f.task_id}): {f.statement}\n    sources: {'; '.join(dict.fromkeys(srcs))}"
                       + (f"\n    verifier: {f.verifier_note}" if f.verifier_note else ""))
    parts.append("## Verified findings (cite these ids only)\n" + ("\n".join(f_lines) or "(none)"))
    dps = store.list_datapoints(case_id)
    if dps:
        parts.append("## Quantitative datapoints (verified; for figure_plan data_refs)\n" + "\n".join(
            f"{d.id}: {d.metric}{' (' + d.entity + ')' if d.entity else ''} {d.period} = {d.value:g} {d.unit} "
            f"[evidence {d.evidence_id}]" for d in dps[:80]))
    if previous is not None:
        parts.append("## Previous report version\n" + previous.model_dump_json(indent=1))
    if instructions:
        parts.append("## Revision instructions from the reviewer (authoritative)\n" + instructions)
    parts.append("Write the report.")
    return "\n\n".join(parts)


def _clean_citations(report: FinalReport, allowed: set[str]) -> int:
    """Remove citations of unknown finding ids. Returns the number removed."""
    removed = 0

    def fix(text: str) -> str:
        nonlocal removed

        def repl(m: re.Match) -> str:
            nonlocal removed
            if m.group(1) in allowed:
                return m.group(0)
            removed += 1
            return ""

        return _CITE.sub(repl, text)

    report.executive_summary = fix(report.executive_summary)
    for s in report.sections:
        s.body = fix(s.body)
    for k in report.key_risks:
        k.description = fix(k.description)
        k.finding_ids = [f for f in k.finding_ids if f in allowed]
    for t in report.timeline:
        t.finding_ids = [f for f in t.finding_ids if f in allowed]
    return removed


async def run_synthesis(
    services,
    case_id: str,
    brief: ResearchBrief,
    *,
    instructions: str = "",
    previous: FinalReport | None = None,
    language: str = "English",
) -> FinalReport:
    findings = services.store.list_findings(case_id, statuses=USABLE_STATUSES)
    ctx = AgentContext.for_role(services, case_id, role="synthesizer", stage="synthesizing")
    agent = build_synthesizer_agent(services.settings, language)
    report: FinalReport = await run_agent(
        ctx, agent, _synth_input(services, case_id, brief, findings, instructions, previous),
        max_turns=services.settings.workflow.synthesizer_max_turns, enforce_budget=False,
    )
    removed = _clean_citations(report, {f.id for f in findings})
    from ..report.icons import resolve

    for s in report.sections:
        s.icon = resolve(s.icon, s.heading)
    if removed:
        ctx.emit("warning", f"removed {removed} citation(s) to unknown or unverified findings")
    return report


def cited_ids(report: FinalReport) -> list[str]:
    texts = [report.executive_summary, *(s.body for s in report.sections), *(k.description for k in report.key_risks)]
    ids: list[str] = []
    for t in texts:
        ids.extend(_CITE.findall(t))
    for k in report.key_risks:
        ids.extend(k.finding_ids)
    for t in report.timeline:
        ids.extend(t.finding_ids)
    return list(dict.fromkeys(ids))
