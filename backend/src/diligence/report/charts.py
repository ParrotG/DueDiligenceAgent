"""Deterministic chart renderers (Matplotlib + Graphviz) in the house style.

Every renderer takes plain data (already validated and traced to evidence by the caller) and
returns a :class:`Rendered` PNG plus lint warnings. Rules enforced here rather than left to
the model: bars start at zero, one y-axis only, at most three series, fixed categorical order,
units on the axis, recessive grid, no rainbow scales.
"""

from __future__ import annotations

import io
import re
import shutil
import textwrap
import threading
from dataclasses import dataclass, field
from datetime import datetime

from . import style

_LOCK = threading.Lock()  # Matplotlib's font cache / rcParams are process-global
MAX_SERIES = 3
MAX_TIMELINE_EVENTS = 14


class ChartError(ValueError):
    """Invalid chart data (message is shown to the agent)."""


class ChartUnavailable(RuntimeError):
    """A rendering backend (e.g. Graphviz ``dot``) is not installed."""


@dataclass
class Rendered:
    png: bytes
    width: int
    height: int
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers
def _esc(text: str) -> str:
    """Escape '$' so Matplotlib does not parse currency amounts (S$1.5bn) as mathtext."""
    return str(text).replace("$", r"\$")


def _font() -> str:
    from matplotlib import font_manager

    available = {f.name for f in font_manager.fontManager.ttflist}
    return next((f for f in style.CHART_FONTS if f in available), "DejaVu Sans")


def _figure(width_in: float, height_in: float):
    from matplotlib.figure import Figure

    fig = Figure(figsize=(width_in, height_in), facecolor=style.SURFACE)
    return fig


def _style_axes(ax, *, grid_axis: str = "y") -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#bdbdbd")
        ax.spines[side].set_linewidth(0.8)
    ax.tick_params(colors=style.INK_2, labelsize=8.5, length=3, width=0.6)
    if grid_axis:
        ax.grid(axis=grid_axis, color=style.GRID, linewidth=0.7)
        ax.set_axisbelow(True)


def _title(fig, title: str, subtitle: str = "") -> None:
    if title:
        fig.text(0.01, 0.985, _esc(title), ha="left", va="top", fontsize=11.5, fontweight="bold", color=style.INK)
    if subtitle:
        fig.text(0.01, 0.985 - 0.075 * (4.0 / fig.get_figheight()), _esc(subtitle), ha="left", va="top",
                 fontsize=8.5, color=style.INK_2)


def _png(fig, dpi: int) -> Rendered:
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    canvas = FigureCanvasAgg(fig)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor=fig.get_facecolor())
    canvas.draw()
    w, h = fig.get_size_inches()
    return Rendered(buf.getvalue(), int(w * dpi), int(h * dpi))


def _rc():
    import matplotlib

    return matplotlib.rc_context({
        "font.family": "sans-serif", "font.sans-serif": [_font(), "DejaVu Sans"],
        "axes.unicode_minus": False, "svg.fonttype": "none",
    })


def compact_number(v: float) -> str:
    a = abs(v)
    for limit, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if a >= limit:
            s = f"{v / limit:.1f}".rstrip("0").rstrip(".")
            return s + suffix
    if a and a < 1:
        return f"{v:.2f}"
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(text: str) -> datetime | None:
    """Parse '2019', '2019-05', '2019-05-31', 'May 2019', '31 May 2019', 'FY2019'."""
    t = (text or "").strip().lower()
    m = re.search(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        try:
            return datetime(y, max(1, min(mo, 12)), max(1, min(d, 28 if mo == 2 else 30)))
        except ValueError:
            return datetime(y, 1, 1)
    m = re.search(r"(?:(\d{1,2})\s+)?([a-z]{3})[a-z]*\.?\s+(\d{4})", t)
    if m and m.group(2) in _MONTHS:
        return datetime(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1) or 1) if (m.group(1) or "1").isdigit() else 1)
    m = re.search(r"(1[89]\d{2}|20\d{2})", t)
    if m:
        return datetime(int(m.group(1)), 7 if "h2" in t else 1, 1)
    return None


def period_key(period: str) -> tuple:
    """Sort key for fiscal periods such as 'FY2019', '2020', 'Q3 2021', 'H1 2022', '2021-06'."""
    p = period.lower()
    year = re.search(r"(1[89]\d{2}|20\d{2})", p)
    y = int(year.group(1)) if year else 0
    sub = 0
    if q := re.search(r"q([1-4])", p):
        sub = int(q.group(1)) * 3
    elif h := re.search(r"h([12])", p):
        sub = int(h.group(1)) * 6
    elif mo := re.search(r"\d{4}-(\d{1,2})", p):
        sub = int(mo.group(1))
    else:
        sub = 12
    return (y, sub, p)


