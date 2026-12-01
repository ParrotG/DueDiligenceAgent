"""Illustrator: figures for the report, run as a sub-agent of the report writer.

The writer calls ``make_figures`` with figure requests (kind, purpose, section, references);
this module then

1. renders deterministic standard figures (timeline, scoping structure) as a fallback;
2. runs the illustrator agent (optional, ``report.illustrate``): charts from reference data
   (values checked against the references), visual review, evidence screenshots and licensed
   reference images, then a selection with placement, captions and alt text;
3. validates the selection (ids, files, sections, limits).

``run_illustration`` is also used directly for figure-only revisions of a report version.
"""

from __future__ import annotations

import io
import json
from difflib import get_close_matches
from pathlib import Path

from agents import Agent

from .. import references as R
from ..llm import model_settings
from ..report import figures as F
from ..schemas import CaseScope, FigureRequest, FigureSelection, FinalReport
from .context import AgentContext
from .prompts import ILLUSTRATOR, build_instructions
from .report_tools import ILLUSTRATOR_TOOLS, SANDBOX_FIGURE_TOOLS, _fig_line
from .runner import run_agent

SPECIAL_SECTIONS = ("executive_summary", "key_risks", "timeline", "appendix")
DEFAULT_CAPTIONS = {
    "timeline": "Key events in the subject's history, from the cited references.",
    "ownership_structure": "Group and control relationships identified during scoping; dashed lines "
                           "are not independently verified.",
}
SANDBOX_NOTE = """\
## Custom charts in the sandbox
`work/references.json` holds the references with their excerpts. Matplotlib and Graphviz are
installed. Only when make_chart cannot express a needed chart (at most {limit}): write a script with
run_python that saves a PNG to `work/figures/<name>.png` (dpi 200, ~7x4 inches, sans-serif, labelled
axes with units, bars from zero, one y-axis), then call register_sandbox_figure with the reference
numbers it uses."""


def build_illustrator_agent(services, sandbox=None) -> Agent[AgentContext]:
    s = services.settings
    r = s.report
    kwargs = dict(
        name="illustrator",
        instructions=build_instructions(ILLUSTRATOR, screenshots=r.evidence_screenshots,
                                        images=r.reference_images, max_figures=r.max_figures,
                                        max_turns=s.workflow.illustrator_max_turns,
                                        extra=SANDBOX_NOTE.format(limit=r.max_custom_charts) if sandbox is not None else ""),
        model=s.llm.model_for("illustrator"),
        model_settings=model_settings(s, "illustrator"),
        tools=list(ILLUSTRATOR_TOOLS) + (list(SANDBOX_FIGURE_TOOLS) if sandbox is not None else []),
        output_type=FigureSelection,
    )
    if sandbox is not None:
        return services.sandbox.build_agent(library_dir=sandbox.library_dir, **kwargs)
    return Agent[AgentContext](**kwargs)


def _input(services, case_id: str, version: int, report: FinalReport, requests: list[FigureRequest],
           standard, feedback: str, previous: list) -> str:
    vision = services.vision
    parts = [
        f"## Report v{version}: {report.title}\nSubject: {report.subject}",
        "## Section headings (valid placements)\n" + "\n".join(
            [f"- {s.heading}" + (f": {s.body[:160].strip()}…" if s.body.strip() else "") for s in report.sections]
            + [f"- {x}" for x in SPECIAL_SECTIONS]),
        "## Figure requests from the report writer\n" + ("\n".join(
            f"- {q.kind}: {q.purpose} → section '{q.section_heading}' (references: "
            f"{''.join(f'[{n}]' for n in q.refs) or '-'})" for q in requests) or "(none)"),
        "## Figures already rendered (standard)\n" + ("\n".join(_fig_line(f) for f in standard) or "(none)"),
    ]
    nums = list(dict.fromkeys(n for q in requests for n in q.refs))
    if nums:
        parts.append("## Referenced excerpts\n" + R.digest(services, case_id, nums, excerpt_chars=500,
                                                            max_excerpts=4, assessment_chars=160))
    if report.timeline:
        parts.append("## Report timeline\n" + "\n".join(
            f"- {t.date}: {t.event} {''.join(f'[{n}]' for n in t.refs)}" for t in report.timeline))
    if previous:
        parts.append("## Figures of the current version (being revised)\n" + "\n".join(
            f"- {f.id} [{f.kind}] '{f.title}' in {f.section}: {f.caption}" for f in previous))
    parts.append("## Visual review\n" + (
        f"Available ({vision.mode} mode, model {vision.model}): use inspect_figure." if vision else
        "Not available: inspect_figure only returns deterministic checks; reference images limited to logos."))
    if feedback:
        parts.append("## Reviewer feedback on figures (authoritative)\n" + feedback)
    parts.append("Create, review and select the figures now.")
    return "\n\n".join(parts)


