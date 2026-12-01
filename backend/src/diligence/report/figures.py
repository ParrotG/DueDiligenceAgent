"""Figure creation from case data (shared by the illustrator tools and the fallback).

Every chart is traced to references [n]: timeline events and structure edges name the
references they come from, and metric-chart values must be stated in the referenced source
(checked against the reference's excerpts and the archived text). Figures are stored as
:class:`~diligence.schemas.FigureRecord` (G#) under ``figures/v<report>/``.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from ..schemas import CaseScope, FigureRecord, FinalReport
from . import charts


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


def _known_refs(services, case_id: str, nums) -> list[int]:
    known = services.store.reference_numbers(case_id)
    out = []
    for n in nums or []:
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if n in known and n not in out:
            out.append(n)
    return out


# --------------------------------------------------------------------------- numbers
_SCALES = {"trillion": 1e12, "tn": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6,
           "mn": 1e6, "mln": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}
_NUMBER = re.compile(
    r"(?P<neg>[-−(])?\s?(?:[A-Z]{0,3}\$|[$€£¥])?\s?(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?\)?"
    r"\s?(?P<scale>trillion|billion|million|thousand|tn|bn|mln|mn|[bmk])?(?![a-z])", re.IGNORECASE)


def numbers_in(text: str) -> list[float]:
    """All numeric values stated in ``text``, also expanded by their scale word (e.g. 1.2 billion)."""
    values: list[float] = []
    for m in _NUMBER.finditer(text or ""):
        base = float(m.group("num").replace(",", "") + ("." + m.group("dec") if m.group("dec") else ""))
        cands = [base]
        if scale := m.group("scale"):
            cands.append(base * _SCALES[scale.lower()])
        if m.group("neg"):
            cands += [-c for c in cands]
        values.extend(cands)
    return values


def value_in_text(value: float, text: str) -> bool:
    for n in numbers_in(text):
        for cand in (n, abs(n)):
            if abs(abs(value) - cand) <= max(1e-9, abs(cand) * 0.005):
                return True
    return False


def value_in_reference(services, case_id: str, n: int, value: float) -> bool:
    """True if ``value`` is stated in reference [n] (its excerpts, else the archived source text)."""
    ref = services.store.get_reference(case_id, int(n))
    if ref is None:
        return False
    if any(value_in_text(value, e.text) for e in ref.excerpts):
        return True
    try:
        return value_in_text(value, services.library.text(case_id, ref.source_id))
    except KeyError:
        return False


# --------------------------------------------------------------------------- timeline
async def timeline_figure(services, case_id: str, version: int, events: list[dict], *, title: str,
                          created_by: str) -> FigureRecord:
    """``events``: [{"date", "label", "refs": [n, ...]}]."""
    for e in events:
        e["refs"] = _known_refs(services, case_id, e.get("refs"))
    refs = list(dict.fromkeys(n for e in events for n in e["refs"]))
    r = await _render(charts.timeline, events, title=title, dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="timeline", title=title, refs=refs,
        spec={"events": events}, review="; ".join(r.warnings), created_by=created_by,
    )


def report_timeline_events(report: FinalReport) -> list[dict]:
    return [{"date": t.date, "label": t.event, "refs": list(t.refs)} for t in report.timeline]


# --------------------------------------------------------------------------- metrics
async def metric_figure(services, case_id: str, version: int, series: list[dict], *, unit: str, title: str,
                        chart: str = "bar", created_by: str) -> FigureRecord:
    """``series``: [{"name", "points": [{"period", "value", "ref"}]}] – one unit; every value must be
    stated in its reference."""
    if not series:
        raise charts.ChartError("no series given")
    if not unit.strip():
        raise charts.ChartError("unit is required (e.g. 'SGD million')")
    refs: list[int] = []
    problems: list[str] = []
    clean = []
    for s in series:
        name = str(s.get("name") or "").strip()
        pts = []
        for p in s.get("points") or []:
            period, value, ref = str(p.get("period") or "").strip(), p.get("value"), p.get("ref")
            try:
                value = float(value)
                ref = int(ref)
            except (TypeError, ValueError):
                problems.append(f"{name} {period}: value and ref must be numbers")
                continue
            if not period:
                problems.append(f"{name}: a point without period")
                continue
            if not value_in_reference(services, case_id, ref, value):
                problems.append(f"{name} {period}: {value:g} is not stated in reference [{ref}]")
                continue
            pts.append({"period": period, "value": value})
            refs.append(ref)
        if not name or not pts:
            continue
        clean.append({"name": name, "points": pts})
    if problems:
        raise charts.ChartError("; ".join(problems[:6]) + ("" if len(problems) <= 6 else f" (+{len(problems) - 6} more)")
                                + ". Use values exactly as stated in the reference (read_reference / read_pdf_pages).")
    if not clean:
        raise charts.ChartError("no valid points")
    r = await _render(charts.metric_chart, clean, unit=unit, title=title,
                      chart="line" if chart == "line" else "bar", dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="metric_chart", title=title, refs=list(dict.fromkeys(refs)),
        spec={"chart": chart, "unit": unit, "series": clean}, review="; ".join(r.warnings), created_by=created_by,
    )


# --------------------------------------------------------------------------- structure
STRUCTURE_RELATIONS = {"parent": "parent", "major_shareholder": "shareholder", "subsidiary": "subsidiary",
                       "affiliate": "affiliate"}


def structure_from_scope(scope: CaseScope) -> tuple[list[dict], list[dict]]:
    nodes = [{"id": "subject", "label": scope.subject_name, "kind": "subject"}]
    edges = []
    for i, r in enumerate(scope.related_entities):
        kind = STRUCTURE_RELATIONS.get(r.relation)
        if kind is None:
            continue
        nid = f"n{i}"
        nodes.append({"id": nid, "label": r.name, "kind": kind})
        label = r.detail or r.relation.replace("_", " ")
        if kind in ("parent", "shareholder"):
            edges.append({"from": nid, "to": "subject", "label": label, "refs": []})
        else:
            edges.append({"from": "subject", "to": nid, "label": label, "refs": []})
    return nodes, edges


async def structure_figure(services, case_id: str, version: int, nodes: list[dict], edges: list[dict], *,
                           title: str, created_by: str) -> FigureRecord:
    refs: list[int] = []
    for e in edges:
        cited = _known_refs(services, case_id, e.get("refs"))
        e["refs"] = cited
        e["verified"] = bool(cited)
        refs.extend(cited)
    r = await _render(charts.structure, nodes, edges, title=title, dpi=_dpi(services))
    return save_figure_png(
        services, case_id, version, r.png, kind="ownership_structure", title=title,
        refs=list(dict.fromkeys(refs)), spec={"nodes": nodes, "edges": edges},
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
    if kind == "ownership_structure":
        return find("owner", "structure", "control", "identity", "profile", "corporate") or "executive_summary"
    if kind == "metric_chart":
        return find("financ", "debt", "earning", "performance") or (report.sections[0].heading if report.sections else "appendix")
    return "appendix"


async def standard_figures(services, case_id: str, version: int, report: FinalReport,
                           scope: CaseScope | None, *, emit=None) -> list[FigureRecord]:
    """Deterministic baseline figures (no LLM involved): timeline and scoping structure."""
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
    if scope is not None:
        nodes, edges = structure_from_scope(scope)
        if edges:
            await attempt("structure", structure_figure(
                services, case_id, version, nodes, edges, title="Group and control structure (scoping view)",
                created_by="standard"))
    return made