# --------------------------------------------------------------------------- timeline
def timeline(events: list[dict], *, title: str = "Key events", dpi: int = 200) -> Rendered:
    """Horizontal timeline. ``events``: [{"date": str, "label": str}]."""
    parsed, skipped = [], 0
    for e in events:
        d = parse_date(str(e.get("date", "")))
        label = " ".join(str(e.get("label", "")).split())
        if d is None or not label:
            skipped += 1
            continue
        parsed.append((d, str(e.get("date", "")).strip(), label))
    if len(parsed) < 2:
        raise ChartError("a timeline needs at least 2 events with parsable dates (e.g. 2019, 2019-05, May 2019)")
    parsed.sort(key=lambda x: x[0])
    warnings = []
    if skipped:
        warnings.append(f"{skipped} event(s) without a parsable date were omitted")
    if len(parsed) > MAX_TIMELINE_EVENTS:
        warnings.append(f"{len(parsed) - MAX_TIMELINE_EVENTS} event(s) omitted (max {MAX_TIMELINE_EVENTS})")
        step = len(parsed) / MAX_TIMELINE_EVENTS
        parsed = [parsed[int(i * step)] for i in range(MAX_TIMELINE_EVENTS)]

    if len(parsed) > 6 or max(len(p[2]) for p in parsed) > 70:
        out = _timeline_vertical(parsed, title, dpi)
        out.warnings = warnings
        return out
    # Evenly spaced (ordinal) layout: real-time spacing crowds clustered events together.
    n = len(parsed)
    wrap = 24 if n <= 6 else 19
    max_chars = wrap * 4 - 4
    with _LOCK, _rc():
        fig = _figure(7.2, 3.9 if n <= 6 else 4.4)
        ax = fig.add_axes([0.01, 0.02, 0.98, 0.84])
        ax.set_xlim(-0.75, n - 0.25)
        ax.axhline(0, color="#9c9c9c", linewidth=1.2, zorder=1)
        prev_date = None
        for i, (d, raw, label) in enumerate(parsed):
            up = i % 2 == 0
            stem = 0.9 if (n <= 6 or i % 4 < 2) else 2.0
            y = stem if up else -stem
            ax.vlines(i, 0, y, color="#bdbdbd", linewidth=0.8, zorder=1)
            ax.plot([i], [0], marker="o", markersize=7, color=style.SERIES[0],
                    markeredgecolor=style.SURFACE, markeredgewidth=1.5, zorder=3)
            text = "\n".join(textwrap.wrap(textwrap.shorten(label, max_chars, placeholder="…"), wrap))
            va = "bottom" if up else "top"
            off = 0.08 if up else -0.08
            ax.text(i, y + off, _esc(raw), ha="center", va=va, fontsize=7.5, color=style.INK_2, fontweight="bold")
            ax.text(i, y + off + (0.30 if up else -0.30), _esc(text), ha="center", va=va, fontsize=7.5,
                    color=style.INK, linespacing=1.15)
            if prev_date is not None and (d - prev_date).days >= 5 * 365:  # mark long gaps (not to scale)
                ax.text(i - 0.5, 0, "//", ha="center", va="center", fontsize=9, color="#9c9c9c",
                        bbox={"facecolor": style.SURFACE, "edgecolor": "none", "pad": 0.5}, zorder=2)
            prev_date = d
        ax.set_ylim(-3.6, 3.6)
        ax.axis("off")
        _title(fig, title, "Events evenly spaced (not to scale)" + ("; // marks a gap of 5+ years" if any(
            (b[0] - a[0]).days >= 5 * 365 for a, b in zip(parsed, parsed[1:])) else ""))
        out = _png(fig, dpi)
    out.warnings = warnings
    return out


