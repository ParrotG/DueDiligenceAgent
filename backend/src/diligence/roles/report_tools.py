"""Tools of the illustrator agent: charts from verified data, visual review, evidence
screenshots and licence-checked reference images.

Visual review (``inspect_figure``) uses the configured vision service:
* ``tool`` mode -> a separate multimodal request returns a textual review;
* ``native`` mode -> the image itself is returned to the agent's own model;
* no vision     -> deterministic lint only.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

from agents import RunContextWrapper, function_tool
from agents.tool import ToolOutputImage, ToolOutputText

from ..report import charts
from ..report import figures as F
from ..report import images as I
from ..vision import VisionError, mentions_people, parse_verdict
from .context import AgentContext

MAX_REVIEWS_PER_FIGURE = 3

FIGURE_REVIEW = """\
Review this figure for a printed due-diligence report (A4, ~16 cm wide).
Intended content: {desc}
Check: (1) all text legible, nothing overlapping, clipped or cut off; (2) title, axis labels and
units present and sensible; (3) the drawn values/labels match the intended content; (4) nothing
misleading (truncated bar axis, two y-axes, distorted proportions); (5) uncluttered and readable
in greyscale print.{focus}
Reply exactly as:
VERDICT: pass | revise
ISSUES: bullet list of concrete problems with fixes (or "none")"""

IMAGE_VETTING = """\
This image is a candidate illustration for a due-diligence report on "{subject}".
Candidate: {title}. {description}
Answer:
VERDICT: suitable | unsuitable   (suitable = clearly relates to the subject, e.g. its logo, plant,
                                  headquarters or product, and is of usable quality)
