"""Stage 5c – Illustrator: figures for the drafted report.

1. Deterministic standard figures from verified data (timeline, risk overview, structure,
   metric charts) – no LLM involved, always available as a fallback.
2. Illustrator agent (optional, ``report.illustrate``): reviews figures visually, fixes or adds
   charts (make_chart / sandbox matplotlib), evidence screenshots and licensed reference images,
   then selects and places figures with captions and alt text.
3. Deterministic validation of the selection (ids, files, sections, limits).
"""

from __future__ import annotations

import io
import json
from difflib import get_close_matches
from pathlib import Path

from agents import Agent

from ..llm import model_settings
from ..report import figures as F
from ..schemas import FigureSelection, FinalReport, ResearchBrief
from .context import AgentContext
from .prompts import ILLUSTRATOR, build_instructions
from .report_tools import ILLUSTRATOR_TOOLS, SANDBOX_FIGURE_TOOLS, _fig_line
from .runner import run_agent

SPECIAL_SECTIONS = ("executive_summary", "key_risks", "timeline", "appendix")
DEFAULT_CAPTIONS = {
    "timeline": "Key events in the subject's history, drawn from the cited findings.",
    "risk_overview": "Risk-flagged findings by research area and significance.",
    "ownership_structure": "Group and control relationships identified during scoping; dashed lines "
                           "are not independently verified.",
    "metric_chart": "{title} by period, from verified datapoints.",
}
SANDBOX_NOTE = """\
## Custom charts in the sandbox
`work/datapoints.json` holds all verified datapoints. Matplotlib and Graphviz are installed. Only
when make_chart cannot express a needed chart (at most {limit}): write a script with run_python that saves a PNG to
`work/figures/<name>.png` (dpi 200, ~7x4 inches, sans-serif, labelled axes with units, bars from
zero, one y-axis), then call register_sandbox_figure with the D#/F# ids it uses."""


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


def _input(services, case_id: str, version: int, report: FinalReport, standard, feedback: str) -> str:
    store = services.store
    vision = services.vision
    parts = [
        f"## Report v{version}: {report.title}\nSubject: {report.subject} · overall risk {report.overall_risk}",
        "## Section headings (valid placements)\n" + "\n".join(
            [f"- {s.heading}: {s.body[:160].strip()}…" for s in report.sections]
            + [f"- {x}" for x in SPECIAL_SECTIONS]),
        "## Key risks\n" + ("\n".join(f"- [{k.severity}] {k.title} ({', '.join(k.finding_ids)})"
                                       for k in report.key_risks) or "-"),
        f"## Timeline entries: {len(report.timeline)}",
        "## Editor's figure plan\n" + ("\n".join(
            f"- {p.kind}: {p.purpose} → section '{p.section_heading}' (data: {', '.join(p.data_refs) or '-'})"
            for p in report.figure_plan) or "(none)"),
        "## Figures already rendered (standard)\n" + ("\n".join(_fig_line(f) for f in standard) or "(none)"),
    ]
    dps = store.list_datapoints(case_id)
    parts.append("## Datapoints\n" + ("\n".join(
        f"{d.id}: {d.metric}{' (' + d.entity + ')' if d.entity else ''} {d.period} = {d.value:g} {d.unit}"
        for d in dps[:60]) or "(none)"))
    sources = {s.id: s for s in store.list_sources(case_id)}
    ev_lines = []
    for f in store.list_findings(case_id, statuses=F.USABLE):
        if not (f.risk_flag and f.significance == "high"):
            continue
        for ev in store.get_evidence(case_id, f.evidence_ids)[:2]:
            src = sources.get(ev.source_id)
            if src:
                kind = "pdf" if src.method == "pdf" else "web page"
                ev_lines.append(f"- {ev.id} for {f.id} ({f.statement[:100]}): {src.site}, {src.tier}, {kind}")
    parts.append("## Key evidence (screenshot candidates)\n" + ("\n".join(ev_lines[:12]) or "(none)"))
    parts.append("## Visual review\n" + (
        f"Available ({vision.mode} mode, model {vision.model}): use inspect_figure." if vision else
        "Not available: inspect_figure only returns deterministic checks; reference images limited to logos."))
    if feedback:
        parts.append("## Reviewer feedback on figures (authoritative)\n" + feedback)
    parts.append("Review, improve and select the figures now.")
    return "\n\n".join(parts)


def _match_section(name: str, report: FinalReport) -> str | None:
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
        section = _match_section(place.section_heading, report) or F.default_section(fig.kind, report)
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


async def run_illustration(services, case_id: str, version: int, report: FinalReport,
                           brief: ResearchBrief | None, *, feedback: str = "") -> dict:
    store = services.store
    ctx = AgentContext.for_role(services, case_id, role="illustrator", stage="illustrating")
    ctx.report_version = version
    ctx.scratch.update(report=report, subject=report.subject)
    store.delete_figures(case_id, version)
    standard = await F.standard_figures(services, case_id, version, report, brief,
                                        emit=lambda k, m: ctx.emit(k, m))
    ctx.emit("stage", f"{len(standard)} standard figure(s) rendered")
    selection: FigureSelection | None = None
    if services.settings.report.illustrate:
        case_dir = services.settings.case_dir(case_id)
        async with services.sandbox.open(
            workspace_dir=case_dir / "workspaces" / f"illustrator-v{version}",
            library_dir=case_dir / "library", on_warning=lambda m: ctx.emit("warning", m),
        ) as sandbox:
            if sandbox is not None:
                ctx.sandbox = sandbox
                data = json.dumps([d.model_dump() for d in store.list_datapoints(case_id)], indent=1)
                try:
                    await sandbox.session.write(Path("work/datapoints.json"), io.BytesIO(data.encode()))
                except Exception as exc:
                    ctx.emit("warning", f"could not seed sandbox datapoints: {exc}")
            agent = build_illustrator_agent(services, sandbox)
            try:
                selection = await run_agent(
                    ctx, agent, _input(services, case_id, version, report, standard, feedback),
                    max_turns=services.settings.workflow.illustrator_max_turns, enforce_budget=False,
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
    return stats