def _timeline_vertical(parsed: list, title: str, dpi: int) -> Rendered:
    """Vertical timeline (dates left, full event text right) for many / long events."""
    wrapped = [textwrap.wrap(textwrap.shorten(label, 320, placeholder="…"), 82) for _, _, label in parsed]
    line_h, gap = 0.165, 0.13
    height = 0.95 + sum(max(1, len(w)) * line_h + gap for w in wrapped)
    with _LOCK, _rc():
        fig = _figure(7.2, height)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(0, 7.2)
        ax.set_ylim(height, 0)
        ax.axis("off")
        y = 0.80
        top = last = y
        for (d, raw, _), lines in zip(parsed, wrapped):
            last = y
            ax.text(1.22, y, _esc(raw), ha="right", va="center", fontsize=8, color=style.INK_2, fontweight="bold")
            ax.plot([1.42], [y], marker="o", markersize=6.5, color=style.SERIES[0],
                    markeredgecolor=style.SURFACE, markeredgewidth=1.4, zorder=3)
            for k, ln in enumerate(lines or [""]):
                ax.text(1.62, y + k * line_h, _esc(ln), ha="left", va="center", fontsize=8.2, color=style.INK)
            y += max(1, len(lines)) * line_h + gap
        ax.plot([1.42, 1.42], [top, last], color="#bdbdbd", linewidth=1.2, zorder=1)
        _title(fig, title, "Chronological order (vertical spacing not to scale)")
        return _png(fig, dpi)


# --------------------------------------------------------------------------- risk heatmap
def risk_heatmap(rows: list[dict], *, title: str = "Risk-flagged findings by area and significance",
                 dpi: int = 200) -> Rendered:
    """``rows``: [{"area": str, "high": int, "medium": int, "low": int}]."""
    rows = [r for r in rows if sum(int(r.get(k, 0)) for k in ("high", "medium", "low")) > 0]
    if not rows:
        raise ChartError("no risk-flagged findings to chart")
    cols = ["high", "medium", "low"]
    data = [[int(r.get(c, 0)) for c in cols] for r in rows]
    vmax = max(max(r) for r in data) or 1
    with _LOCK, _rc():
        h = 1.3 + 0.42 * len(rows)
        fig = _figure(6.4, h)
        ax = fig.add_axes([0.36, 0.08, 0.60, 1 - 0.08 - 0.95 / h])
        for i, row in enumerate(data):
            for j, v in enumerate(row):
                shade = style.SEQUENTIAL[min(len(style.SEQUENTIAL) - 1, round(v / vmax * (len(style.SEQUENTIAL) - 1)))] if v else style.NEUTRAL
                ax.add_patch(_rounded((j + 0.04, i + 0.06), 0.92, 0.88, shade))
                ax.text(j + 0.5, i + 0.5, str(v), ha="center", va="center", fontsize=10.5,
                        color=(style.SURFACE if v and v / vmax > 0.55 else style.INK), fontweight="bold" if v else None)
        ax.set_xlim(0, 3)
        ax.set_ylim(len(rows), 0)
        ax.set_xticks([0.5, 1.5, 2.5], ["High", "Medium", "Low"])
        ax.xaxis.tick_top()
        ax.set_yticks([i + 0.5 for i in range(len(rows))],
                      [_esc(textwrap.shorten(str(r["area"]), 34, placeholder="…")) for r in rows])
        ax.tick_params(length=0, labelsize=10, colors=style.INK)
        for s in ax.spines.values():
            s.set_visible(False)
        _title(fig, title, "Number of supported risk findings · columns = significance")
        return _png(fig, dpi)


def _rounded(xy, w, h, color):
    from matplotlib.patches import FancyBboxPatch

    return FancyBboxPatch(xy, w, h, boxstyle="round,pad=0,rounding_size=0.08", linewidth=0,
                          facecolor=color)