def match_section(name: str, report: FinalReport) -> str | None:
    key = (name or "").strip().lower()
    if key in SPECIAL_SECTIONS:
        return key
    headings = {s.heading.lower(): s.heading for s in report.sections}
    if key in headings:
        return headings[key]
    close = get_close_matches(key, list(headings), n=1, cutoff=0.6)
    return headings[close[0]] if close else None


def apply_selection(services, case_id: str, version: int, report: FinalReport,
                    selection: FigureSelection | None) -> list:
    store = services.store
    limit = services.settings.report.max_figures
    figs = {f.id: f for f in store.list_figures(case_id, report_version=version)}
    case_dir = services.settings.case_dir(case_id)
    chosen = []
    for place in (selection.figures if selection else []):
        fig = figs.get(place.figure_id.strip())
        if fig is None or fig.id in {c.id for c in chosen} or not (case_dir / fig.path).is_file():
            continue
        if fig.kind == "reference_image" and fig.asset_id:
            asset = store.get_asset(case_id, fig.asset_id)
            if asset is None or asset.status != "approved":
                continue
        section = match_section(place.section_heading, report) or F.default_section(fig.kind, report)
        chosen.append(fig.model_copy(update={
            "section": section, "caption": place.caption.strip() or fig.title,
            "alt_text": place.alt_text.strip() or fig.title,
        }))
        if len(chosen) >= limit:
            break
    if not chosen:  # fallback: standard figures with default placement
        for fig in figs.values():
            if fig.created_by == "standard" and len(chosen) < limit:
                cap = DEFAULT_CAPTIONS.get(fig.kind, "{title}").format(title=fig.title)
                chosen.append(fig.model_copy(update={
                    "section": fig.section or F.default_section(fig.kind, report),
                    "caption": cap, "alt_text": f"{fig.title}. {cap}",
                }))
    chosen_ids = {c.id for c in chosen}
    for i, fig in enumerate(chosen):
        store.save_figure(fig.model_copy(update={"status": "selected", "order": i}))
    for fid, fig in figs.items():
        if fid not in chosen_ids:
            store.save_figure(fig.model_copy(update={"status": "rejected"}))
    return store.list_figures(case_id, report_version=version, statuses=["selected"])


def place_figures(services, case_id: str, version: int, report: FinalReport) -> list:
    """After the final report text exists: re-match figure sections to its headings; fall back to
    default placements for headings that changed."""
    store = services.store
    out = []
    for fig in store.list_figures(case_id, report_version=version, statuses=["selected"]):
        section = match_section(fig.section, report) or F.default_section(fig.kind, report)
        if section != fig.section:
            fig = store.update_figure(case_id, fig.id, section=section) or fig
        out.append(fig)
    return out


async def run_illustration(services, case_id: str, version: int, report: FinalReport, scope: CaseScope | None,
                           *, requests: list[FigureRequest] | None = None, feedback: str = "") -> dict:
    store = services.store
    ctx = AgentContext.for_role(services, case_id, role="illustrator", stage="illustrating")
    ctx.report_version = version
    ctx.scratch.update(report=report, subject=report.subject)
    previous = store.list_figures(case_id, report_version=version, statuses=["selected"]) if feedback else []
    store.delete_figures(case_id, version)
    standard = await F.standard_figures(services, case_id, version, report, scope,
                                        emit=lambda k, m: ctx.emit(k, m))
    ctx.emit("stage", f"{len(standard)} standard figure(s) rendered")
    selection: FigureSelection | None = None
    if services.settings.report.illustrate and (requests or feedback or previous):
        case_dir = services.settings.case_dir(case_id)
        async with services.sandbox.open(
            workspace_dir=case_dir / "workspaces" / f"illustrator-v{version}",
            library_dir=case_dir / "library", on_warning=lambda m: ctx.emit("warning", m),
        ) as sandbox:
            if sandbox is not None:
                ctx.sandbox = sandbox
                refs = [r.model_dump() for r in store.list_references(case_id)]
                try:
                    await sandbox.session.write(Path("work/references.json"),
                                                io.BytesIO(json.dumps(refs, indent=1, ensure_ascii=False).encode()))
                except Exception as exc:
                    ctx.emit("warning", f"could not seed sandbox references: {exc}")
            agent = build_illustrator_agent(services, sandbox)
            try:
                selection = await run_agent(
                    ctx, agent, _input(services, case_id, version, report, requests or [], standard, feedback,
                                       previous),
                    max_turns=services.settings.workflow.illustrator_max_turns,
                    sandbox_config=sandbox.run_config() if sandbox is not None else None,
                    salvage_turns=0,
                )
            except Exception as exc:
                ctx.emit("error", f"illustrator failed, using standard figures: {type(exc).__name__}: {exc}")
    selected = apply_selection(services, case_id, version, report, selection)
    stats = {"standard": len(standard),
             "created": len(store.list_figures(case_id, report_version=version)),
             "selected": len(selected)}
    ctx.emit("figures", f"figures for v{version}: {stats}", stats)
    return {"stats": stats, "figures": selected}
