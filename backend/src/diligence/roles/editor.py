"""Stage 5b' – Editor: light report revisions and render fixes.

On a reviewer revision the editor first decides whether the request is local (block edits
it makes itself, applied deterministically by :func:`~diligence.report.blocks.apply_edits`)
or affects the report as a whole (route "rewrite" -> the synthesizer).

The editor works on the report as it is rendered, not only on its Markdown: the block listing
says how each block renders (paragraph, list item, table with its size), the render check
(:func:`~diligence.report.blocks.lint_report`) lists text that would show up as raw Markdown or
broken tables, and the vision layout review of the published PDF is passed on. After its edits
are applied the result is checked again and returned to it (:func:`fix_rendering`) until the
check passes or ``render_fix_rounds`` is used up.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agents import Agent

from .. import references as R
from ..llm import model_settings
from ..report.blocks import apply_edits, lint_report, parse_markdown, report_listing, table_rows
from ..report.citations import clean_citations, report_citations
from ..schemas import AnnotationRecord, BlockEdit, FigureRecord, FinalReport, ReportEditPlan
from .context import AgentContext
from .memory_tools import note_lesson
from .examples import examples_for
from .prompts import EDITOR, build_instructions
from .runner import run_agent


def build_editor_agent(settings, language: str = "English", *, learn: bool = False) -> Agent[AgentContext]:
    """``learn``: give the editor ``note_lesson`` (revisions requested by the user; not render fixes)."""
    return Agent[AgentContext](
        name="revision_editor",
        instructions=build_instructions(EDITOR, extra=examples_for("editor", settings), language=language),
        model=settings.llm.model_for("editor"),
        model_settings=model_settings(settings, "editor"),
        tools=[note_lesson] if learn else [],
        output_type=ReportEditPlan,
    )


def _render_kinds(report: FinalReport) -> dict[str, str]:
    """How the Markdown blocks render: block id -> "table (3 rows x 4 columns)" / "list item" ..."""
    out: dict[str, str] = {}
    fields = [("exec", report.executive_summary)] + [(f"s{i}", s.body) for i, s in enumerate(report.sections, 1)]
    for prefix, text in fields:
        for b in parse_markdown(text):
            for u in b.units:
                if b.kind == "table":
                    header, rows = table_rows(u.text)
                    out[f"{prefix}.p{u.n}"] = f"table, {len(rows)} rows x {len(header)} columns"
                elif b.kind == "list":
                    out[f"{prefix}.p{u.n}"] = "list item"
    return out


def block_listing(report: FinalReport, figures: list[FigureRecord]) -> str:
    kinds = _render_kinds(report)
    rows = []
    for block, text in report_listing(report, figures):
        kind = kinds.get(block)
        rows.append(f"[{block}]" + (f" ({kind})" if kind else "") + ("\n" if "\n" in text else " ") + text)
    return "\n".join(rows)


def render_check_block(problems: list[tuple[str, str]], layout: list[dict] | None = None) -> str:
    lines = [f"- {block}: {msg}" for block, msg in problems]
    for note in layout or []:
        if note.get("verdict") not in (None, "pass"):
            lines.append(f"- PDF page {note.get('page')}: {note.get('notes', '').strip()[:400]}")
    return "\n".join(lines)


def editor_input(services, case_id: str, report: FinalReport, version: int, figures: list[FigureRecord],
                 feedback: str, notes: list[AnnotationRecord], layout: list[dict] | None = None) -> str:
    store = services.store
    cited = report_citations(report, figures)
    sources = {s.id: s for s in store.list_sources(case_id)}
    refs = store.list_references(case_id)
    lines = [R.ref_digest(r, sources.get(r.source_id), excerpt_chars=260, max_excerpts=2, assessment_chars=160)
             if r.n in cited else R.ref_header(r, sources.get(r.source_id)) for r in refs]
    parts = [
        f"## Report v{version} (overall risk: {report.overall_risk}) – blocks as rendered\n"
        + block_listing(report, figures),
        "## References (cite these numbers only; excerpts shown for the ones the report cites; "
        "read_reference is not available here)\n" + ("\n".join(lines) or "(none)"),
    ]
    if check := render_check_block(lint_report(report), layout):
        parts.append("## Render check of this version (problems a reader sees; fix them with route=edit "
                     "when the reviewer asks for formatting fixes or they are in blocks you edit)\n" + check)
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


def fix_input(report: FinalReport, figures: list[FigureRecord], problems: list[tuple[str, str]],
              edit_problems: list[str]) -> str:
    parts = [
        "## Render check after your edits\nThe edited report was rendered and checked. Fix these problems "
        "with route=edit (replace the affected blocks with corrected Markdown); change nothing else. A "
        "table must be its own block: header row, delimiter row (| --- | --- |), one row per line, the "
        "same number of cells in every row.\n" + render_check_block(problems),
    ]
    if edit_problems:
        parts.append("## Edits that could not be applied\n" + "\n".join(f"- {p}" for p in edit_problems))
    parts.append("## Blocks as rendered now\n" + block_listing(report, figures))
    parts.append("Return route=edit with the fixes (edits=[] if nothing can be fixed); summary: what you fixed.")
    return "\n\n".join(parts)


async def run_editor(services, case_id: str, report: FinalReport, version: int, *, feedback: str,
                     notes: list[AnnotationRecord], figures: list[FigureRecord], language: str = "English",
                     layout: list[dict] | None = None) -> ReportEditPlan:
    ctx = AgentContext.for_role(services, case_id, role="editor", stage="synthesizing")
    agent = build_editor_agent(services.settings, language, learn=True)
    return await run_agent(ctx, agent, editor_input(services, case_id, report, version, figures, feedback, notes,
                                                    layout), max_turns=4)


@dataclass
class RenderFix:
    report: FinalReport
    captions: dict[str, str] = field(default_factory=dict)
    dropped_figures: set[str] = field(default_factory=set)
    applied: list[BlockEdit] = field(default_factory=list)
    remaining: list[tuple[str, str]] = field(default_factory=list)   # render problems left
    rounds: int = 0


async def fix_rendering(services, case_id: str, report: FinalReport, figures: list[FigureRecord], *,
                        language: str = "English", edit_problems: list[str] | None = None,
                        emit=None) -> RenderFix:
    """Render-check ``report`` and let the editor fix what the check finds (see module doc)."""
    out = RenderFix(report)
    problems = lint_report(report)
    rounds = services.settings.workflow.render_fix_rounds
    pending_edit_problems = list(edit_problems or [])
    allowed = services.store.reference_numbers(case_id)
    while problems and out.rounds < rounds:
        out.rounds += 1
        if emit:
            emit("render_check", f"render check: {len(problems)} problem(s); editor fixing (round {out.rounds})")
        ctx = AgentContext.for_role(services, case_id, role="editor", stage="synthesizing")
        agent = build_editor_agent(services.settings, language)
        try:
            plan = await run_agent(ctx, agent, fix_input(out.report, figures, problems, pending_edit_problems),
                                   max_turns=2)
        except Exception as exc:  # noqa: BLE001 - the report is kept as it is
            if emit:
                emit("warning", f"render fix failed: {type(exc).__name__}: {exc}")
            break
        if not plan.edits:
            break
        res = apply_edits(out.report, plan.edits, figures, allowed)
        if not res.applied:
            pending_edit_problems = res.problems
            continue
        clean_citations(res.report, allowed)
        out.report = res.report
        out.captions.update(res.captions)
        out.dropped_figures |= res.dropped_figures
        out.applied += res.applied
        pending_edit_problems = res.problems
        problems = lint_report(out.report)
    out.remaining = problems
    if problems and emit:
        emit("warning", "render check: " + "; ".join(f"{b}: {m}" for b, m in problems)[:600])
    return out