PEOPLE: yes | no                  (are identifiable people shown?)
NOTES: one or two sentences (what it shows; watermarks; quality; any text in it)"""


def _fig_desc(fig) -> str:
    spec = json.dumps(fig.spec, ensure_ascii=False)[:1500]
    return f"{fig.kind} titled '{fig.title}'. Data: {spec}" + (f" Lint: {fig.review}" if fig.review else "")


def _fig_line(fig) -> str:
    data = ", ".join(fig.datapoint_ids or fig.finding_ids)[:80]
    return (f"{fig.id} [{fig.kind}] '{fig.title}' {fig.width}x{fig.height}px status={fig.status}"
            + (f" section={fig.section}" if fig.section else "") + (f" data={data}" if data else "")
            + (f"\n    notes: {fig.review[:300]}" if fig.review else ""))


@function_tool
async def list_figures(ctx: RunContextWrapper[AgentContext]) -> str:
    """List figures created so far for this report version (ids, kinds, data, review notes)."""
    c = ctx.context
    figs = c.services.store.list_figures(c.case_id, report_version=c.report_version)
    return "\n".join(_fig_line(f) for f in figs) if figs else "No figures yet."


@function_tool
async def list_datapoints(ctx: RunContextWrapper[AgentContext], metric_filter: str = "") -> str:
    """List verified quantitative datapoints (D#) recorded by researchers.

    Args:
        metric_filter: Optional case-insensitive substring of the metric name.
    """
    c = ctx.context
    dps = [d for d in c.services.store.list_datapoints(c.case_id)
           if metric_filter.lower() in d.metric.lower()]
    if not dps:
        return "No datapoints recorded" + (f" matching {metric_filter!r}." if metric_filter else ".")
    return "\n".join(f"{d.id}: {d.metric}{' (' + d.entity + ')' if d.entity else ''} | {d.period} | "
                     f"{d.value:g} {d.unit} | evidence {d.evidence_id}" for d in dps)


@function_tool
async def make_chart(ctx: RunContextWrapper[AgentContext], kind: str, title: str, spec_json: str) -> str:
    """Render a chart from verified case data with the house style. Returns a new figure id (G#).

    Args:
        kind: One of "timeline", "metric_chart", "ownership_structure", "risk_overview".
        title: Short chart title (sentence case, include the period/unit context if useful).
        spec_json: JSON object, depending on kind:
            timeline: {"events": [{"date": "2019-05", "label": "...", "finding_ids": ["F3"]}]}
                      ({} = use the report timeline)
            metric_chart: {"datapoint_ids": ["D1", "D2", ...], "chart": "bar" | "line"}
                          (one unit only; series are grouped by metric; bars start at zero)
            ownership_structure: {"nodes": [{"id": "a", "label": "Name", "kind": "subject|parent|
                      shareholder|subsidiary|affiliate|person"}], "edges": [{"from": "a", "to": "b",
                      "label": "51%", "finding_ids": ["F2"]}]}  (edges without findings are dashed)
            risk_overview: {} (counts of risk-flagged findings by area and significance)
    """
    c = ctx.context
    try:
        spec = json.loads(spec_json or "{}")
        if not isinstance(spec, dict):
            raise ValueError("spec_json must be a JSON object")
    except ValueError as exc:
        return f"Invalid spec_json: {exc}"
    v, svc, by = c.report_version, c.services, c.agent_label
    try:
        if kind == "timeline":
            events = spec.get("events") or F.report_timeline_events(c.scratch["report"])
            fig = await F.timeline_figure(svc, c.case_id, v, events, title=title, created_by=by)
        elif kind == "metric_chart":
            fig = await F.metric_figure(svc, c.case_id, v, list(spec.get("datapoint_ids") or []), title=title,
                                        chart=spec.get("chart", "bar"), created_by=by)
        elif kind == "ownership_structure":
            fig = await F.structure_figure(svc, c.case_id, v, list(spec.get("nodes") or []),
                                           list(spec.get("edges") or []), title=title, created_by=by)
        elif kind == "risk_overview":
            fig = await F.risk_figure(svc, c.case_id, v, title=title, created_by=by)
        else:
            return f"Unknown kind {kind!r}."
    except charts.ChartUnavailable as exc:
        return f"Cannot render {kind}: {exc}."
    except (charts.ChartError, KeyError, TypeError, ValueError) as exc:
        return f"Chart rejected: {exc}"
    c.emit("figure", f"created {fig.id} ({kind}) '{title}'", {"figure_id": fig.id})
    return f"Created {_fig_line(fig)}\nNext: inspect_figure('{fig.id}')."


@function_tool
async def inspect_figure(ctx: RunContextWrapper[AgentContext], figure_id: str, focus: str = ""):
    """Look at a figure (chart, screenshot or image) and get a visual quality review.

    Args:
        figure_id: G# id.
        focus: Optional specific concern to check (e.g. "are the x labels readable?").
    """
    c = ctx.context
    fig = c.services.store.get_figure(c.case_id, figure_id.strip())
    if fig is None:
        return f"Unknown figure {figure_id}."
    reviews = c.scratch.setdefault("reviews", {})
    reviews[fig.id] = reviews.get(fig.id, 0) + 1
    if reviews[fig.id] > MAX_REVIEWS_PER_FIGURE:
        return f"{fig.id} was already reviewed {MAX_REVIEWS_PER_FIGURE} times; decide now."
    path = c.services.settings.case_dir(c.case_id) / fig.path
    vision = c.services.vision
    lint = f"Deterministic checks: {fig.width}x{fig.height}px; " + (fig.review or "no warnings")
    if vision is None:
        return f"{fig.id}: visual review unavailable (no vision model configured). {lint}"
    prompt = FIGURE_REVIEW.format(desc=_fig_desc(fig), focus=f"\nAlso check: {focus}" if focus else "")
    if vision.mode == "native":
        img = vision.prepare(path)
        return [ToolOutputText(text=f"{fig.id} attached. {lint}\n{prompt}"),
                ToolOutputImage(image_url=img.data_url, detail=c.services.settings.llm.vision.detail)]
    try:
        text = await vision.ask([path], prompt, case_id=c.case_id, purpose=f"review {fig.id}")
    except VisionError as exc:
        return f"{fig.id}: visual review failed ({exc}). {lint}"
    verdict = parse_verdict(text) or "unknown"
    c.services.store.update_figure(c.case_id, fig.id, review=f"vision {verdict}: {text[:600]}")
    c.emit("figure_review", f"{fig.id} vision verdict: {verdict}")
    return f"{fig.id} visual review:\n{text}\n{lint}"


@function_tool
async def capture_screenshot(ctx: RunContextWrapper[AgentContext], evidence_id: str, title: str) -> str:
    """Show a key evidence quote visually: a screenshot of the live source page with the quote
    highlighted, or (if the page is a PDF, has changed or cannot be captured) an evidence card
    rendered from the archived source text with the quote highlighted.

    Args:
        evidence_id: E# id (prefer evidence behind high-severity findings from official/major media).
        title: Short figure title, e.g. "Regulator's statement on the 2020 investigation".
    """
    c = ctx.context
    limit = c.services.settings.report.evidence_screenshots
    used = c.scratch.get("screenshots", 0)
    if used >= limit:
        return f"Evidence figure limit reached ({limit})."
    eid = evidence_id.strip()
    if not c.services.store.get_evidence(c.case_id, [eid]):
        return f"Unknown evidence id {eid}."
    c.scratch["screenshots"] = used + 1
    fids = [f.id for f in c.services.store.list_findings(c.case_id, statuses=F.USABLE) if eid in f.evidence_ids]
    case_dir = c.services.settings.case_dir(c.case_id)
    reason = ""
    try:
        asset, found = await I.capture_evidence_screenshot(c.services, c.case_id, eid)
        if found:
            fig = F.save_figure_png(
                c.services, c.case_id, c.report_version, (case_dir / asset.path).read_bytes(),
                kind="evidence_screenshot", title=title, asset_id=asset.id, finding_ids=fids,
                source_ids=[asset.source_id], origin="external", created_by=c.agent_label,
            )
            return f"Created {fig.id}: live-page screenshot with the quote highlighted ({asset.id}). Inspect it."
        asset.status, asset.review = "rejected", "quote not located on the live page"
        c.services.store.save_asset(asset)
        reason = "the quote was not found on the live page"
    except Exception as exc:
        reason = f"live capture unavailable ({type(exc).__name__}: {str(exc)[:120]})"
    try:
        png, sid = await asyncio.to_thread(I.evidence_excerpt_png, c.services, c.case_id, eid)
    except Exception as exc:
        return f"Evidence figure failed: {reason}; excerpt card failed: {exc}"
    fig = F.save_figure_png(
        c.services, c.case_id, c.report_version, png, kind="evidence_excerpt", title=title,
        finding_ids=fids, source_ids=[sid], origin="generated", created_by=c.agent_label,
        spec={"evidence_id": eid}, review=f"excerpt card from the archived text ({reason})",
    )
    return f"Created {fig.id}: evidence card from the archived source text ({reason}). Inspect it."


@function_tool
async def find_reference_images(ctx: RunContextWrapper[AgentContext], query: str) -> str:
    """Search Wikimedia Commons for openly licensed reference images (logo, facility, product).

    Args:
        query: e.g. "Hyflux logo" or "Tuaspring desalination plant".
    """
    c = ctx.context
    try:
        cands = await I.search_commons(c.services, query, limit=8)
    except Exception as exc:
        return f"Image search failed: {type(exc).__name__}: {exc}"
    pool = c.scratch.setdefault("candidates", {})
    lines = [f"Wikimedia Commons results for {query!r} (only 'allowed' ones can be added):"]
    for cand in cands:
        key = f"W{len(pool) + 1}"
        cand.key = key
        pool[key] = cand
        status = "allowed" if cand.allowed else f"NOT allowed ({cand.reason})"
        lines.append(f"{key}: {cand.title} | {cand.width}x{cand.height} | {cand.license or '?'} | {status}"
                     + (f"\n    {cand.description[:160]}" if cand.description else ""))
    return "\n".join(lines) if cands else f"No Commons files for {query!r}."


@function_tool
async def add_reference_image(ctx: RunContextWrapper[AgentContext], candidate: str, title: str) -> str:
    """Download an allowed Commons candidate, vet it visually and create a figure (G#).

    Args:
        candidate: Candidate key from find_reference_images, e.g. "W2".
        title: Short figure title.
    """
    c = ctx.context
    settings = c.services.settings.report
    used = c.scratch.get("reference_images", 0)
    if used >= settings.reference_images:
        return f"Reference image limit reached ({settings.reference_images})."
    cand = c.scratch.get("candidates", {}).get(candidate.strip())
    if cand is None:
        return f"Unknown candidate {candidate}. Run find_reference_images first."
    if not cand.allowed:
        return f"{candidate} cannot be used: {cand.reason}."
    vision = c.services.vision
    if vision is None and "logo" not in cand.title.lower():
        return "Without a vision model only logos can be added (people/relevance cannot be checked)."
    try:
        asset = await I.import_commons_image(c.services, c.case_id, cand)
    except Exception as exc:
        return f"Download failed: {type(exc).__name__}: {exc}"
    note = "accepted (logo, no visual vetting available)"
    if vision is not None:
        subject = c.scratch.get("subject", "")
        try:
            text = await vision.ask([c.services.settings.case_dir(c.case_id) / asset.path],
                                    IMAGE_VETTING.format(subject=subject, title=cand.title,
                                                         description=cand.description[:300]),
                                    case_id=c.case_id, purpose=f"vet {asset.id}")
        except VisionError as exc:
            return f"Visual vetting failed ({exc}); image not added."
        verdict, people = parse_verdict(text), mentions_people(text)
        if people and not settings.allow_people_images:
            asset.status, asset.review = "rejected", text[:500]
            c.services.store.save_asset(asset)
            return f"Rejected {asset.id}: shows identifiable people (policy). {text[:300]}"
        if verdict != "suitable":
            asset.status, asset.review = "rejected", text[:500]
            c.services.store.save_asset(asset)
            return f"Rejected {asset.id}: {text[:400]}"
        note = text[:500]
    asset.status, asset.review = "approved", note
    c.services.store.save_asset(asset)
    c.scratch["reference_images"] = used + 1
    fig = F.save_figure_png(
        c.services, c.case_id, c.report_version,
        _as_png(c.services.settings.case_dir(c.case_id) / asset.path),
        kind="reference_image", title=title, asset_id=asset.id, origin="external", created_by=c.agent_label,
        review=f"vetting: {note[:300]}",
    )
    return f"Created {fig.id} from {asset.id} ({asset.license}). {note[:300]}"


def _as_png(path: Path) -> bytes:
    from PIL import Image

    with Image.open(path) as im:
        buf = io.BytesIO()
        im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB").save(buf, format="PNG")
        return buf.getvalue()


@function_tool
async def register_sandbox_figure(ctx: RunContextWrapper[AgentContext], path: str, title: str,
                                  datapoint_ids: list[str], finding_ids: list[str]) -> str:
    """Register a PNG chart you produced in the sandbox (e.g. work/figures/x.png) as a figure.

    Only for charts the standard make_chart kinds cannot express. The chart must be drawn from the
    listed datapoints/findings only.

    Args:
        path: Workspace path of the PNG file.
        title: Figure title.
        datapoint_ids: D# ids the chart is drawn from.
        finding_ids: F# ids the chart is drawn from.
    """
    c = ctx.context
    if c.sandbox is None:
        return "No sandbox in this run."
    limit = c.services.settings.report.max_custom_charts
    if c.scratch.get("custom", 0) >= limit:
        return f"Custom chart limit reached ({limit}); select among the existing figures."
    store = c.services.store
    dps = {d.id for d in store.list_datapoints(c.case_id)}
    fs = {f.id for f in store.list_findings(c.case_id, statuses=F.USABLE)}
    d_ok = [d for d in datapoint_ids if d in dps]
    f_ok = [f for f in finding_ids if f in fs]
    if not d_ok and not f_ok:
        return "Rejected: cite at least one valid D# or F# the chart is based on."
    try:
        data = (await c.sandbox.session.read(Path(path))).read()
        png, _, _, _ = I.normalise_image(data)
        png = _as_png_bytes(png)
    except Exception as exc:
        return f"Could not read a valid image at {path}: {type(exc).__name__}: {exc}"
    c.scratch["custom"] = c.scratch.get("custom", 0) + 1
    fig = F.save_figure_png(c.services, c.case_id, c.report_version, png, kind="custom", title=title,
                            datapoint_ids=d_ok, finding_ids=f_ok, origin="sandbox", created_by=c.agent_label,
                            spec={"sandbox_path": path})
    return f"Created {_fig_line(fig)}\nNext: inspect_figure('{fig.id}')."


def _as_png_bytes(data: bytes) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


ILLUSTRATOR_TOOLS = [
    list_figures, list_datapoints, make_chart, inspect_figure, capture_screenshot,
    find_reference_images, add_reference_image,
]
SANDBOX_FIGURE_TOOLS = [register_sandbox_figure]