# --------------------------------------------------------------------------- metric chart
def metric_chart(series: list[dict], *, unit: str, title: str, chart: str = "bar",
                 dpi: int = 200) -> Rendered:
    """``series``: [{"name": str, "points": [{"period": str, "value": float}]}] (same unit)."""
    if not series or not any(s.get("points") for s in series):
        raise ChartError("metric chart needs at least one series with points")
    warnings = []
    if len(series) > MAX_SERIES:
        warnings.append(f"only the first {MAX_SERIES} series are shown")
        series = series[:MAX_SERIES]
    periods = sorted({p["period"] for s in series for p in s["points"]}, key=period_key)
    if len(periods) < 2 and chart == "line":
        chart = "bar"
    values = {(s["name"], p["period"]): float(p["value"]) for s in series for p in s["points"]}
    with _LOCK, _rc():
        fig = _figure(6.8, 3.6)
        ax = fig.add_axes([0.10, 0.13, 0.86, 0.66])
        _style_axes(ax)
        x = list(range(len(periods)))
        n = len(series)
        if chart == "line":
            markers = ("o", "s", "^")
            for k, s in enumerate(series):
                xs = [i for i, p in enumerate(periods) if (s["name"], p) in values]
                ys = [values[(s["name"], periods[i])] for i in xs]
                ax.plot(xs, ys, color=style.SERIES[k], linewidth=2, marker=markers[k], markersize=5,
                        markeredgecolor=style.SURFACE, markeredgewidth=1.2, label=_esc(s["name"]))
                if ys:
                    ax.annotate(compact_number(ys[-1]), (xs[-1], ys[-1]), textcoords="offset points",
                                xytext=(6, 0), va="center", fontsize=8, color=style.INK)
            lo = min(values.values())
            if lo > 0 and lo < 0.5 * max(values.values()):
                ax.set_ylim(bottom=0)
        else:
            width = 0.74 / n
            label_all = len(periods) * n <= 8
            for k, s in enumerate(series):
                xs = [i - 0.37 + width * (k + 0.5) for i in x]
                ys = [values.get((s["name"], p)) for p in periods]
                # Print texture (45°/135° tone-on-tone lines) so series survive greyscale printing.
                hatch = (None, "////", "\\\\\\\\")[k] if n > 1 else None
                bars = ax.bar([a for a, b in zip(xs, ys) if b is not None], [b for b in ys if b is not None],
                              width=width * 0.92, color=style.SERIES[k], label=_esc(s["name"]), zorder=2,
                              hatch=hatch, edgecolor=style.SERIES_DARK[k] if hatch else None, linewidth=0)
                if label_all:
                    for b, v in zip(bars, [b for b in ys if b is not None]):
                        ax.annotate(compact_number(v), (b.get_x() + b.get_width() / 2, v),
                                    textcoords="offset points", xytext=(0, 3 if v >= 0 else -10),
                                    ha="center", fontsize=7.5, color=style.INK)
            ax.axhline(0, color="#9c9c9c", linewidth=0.8, zorder=3)  # bars always anchored at zero
            lo, hi = min(min(values.values()), 0), max(max(values.values()), 0)
            ax.set_ylim(lo - (hi - lo) * 0.12 if lo < 0 else 0, hi + (hi - lo) * 0.10)
        ax.set_xticks(x, [_esc(p) for p in periods])
        ax.yaxis.set_major_formatter(_compact_formatter())
        ax.set_ylabel(_esc(unit), fontsize=8.5, color=style.INK_2)
        if n > 1:
            ax.legend(frameon=False, fontsize=8, loc="upper left", bbox_to_anchor=(0, 1.14), ncol=n)
        _title(fig, title)
        out = _png(fig, dpi)
    out.warnings = warnings
    return out


def _compact_formatter():
    from matplotlib.ticker import FuncFormatter

    return FuncFormatter(lambda v, _: compact_number(v))


# --------------------------------------------------------------------------- structure (Graphviz)
NODE_KINDS = ("subject", "parent", "shareholder", "subsidiary", "affiliate", "person", "other")


def graphviz_available() -> bool:
    return shutil.which("dot") is not None


