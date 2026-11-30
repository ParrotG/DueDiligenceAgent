"""HTML report: the single source for the web review view and the PDF (WeasyPrint).

The page is rendered from :class:`~diligence.report.bundle.ReportBundle` with a Jinja2
template and one stylesheet that carries both the screen layout (web review) and the CSS
Paged Media rules used for print (running header/footer, page counters, table-of-contents
page numbers via ``target-counter``).

Every annotatable element carries a stable ``data-block`` id (``exec.p1``, ``s2.p3``,
``risk.1``, ``fig.G4`` ...) so reviewer comments can be anchored to the text they refer to,
and re-anchored on later versions.
"""

from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from . import icons, style
from .bundle import ReportBundle
from .charts import compact_number

TEMPLATES = Path(__file__).parent / "templates"

DISCLAIMER = (
    "Preliminary screening based solely on publicly available sources collected and analysed by an "
    "AI-assisted system. It is not legal, financial or investment advice. Allegations are reported as "
    "allegations. Verify material points with primary records before relying on them."
)

_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|\[F\d+\]|\[S\d+\]|`[^`]+`)")
_LIST = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


class _Renderer:
    """Markdown-subset to HTML with citation links and block ids."""

    def __init__(self, bundle: ReportBundle):
        self.b = bundle

    def rich(self, text: str) -> Markup:
        out: list[str] = []
        for token in _INLINE.split(text or ""):
            if not token:
                continue
            if re.fullmatch(r"\[F\d+\]", token):
                fid = token[1:-1]
                if fid in self.b.findings:
                    out.append(f'<a class="cite" href="#{fid}" data-ref="{fid}">[{fid}]</a>')
                continue
            if re.fullmatch(r"\[S\d+\]", token):
                sid = token[1:-1]
                out.append(f'<a class="cite" href="#{sid}" data-ref="{sid}">[{sid}]</a>')
                continue
            if token.startswith("**") and token.endswith("**"):
                out.append(f"<strong>{escape(token[2:-2])}</strong>")
            elif token.startswith("`") and token.endswith("`"):
                out.append(f"<code>{escape(token[1:-1])}</code>")
            elif token.startswith("*") and token.endswith("*") and len(token) > 2:
                out.append(f"<em>{escape(token[1:-1])}</em>")
            else:
                out.append(str(escape(token)))
        return Markup("".join(out))

    def markdown(self, text: str, prefix: str) -> Markup:
        """Paragraphs, lists and sub-headings; each block gets ``data-block="<prefix>.p<n>"``."""
        html: list[str] = []
        n = 0
        for block in re.split(r"\n\s*\n", (text or "").strip()):
            lines = [ln for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue
            if all(_LIST.match(ln) for ln in lines):
                tag = "ol" if re.match(r"^\s*\d", lines[0]) else "ul"
                items = []
                for ln in lines:
                    n += 1
                    items.append(f'<li data-block="{prefix}.p{n}">{self.rich(_LIST.sub("", ln, count=1))}</li>')
                html.append(f"<{tag}>{''.join(items)}</{tag}>")
                continue
            heading = re.match(r"^#{2,4}\s+(.*)", lines[0])
            if heading:
                html.append(f"<h3>{escape(heading.group(1).strip())}</h3>")
                lines = lines[1:]
                if not lines:
                    continue
            n += 1
            html.append(f'<p data-block="{prefix}.p{n}">{self.rich(" ".join(ln.strip() for ln in lines))}</p>')
        return Markup("".join(html))


def icon_svg(name: str, color: str = style.ACCENT, size: int = 18, stroke: float = 2) -> Markup:
    name = name if icons.exists(name) else "info"
    try:
        return Markup(icons.svg(name, color, stroke, size).replace("<svg ", '<svg class="icon" aria-hidden="true" ', 1))
    except KeyError:
        return Markup("")


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.globals["icon"] = icon_svg
    return env


def _risk_style(table: dict, key: str, default_label: str = "") -> dict:
    color, icon_name, label = table.get(key, ("#9c9c9c", "circle-question-mark", default_label or key.upper()))
    ink = style.INK if _luminance(color) > 0.55 else "#ffffff"
    return {"color": color, "ink": ink, "icon": icon_name, "label": label}


def build_context(bundle: ReportBundle, *, report_dir: Path) -> dict:
    b, rep = bundle, bundle.report
    r = _Renderer(b)
    fig_no = 0

    def figure(fig) -> dict | None:
        nonlocal fig_no
        path = b.figure_path(fig)
        if not path.is_file():
            return None
        fig_no += 1
        try:
            src = str(Path(path).relative_to(report_dir.parent))
            src = "../" + src
        except ValueError:
            src = path.as_uri()
        wide = fig.kind not in ("reference_image", "ownership_structure")
        return {
            "id": fig.id, "no": fig_no, "src": src, "kind": fig.kind, "wide": wide,
            "alt": fig.alt_text or fig.caption or fig.title, "caption": r.rich(fig.caption or fig.title),
            "credit": b.figure_credit(fig), "width": fig.width, "height": fig.height,
        }

    def figures_for(key: str) -> list[dict]:
        return [f for f in (figure(x) for x in b.figures_for(key)) if f]

    toc: list[dict] = []

    def section(key: str, heading: str, icon_name: str) -> dict:
        s = {"key": key, "anchor": f"sec-{key}", "heading": heading, "icon": icon_name}
        toc.append(s)
        return s

    ctx: dict = {
        "b": b, "rep": rep, "status_draft": b.status != "accepted", "disclaimer": DISCLAIMER,
        "risk": _risk_style(style.RISK_STYLE, rep.overall_risk), "page_size": "A4", "icons_license": icons.LICENSE,
        "style": style, "rich": r.rich, "md": r.markdown,
    }
    ctx["meta_rows"] = [
        ("Case", b.case_id), ("Report version", f"v{b.version}"), ("Date", b.generated),
        ("Status", "Accepted by reviewer" if b.status == "accepted" else "Draft – pending human review"),
        ("Prepared by", f"{b.organisation} multi-agent system (AI-assisted)"),
        ("Evidence base", f"{b.counts.get('sources', 0)} archived sources · {b.counts.get('evidence', 0)} "
                          f"verified quotes · {len(b.cited_findings())} cited findings"),
    ]

    ctx["exec"] = {**section("exec", "Executive summary", "file-text"), "figures": figures_for("executive_summary")}

    glance = []
    if brief := b.brief:
        rows = [
            ("building", "Legal name", brief.subject_name), ("briefcase", "Entity type", brief.entity_type),
            ("map-pin", "Jurisdiction / HQ", " · ".join(x for x in (brief.jurisdiction, brief.headquarters) if x)),
            ("factory", "Industry", brief.industry), ("globe", "Website", brief.website),
            ("hash", "Identifiers", ", ".join(f"{i.scheme}: {i.value}" for i in brief.identifiers[:6])),
            ("tag", "Aliases", ", ".join(a.name for a in brief.aliases[:8])),
            ("network", "Related entities", "; ".join(f"{x.name} ({x.relation.replace('_', ' ')})"
                                                     for x in brief.related_entities[:8])),
        ]
        glance = [{"icon": i, "label": l, "value": v} for i, l, v in rows if v]
    ctx["glance"] = ({**section("glance", "Subject at a glance", "building"), "rows": glance,
                      "sources": ", ".join(b.brief.source_ids) if b.brief else ""} if glance else None)

    order = {"high": 0, "medium": 1, "low": 2}
    risks = sorted(rep.key_risks, key=lambda x: order.get(x.severity, 3))
    ctx["risks"] = ({**section("risks", "Key risks", "shield-exclamation-point"),
                     "rows": [{"k": k, "sev": _risk_style(style.SEVERITY_STYLE, k.severity, k.severity.title())}
                              for k in risks],
                     "figures": figures_for("key_risks")} if risks else None)

    ctx["sections"] = []
    for i, s in enumerate(rep.sections, 1):
        sec = section(f"s{i}", s.heading, icons.resolve(s.icon, s.heading))
        sec.update(prefix=f"s{i}", body=s.body, figures=figures_for(s.heading))
        ctx["sections"].append(sec)

    tl_figs = figures_for("timeline")
    ctx["timeline"] = ({**section("timeline", "Timeline", "calendar-clock"), "rows": rep.timeline,
                        "figures": tl_figs} if rep.timeline or tl_figs else None)
    ctx["gaps"] = (section("gaps", "Information gaps and limitations", "file-search")
                   if rep.information_gaps else None)

    findings = b.cited_findings()
    ctx["evidence"] = None
    if findings:
        items = []
        for f in findings:
            quotes = []
            for eid in f.evidence_ids:
                ev = b.evidence.get(eid)
                if ev is None:
                    continue
                text = " ".join(ev.quote.split())
                quotes.append({"ev": ev, "src": b.sources.get(ev.source_id),
                               "text": text[:500] + ("…" if len(text) > 500 else "")})
            items.append({"f": f, "quotes": quotes})
        ctx["evidence"] = {**section("appendix-a", "Appendix A – Evidence index", "badge-check"), "items": items}

    sources = b.used_sources()
    ctx["sources"] = ({**section("appendix-b", "Appendix B – Sources", "newspaper"), "rows": sources}
                      if sources else None)

    ctx["figures_appendix"] = None
    if b.figures:
        dps, seen = [], set()
        for fig in b.figures:
            for d in fig.datapoint_ids:
                dp = b.datapoints.get(d)
                if dp and d not in seen:
                    seen.add(d)
                    ev = b.evidence.get(dp.evidence_id)
                    dps.append({"d": dp, "value": f"{compact_number(dp.value)} {dp.unit}",
                                "source_id": ev.source_id if ev else ""})
        prov = []
        for fig in b.figures:
            asset = b.assets.get(fig.asset_id)
            prov.append({"fig": fig, "asset": asset, "credit": b.figure_credit(fig),
                         "kind": "chart produced in the analysis sandbox" if fig.origin == "sandbox"
                         else "chart rendered from verified data"})
        ctx["figures_appendix"] = {**section("appendix-c", "Appendix C – Data, figures and image credits", "image"),
                                   "figures": figures_for("appendix"), "datapoints": dps, "provenance": prov}

    c = b.counts
    models = sorted({m["model"] for m in b.models if m.get("model")})
    ctx["method"] = {**section("appendix-d", "Appendix D – Methodology and responsible-AI statement", "scale"),
                     "items": [
        "**Process.** A multi-agent workflow scoped the subject (research brief, confirmed by a human), "
        f"planned {c.get('tasks', 0)} research task(s), ran researcher ⇄ critic loops on public web sources, "
        "fact-checked the findings and drafted this report, which a human reviews before acceptance.",
        f"**Evidence discipline.** {c.get('sources', 0)} pages were archived; {c.get('evidence', 0)} verbatim quotes "
        "were recorded and verified against the archived text. Findings without verifiable quotes were discarded "
        f"({c.get('supported', 0)} supported, {c.get('partial', 0)} partially supported, {c.get('rejected', 0)} rejected "
        "by the fact-checker). Every citation [F#] links to Appendix A.",
        "**Figures.** Charts are rendered by deterministic code from verified datapoints and findings only "
        "(bars start at zero, single axis, labelled units); each figure lists its data and sources in Appendix C. "
        "Screenshots show the archived source with the quoted passage highlighted at capture time.",
        "**Images.** External images are limited to openly licensed Wikimedia Commons files with attribution; "
        "images of identifiable people are excluded by default.",
        "**Limitations.** Public sources only; no access to registries behind paywalls, court dockets or "
        "non-public information. Absence of adverse information is not evidence of absence. Language models "
        "can misread sources; material findings must be verified against primary records.",
        "**AI disclosure.** This document was generated by an AI-assisted system"
        + (f" (models: {', '.join(models)})" if models else "") + ". It is a preliminary screening tool and "
        "does not constitute legal, financial or investment advice.",
    ]}
    ctx["toc"] = toc
    return ctx


def build_html(bundle: ReportBundle, path: Path, *, page_size: str = "A4") -> Path:
    """Render the report page to ``path`` (images referenced relative to the case directory)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ctx = build_context(bundle, report_dir=path.parent)
    ctx["page_size"] = page_size
    ctx["css"] = Markup((TEMPLATES / "report.css").read_text("utf-8").replace("__PAGE_SIZE__", page_size))
    html = _env().get_template("report.html.j2").render(**ctx)
    path.write_text(html, "utf-8")
    return path


def block_texts(html: str) -> dict[str, str]:
    """Map ``data-block`` id -> plain text (used to re-anchor annotations and diff versions)."""
    from html.parser import HTMLParser

    BREAKS = {"p", "div", "td", "th", "li", "br", "figcaption", "tr", "h2", "h3", "section"}

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.stack: list[tuple[str, str | None]] = []
            self.out: dict[str, list[str]] = {}

        def _space(self):
            for _, block in reversed(self.stack):
                if block:
                    self.out.setdefault(block, []).append(" ")
                    break

        def handle_starttag(self, tag, attrs):
            if tag in BREAKS:
                self._space()
            if tag in ("img", "br", "meta", "link", "hr", "input"):
                return
            block = dict(attrs).get("data-block")
            self.stack.append((tag, block))

        def handle_endtag(self, tag):
            if tag in BREAKS:
                self._space()
            while self.stack:
                t, _ = self.stack.pop()
                if t == tag:
                    break

        def handle_data(self, data):
            for _, block in reversed(self.stack):
                if block:
                    self.out.setdefault(block, []).append(data)
                    break

    p = P()
    p.feed(html)
    return {k: " ".join("".join(v).split()) for k, v in p.out.items()}
