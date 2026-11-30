"""Stage 5b' – Editor: light report revisions.

On a reviewer revision the editor first decides whether the request is local (block edits
it makes itself, applied deterministically by :func:`~diligence.report.blocks.apply_edits`)
or affects the report as a whole (route "rewrite" -> the synthesizer). One tool-less call over
the block listing, the annotations and the verified findings.
"""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..report.blocks import report_listing
from ..schemas import AnnotationRecord, FigureRecord, FinalReport, FindingRecord, ReportEditPlan
from .context import AgentContext
from .prompts import EDITOR, build_instructions
from .runner import run_agent


def build_editor_agent(settings, language: str = "English") -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="revision_editor",
        instructions=build_instructions(EDITOR, language=language),
        model=settings.llm.model_for("editor"),
        model_settings=model_settings(settings, "editor"),
        output_type=ReportEditPlan,
    )


def editor_input(report: FinalReport, version: int, figures: list[FigureRecord], findings: list[FindingRecord],
                 feedback: str, notes: list[AnnotationRecord]) -> str:
    listing = "\n".join(f"[{block}] {text}" for block, text in report_listing(report, figures))
    parts = [
        f"## Report v{version} (overall risk: {report.overall_risk}) – blocks\n{listing}",
        "## Verified findings (cite these ids only)\n" + ("\n".join(
            f"{f.id} ({f.status}, {f.confidence} confidence{', RISK' if f.risk_flag else ''}): {f.statement}"
            for f in findings) or "(none)"),
    ]
    if notes:
        parts.append("## Reviewer annotations\n" + "\n".join(
            f"- {n.id} [{n.kind}] at {n.block}"
            + (f" (section '{n.section}')" if n.section else "")
            + (f' on "{n.quote[:300]}"' if n.quote else "") + f": {n.comment.strip()}"
            for n in notes))
    if feedback.strip():
        parts.append("## Reviewer instructions\n" + feedback.strip())
    parts.append("Decide the route and, for route=edit, return the edits.")
    return "\n\n".join(parts)


async def run_editor(services, case_id: str, report: FinalReport, version: int, *, feedback: str,
                     notes: list[AnnotationRecord], figures: list[FigureRecord],
                     findings: list[FindingRecord], language: str = "English") -> ReportEditPlan:
    ctx = AgentContext.for_role(services, case_id, role="editor", stage="synthesizing")
    agent = build_editor_agent(services.settings, language)
    return await run_agent(ctx, agent, editor_input(report, version, figures, findings, feedback, notes),
                           max_turns=2)