def structure(nodes: list[dict], edges: list[dict], *, title: str = "Ownership and control structure",
              dpi: int = 200) -> Rendered:
    """Ownership / control diagram.

    ``nodes``: [{"id", "label", "kind"}]; ``edges``: [{"from", "to", "label", "verified": bool}]
    (edge direction = owner/controller -> owned/controlled). Unverified edges are dashed.
    """
    if not graphviz_available():
        raise ChartUnavailable("Graphviz 'dot' is not installed")
    ids = {str(n["id"]) for n in nodes}
    if len(nodes) < 2 or not edges:
        raise ChartError("a structure diagram needs at least 2 nodes and 1 edge")
    bad = [e for e in edges if str(e["from"]) not in ids or str(e["to"]) not in ids]
    if bad:
        raise ChartError(f"edges reference unknown node ids: {bad[:3]}")
    import graphviz

    font = _font()
    g = graphviz.Digraph(format="png")
    g.attr(rankdir="TB", dpi=str(dpi), bgcolor="white", pad="0.25", nodesep="0.35", ranksep="0.55",
           label=title, labelloc="t", labeljust="l", fontname=f"{font} Bold", fontsize="15", fontcolor=style.INK)
    g.attr("node", shape="box", style="rounded,filled", fontname=font, fontsize="11", color="#9c9c9c",
           fillcolor="white", fontcolor=style.INK, margin="0.18,0.08", penwidth="1")
    g.attr("edge", color="#7a7a7a", fontname=font, fontsize="9.5", fontcolor=style.INK_2, arrowsize="0.7")
    for n in nodes:
        kind = n.get("kind", "other")
        label = "\n".join(textwrap.wrap(str(n.get("label", n["id"])), 26))
        attrs = {}
        if kind == "subject":
            attrs = {"fillcolor": style.ACCENT, "fontcolor": "white", "color": style.ACCENT, "penwidth": "1.5"}
        elif kind in ("parent", "shareholder"):
            attrs = {"fillcolor": style.ACCENT_SOFT, "color": style.SERIES[0]}
        elif kind == "person":
            attrs = {"shape": "ellipse", "style": "filled", "fillcolor": "#fff4e8", "color": style.SERIES[1]}
        g.node(str(n["id"]), label, **attrs)
    unverified = 0
    for e in edges:
        verified = bool(e.get("verified"))
        unverified += not verified
        elabel = "\n".join(textwrap.wrap(textwrap.shorten(str(e.get("label", "")), 90, placeholder="…"), 28))
        g.edge(str(e["from"]), str(e["to"]), label=" " + elabel + " ",
               style="solid" if verified else "dashed")
    if unverified:
        g.attr(label=f"{title}\nSolid line: supported by cited findings · dashed line: not independently verified",
               fontsize="13")
    try:
        data = g.pipe(format="png")
    except Exception as exc:  # graphviz.ExecutableNotFound, CalledProcessError
        raise ChartUnavailable(f"Graphviz rendering failed: {exc}") from exc
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
    warnings = [f"{unverified} relationship(s) not independently verified (dashed)"] if unverified else []
    return Rendered(data, w, h, warnings)


# --------------------------------------------------------------------------- evidence card
def evidence_card(*, site: str, title: str, url: str, tier: str, accessed: str, before: str, quote: str,
                  after: str, source_id: str, evidence_id: str, dpi: int = 200) -> Rendered:
    """Excerpt of an archived source with the quoted passage highlighted (verifiable offline)."""
    from matplotlib.patches import FancyBboxPatch

    wrap = 96

    def lines(text: str, limit: int) -> list[str]:
        out = textwrap.wrap(" ".join(text.split()), wrap)
        return out[:limit]

    pre = lines(before, 3)
    if pre and len(" ".join(before.split())) > len(" ".join(pre)):
        pre[0] = "…" + pre[0]
    q = lines(quote, 9)
    post = lines(after, 3)
    if post:
        post[-1] = post[-1] + "…"
    n = len(pre) + len(q) + len(post)
    height = 1.3 + 0.205 * n + (0.18 if pre else 0) + (0.18 if post else 0)
    with _LOCK, _rc():
        fig = _figure(7.2, height)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(0, 7.2)
        ax.set_ylim(height, 0)
        ax.axis("off")
        ax.add_patch(FancyBboxPatch((0.08, 0.08), 7.04, height - 0.16, boxstyle="round,pad=0,rounding_size=0.08",
                                    facecolor="#fbfbfb", edgecolor="#d0d0d0", linewidth=1))
        ax.text(0.3, 0.38, _esc(f"{source_id} · {site} · {tier.replace('_', ' ')}"), fontsize=8.5, color=style.INK_2,
                fontweight="bold", va="center")
        ax.text(0.3, 0.68, _esc(textwrap.shorten(title, 105, placeholder="…")), fontsize=10, color=style.INK,
                fontweight="bold", va="center")
        y = 1.0
        for ln in pre:
            ax.text(0.3, y, _esc(ln), fontsize=8.3, color="#8a8a8a", va="center")
            y += 0.205
        y += 0.09 if pre else 0
        top = y - 0.13
        ax.add_patch(FancyBboxPatch((0.22, top), 6.76, 0.205 * len(q) + 0.05, boxstyle="round,pad=0,rounding_size=0.04",
                                    facecolor="#fff3b0", edgecolor="#e0a800", linewidth=1.2))
        for ln in q:
            ax.text(0.3, y, _esc(ln), fontsize=8.6, color=style.INK, va="center")
            y += 0.205
        y += 0.09 if post else 0
        for ln in post:
            ax.text(0.3, y, _esc(ln), fontsize=8.3, color="#8a8a8a", va="center")
            y += 0.205
        ax.text(0.3, height - 0.3, _esc(f"{evidence_id} · archived copy accessed {accessed} · "
                + textwrap.shorten(url, 80, placeholder="…")), fontsize=7.5, color=style.INK_2, va="center")
        return _png(fig, dpi)
