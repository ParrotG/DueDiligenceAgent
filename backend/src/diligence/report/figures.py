"""Figure creation from verified case data (shared by the illustrator tools and the fallback).

Each function renders a chart from records that are already traced to evidence and stores it
as a :class:`~diligence.schemas.FigureRecord` (G#) under ``figures/v<report>/``.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path

from ..schemas import FigureRecord, FinalReport, ResearchBrief
from . import charts

USABLE = ("supported", "partial")


def figures_dir(services, case_id: str, version: int) -> Path:
    return services.settings.case_dir(case_id) / "figures" / f"v{version}"


def save_figure_png(services, case_id: str, version: int, png: bytes, **fields) -> FigureRecord:
    from PIL import Image
    import io

    fig_id = services.store.next_id(case_id, "G")
    rel = f"figures/v{version}/{fig_id}.png"
    path = services.settings.case_dir(case_id) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    with Image.open(io.BytesIO(png)) as im:
        w, h = im.size
    rec = FigureRecord(id=fig_id, case_id=case_id, path=rel, width=w, height=h, report_version=version, **fields)
    services.store.save_figure(rec)
    return rec


async def _render(fn, *args, **kwargs) -> charts.Rendered:
    return await asyncio.to_thread(fn, *args, **kwargs)


def _dpi(services) -> int:
    return services.settings.report.figure_dpi


# --------------------------------------------------------------------------- timeline
async def timeline_figure(services, case_id: str, version: int, events: list[dict], *, title: str,
                          created_by: str) -> FigureRecord:
    """``events``: [{"date", "label", "finding_ids": [...]}]."""
    known = {f.id for f in services.store.list_findings(case_id, statuses=USABLE)}
    fids = list(dict.fromkeys(f for e in events for f in e.get("finding_ids", []) if f in known))
    r = await _render(charts.timeline, events, title=title, dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="timeline", title=title, finding_ids=fids,
        spec={"events": events}, review="; ".join(r.warnings), created_by=created_by,
    )


def report_timeline_events(report: FinalReport) -> list[dict]:
    return [{"date": t.date, "label": t.event, "finding_ids": t.finding_ids} for t in report.timeline]


# --------------------------------------------------------------------------- risk overview
def risk_rows(services, case_id: str) -> tuple[list[dict], list[str]]:
    dims = {t["id"]: t["task"].dimension for t in services.store.list_tasks(case_id)}
    counts: dict[str, dict[str, int]] = defaultdict(lambda: {"high": 0, "medium": 0, "low": 0})
    ids = []
    for f in services.store.list_findings(case_id, statuses=USABLE):
        if not f.risk_flag:
            continue
        area = dims.get(f.task_id, "other").replace("_", " ").strip().capitalize() or "Other"
        counts[area][f.significance if f.significance in ("high", "medium", "low") else "low"] += 1
        ids.append(f.id)
    rows = [{"area": a, **c} for a, c in counts.items()]
    rows.sort(key=lambda r: (-r["high"], -r["medium"], -r["low"], r["area"]))
    return rows, ids


async def risk_figure(services, case_id: str, version: int, *, created_by: str,
                      title: str = "Risk-flagged findings by area and significance") -> FigureRecord:
    rows, ids = risk_rows(services, case_id)
    r = await _render(charts.risk_heatmap, rows, title=title, dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="risk_overview", title=title, finding_ids=ids,
        spec={"rows": rows}, created_by=created_by,
    )


# --------------------------------------------------------------------------- metrics
def metric_series(datapoints) -> tuple[list[dict], str, list[str]]:
    units = {d.unit.strip().lower() for d in datapoints}
    if len(units) > 1:
        raise charts.ChartError(
            f"datapoints have different units {sorted(units)}; chart one unit at a time (no dual axes)"
        )
    groups: dict[str, dict[str, float]] = {}
    warnings = []
    for d in datapoints:
        name = d.metric + (f" ({d.entity})" if d.entity else "")
        series = groups.setdefault(name, {})
        if d.period in series:
            warnings.append(f"duplicate {name} {d.period}: kept {d.id if series[d.period] == d.value else 'first value'}")
            continue
        series[d.period] = d.value
    out = [{"name": n, "points": [{"period": p, "value": v} for p, v in pts.items()]} for n, pts in groups.items()]
    return out, datapoints[0].unit if datapoints else "", warnings


async def metric_figure(services, case_id: str, version: int, datapoint_ids: list[str], *, title: str,
                        chart: str = "bar", created_by: str) -> FigureRecord:
    dps = services.store.list_datapoints(case_id, datapoint_ids)
    missing = sorted(set(datapoint_ids) - {d.id for d in dps})
    if missing:
        raise charts.ChartError(f"unknown datapoint ids: {missing}")
    if not dps:
        raise charts.ChartError("no datapoints given")
    series, unit, warnings = metric_series(dps)
    r = await _render(charts.metric_chart, series, unit=unit, title=title,
                      chart="line" if chart == "line" else "bar", dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="metric_chart", title=title,
        datapoint_ids=[d.id for d in dps], spec={"chart": chart, "unit": unit, "series": series},
        review="; ".join(warnings + r.warnings), created_by=created_by,
    )


def metric_groups(services, case_id: str) -> list[list[str]]:
    """Datapoint id groups that make a sensible chart (same metric & unit, >= 2 periods)."""
    groups: dict[tuple, list] = defaultdict(list)
    for d in services.store.list_datapoints(case_id):
        groups[(d.metric.strip().lower(), d.unit.strip().lower(), d.entity.strip().lower())].append(d)
    out = []
    for dps in groups.values():
        periods = {d.period for d in dps}
        if len(periods) >= 2:
            out.append([d.id for d in dps])
    out.sort(key=len, reverse=True)
    return out


# --------------------------------------------------------------------------- structure
STRUCTURE_RELATIONS = {"parent": "parent", "major_shareholder": "shareholder", "subsidiary": "subsidiary",
                       "affiliate": "affiliate"}


def structure_from_brief(brief: ResearchBrief) -> tuple[list[dict], list[dict]]:
    nodes = [{"id": "subject", "label": brief.subject_name, "kind": "subject"}]
    edges = []
    for i, r in enumerate(brief.related_entities):
        kind = STRUCTURE_RELATIONS.get(r.relation)
        if kind is None:
            continue
        nid = f"n{i}"
        nodes.append({"id": nid, "label": r.name, "kind": kind})
        label = r.detail or r.relation.replace("_", " ")
        if kind in ("parent", "shareholder"):
            edges.append({"from": nid, "to": "subject", "label": label, "finding_ids": []})
        elif kind == "subsidiary":
            edges.append({"from": "subject", "to": nid, "label": label, "finding_ids": []})
        else:
            edges.append({"from": "subject", "to": nid, "label": label, "finding_ids": []})
    return nodes, edges


async def structure_figure(services, case_id: str, version: int, nodes: list[dict], edges: list[dict], *,
                           title: str, created_by: str) -> FigureRecord:
    usable = {f.id for f in services.store.list_findings(case_id, statuses=USABLE)}
    fids = []
    for e in edges:
        cited = [f for f in e.get("finding_ids", []) if f in usable]
        e["verified"] = bool(cited)
        fids.extend(cited)
    r = await _render(charts.structure, nodes, edges, title=title, dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="ownership_structure", title=title,
        finding_ids=list(dict.fromkeys(fids)), spec={"nodes": nodes, "edges": edges},
        review="; ".join(r.warnings), created_by=created_by,
    )


# --------------------------------------------------------------------------- defaults
def default_section(kind: str, report: FinalReport) -> str:
    def find(*keys: str) -> str:
        for s in report.sections:
            if any(k in s.heading.lower() for k in keys):
                return s.heading
        return ""

    if kind == "timeline":
        return "timeline"
    if kind == "risk_overview":
        return "key_risks"
    if kind == "ownership_structure":
        return find("owner", "structure", "control", "identity", "profile", "corporate") or "executive_summary"
    if kind == "metric_chart":
        return find("financ", "debt", "earning", "performance") or (report.sections[0].heading if report.sections else "appendix")
    return "appendix"


async def standard_figures(services, case_id: str, version: int, report: FinalReport,
                           brief: ResearchBrief | None, *, emit=None) -> list[FigureRecord]:
    """Deterministic baseline figures drawn from verified data (no LLM involved)."""
    made: list[FigureRecord] = []

    async def attempt(label: str, coro) -> None:
        try:
            fig = await coro
            fig.section = default_section(fig.kind, report)
            services.store.save_figure(fig)
            made.append(fig)
        except (charts.ChartError, charts.ChartUnavailable) as exc:
            if emit:
                emit("figure_skipped", f"{label}: {exc}")

    if sum(1 for t in report.timeline if charts.parse_date(t.date)) >= 3:
        await attempt("timeline", timeline_figure(services, case_id, version, report_timeline_events(report),
                                                  title="Key events", created_by="standard"))
    rows, _ = risk_rows(services, case_id)
    if sum(r["high"] + r["medium"] + r["low"] for r in rows) >= 2:
        await attempt("risk overview", risk_figure(services, case_id, version, created_by="standard"))
    if brief is not None:
        nodes, edges = structure_from_brief(brief)
        if edges:
            await attempt("structure", structure_figure(
                services, case_id, version, nodes, edges, title="Group and control structure (scoping view)",
                created_by="standard"))
    for ids in metric_groups(services, case_id)[: services.settings.report.max_metric_charts]:
        dp = services.store.list_datapoints(case_id, ids[:1])[0]
        await attempt("metric", metric_figure(
            services, case_id, version, ids, title=f"{dp.metric}" + (f" ({dp.entity})" if dp.entity else ""),
            chart="bar", created_by="standard"))
    return made
