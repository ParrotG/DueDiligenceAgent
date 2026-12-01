"""Stage 5b' – Editor: light report revisions.

On a reviewer revision the editor first decides whether the request is local (block edits
it makes itself, applied deterministically by :func:`~diligence.report.blocks.apply_edits`)
or affects the report as a whole (route "rewrite" -> the synthesizer). One tool-less call over
the block listing, the annotations and the references.
"""

from __future__ import annotations

from agents import Agent

from .. import references as R
from ..llm import model_settings
from ..report.blocks import report_listing
from ..report.citations import report_citations
from ..schemas import AnnotationRecord, FigureRecord, FinalReport, ReportEditPlan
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


def editor_input(services, case_id: str, report: FinalReport, version: int, figures: list[FigureRecord],
                 feedback: str, notes: list[AnnotationRecord]) -> str:
    listing = "\n".join(f"[{block}] {text}" for block, text in report_listing(report, figures))
    store = services.store
    cited = report_citations(report, figures)
    sources = {s.id: s for s in store.list_sources(case_id)}
    refs = store.list_references(case_id)
    lines = [R.ref_digest(r, sources.get(r.source_id), excerpt_chars=260, max_excerpts=2, assessment_chars=160)
             if r.n in cited else R.ref_header(r, sources.get(r.source_id)) for r in refs]
    parts = [
        f"## Report v{version} (overall risk: {report.overall_risk}) – blocks\n{listing}",
        "## References (cite these numbers only; excerpts shown for the ones the report cites; "
        "read_reference is not available here)\n" + ("\n".join(lines) or "(none)"),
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
                     language: str = "English") -> ReportEditPlan:
    ctx = AgentContext.for_role(services, case_id, role="editor", stage="synthesizing")
    agent = build_editor_agent(services.settings, language)
    return await run_agent(ctx, agent, editor_input(services, case_id, report, version, figures, feedback, notes),
                           max_turns=2)
