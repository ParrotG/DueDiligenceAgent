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

from .. import references as R
from . import icons, style
from .blocks import heading_text, parse_markdown, risk_order, split_row, table_rows
from .bundle import ReportBundle
from .citations import CITE, parse_group

TEMPLATES = Path(__file__).parent / "templates"

DISCLAIMER = (
    "Preliminary screening based solely on publicly available sources collected and analysed by an "
    "AI-assisted system. It is not legal, financial or investment advice. Allegations are reported as "
    "allegations. Verify material points with primary records before relying on them."
)

_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|\[(?!(?:1[89]|2[01])\d\d\])\d{1,4}(?:\s*[,;–-]\s*\d{1,4})*\](?!\()|`[^`]+`)")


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
        self.map = bundle.mapping()

    def cite_links(self, nums) -> Markup:
        """``[1, 4]`` with one link per reference (display numbers; data-ref = case number)."""
        pairs = sorted({(self.map[n], n) for n in nums if n in self.map})
        if not pairs:
            return Markup("")
        links = ", ".join(f'<a class="cite" href="#ref-{d}" data-ref="{n}">{d}</a>' for d, n in pairs)
        return Markup(f'<span class="cites">[{links}]</span>')

    def rich(self, text: str) -> Markup:
        out: list[str] = []
        for token in _INLINE.split(text or ""):
            if not token:
                continue
            if CITE.fullmatch(token):
                out.append(str(self.cite_links(parse_group(token[1:-1]))))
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

    def table(self, text: str, block_id: str) -> str:
        header, rows = table_rows(text)
        delim = split_row(text.strip().splitlines()[1])
        align = ["num" if d.endswith(":") and not d.startswith(":") else "" for d in delim] + [""] * len(header)
        numeric = re.compile(r"^[\s(–—-]*[-+]?[$€£¥]?\s?\d[\d,.\s]*%?\)?(?:\s*\[[\d,\s–-]+\])?$")
        for c in range(len(header)):  # right-align columns that hold numbers only
            vals = [r[c] for r in rows if r[c].strip()]
            if vals and all(numeric.match(v) for v in vals):
                align[c] = "num"

        def cell(tag: str, c: int, v: str) -> str:
            cls = f' class="{align[c]}"' if align[c] else ""
            return f"<{tag}{cls}>{self.rich(v)}</{tag}>"

        head = "".join(cell("th", c, v) for c, v in enumerate(header))
        body = "".join("<tr>" + "".join(cell("td", c, v) for c, v in enumerate(r)) + "</tr>" for r in rows)
        return (f'<table class="grid md" data-block="{block_id}"><thead><tr>{head}</tr></thead>'
                f"<tbody>{body}</tbody></table>")

    def markdown(self, text: str, prefix: str) -> Markup:
        """Paragraphs, lists, tables and sub-headings; each unit gets ``data-block="<prefix>.p<n>"``
        (numbering shared with local edits, see :mod:`.blocks`)."""
        html: list[str] = []
        for block in parse_markdown(text):
            if block.kind == "table":
                html += [self.table(u.text, f"{prefix}.p{u.n}") for u in block.units]
                continue
            if block.kind == "list":
                tag = "ol" if block.units and block.units[0].marker[:1].isdigit() else "ul"
                items = "".join(f'<li data-block="{prefix}.p{u.n}">{self.rich(u.text)}</li>' for u in block.units)
                html.append(f"<{tag}>{items}</{tag}>")
                continue
            if block.heading:
                html.append(f"<h3>{escape(heading_text(block.heading))}</h3>")
            for u in block.units:
                html.append(f'<p data-block="{prefix}.p{u.n}">{self.rich(u.text)}</p>')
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
        "style": style, "rich": r.rich, "md": r.markdown, "cite_links": r.cite_links,
    }
    c = b.counts
    ctx["meta_rows"] = [
        ("Case", b.case_id), ("Report version", f"v{b.version}"), ("Date", b.generated),
        ("Status", "Accepted by reviewer" if b.status == "accepted" else "Draft – pending human review"),
        ("Prepared by", f"{b.organisation} multi-agent system (AI-assisted)"),
        ("Evidence base", f"{c.get('sources', 0)} archived sources · {c.get('references', 0)} references "
                          f"({c.get('excerpts', 0)} excerpts) · {len(b.citation_order())} cited"),
    ]

    ctx["exec"] = {**section("exec", "Executive summary", "file-text"), "figures": figures_for("executive_summary")}

    glance = []
    if scope := b.scope:
        rows = [
            ("building", "Legal name", scope.subject_name), ("briefcase", "Entity type", scope.entity_type),
            ("map-pin", "Jurisdiction / HQ", " · ".join(x for x in (scope.jurisdiction, scope.headquarters) if x)),
            ("factory", "Industry", scope.industry), ("globe", "Website", scope.website),
            ("hash", "Identifiers", ", ".join(f"{i.scheme}: {i.value}" for i in scope.identifiers[:6])),
            ("tag", "Aliases", ", ".join(a.name for a in scope.aliases[:8])),
            ("network", "Related entities", "; ".join(f"{x.name} ({x.relation.replace('_', ' ')})"
                                                     for x in scope.related_entities[:8])),
        ]
        glance = [{"icon": i, "label": l, "value": v} for i, l, v in rows if v]
    ctx["glance"] = {**section("glance", "Subject at a glance", "building"), "rows": glance} if glance else None

    risks = [rep.key_risks[i] for i in risk_order(rep)]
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
    ctx["gaps"] = (section("gaps", "Unverified points and limitations", "file-search")
                   if rep.information_gaps else None)

    items = []
    for no, ref, src in b.cited():
        if src is None:
            continue
        primary = next((a.primary for a in reversed(ref.assessments) if a.primary is not None), None)
        tags = [src.site, src.tier.replace("_", " "), f"reliability: {R.reliability(ref)}"]
        if primary is not None:
            tags.append("primary source" if primary else "secondary source")
        excerpts = []
        for e in ref.excerpts[:3]:
            text = " ".join(e.text.split())
            excerpts.append({"text": text[:500] + ("…" if len(text) > 500 else ""), "page": e.page, "kind": e.kind})
        items.append({"no": no, "n": ref.n, "apa": R.apa(src), "tags": " · ".join(tags), "excerpts": excerpts,
                      "assessment": ref.assessments[-1].text if ref.assessments else ""})
    ctx["refs"] = ({**section("appendix-a", "Appendix A – References", "badge-check"), "items": items}
                   if items else None)

    ctx["questions"] = ({**section("appendix-b", "Appendix B – Questions examined", "list-checks"),
                         "rows": b.questions} if b.questions else None)

    ctx["figures_appendix"] = None
    if b.figures:
        prov = []
        for fig in b.figures:
            asset = b.assets.get(fig.asset_id)
            prov.append({"fig": fig, "asset": asset, "credit": b.figure_credit(fig),
                         "kind": "chart produced in the analysis sandbox" if fig.origin == "sandbox"
                         else "chart rendered from referenced data"})
        ctx["figures_appendix"] = {**section("appendix-c", "Appendix C – Figures and image credits", "image"),
                                   "figures": figures_for("appendix"), "provenance": prov}

    models = sorted({m["model"] for m in b.models if m.get("model")})
    ctx["method"] = {**section("appendix-d", "Appendix D – Methodology and responsible-AI statement", "scale"),
                     "items": [
        "**Process.** A clarify agent agreed the subject and the questions with the requester. A supervisor agent "
        f"then directed {c.get('tasks', 0)} research task(s), recorded observations, hypotheses and conclusions "
        f"({c.get('claims', 0)} claims) and tested the explanations that matter for the decision; a reviewer agent "
        f"challenged its reasoning ({c.get('reviews', 0)} review comments). A writer agent drafted this report, "
        "which a human reviews before acceptance.",
        f"**Evidence.** {c.get('sources', 0)} sources were archived; research agents recorded {c.get('references', 0)} "
        f"references with {c.get('excerpts', 0)} excerpts. Quoted excerpts were matched against the archived text; "
        "each reference carries an assessment of provenance, independence, consistency and timeliness. Citations "
        "[n] link to Appendix A. Conclusions that go beyond a single source are inferences drawn from the cited "
        "references and are worded with corresponding confidence.",
        "**Figures.** Charts are rendered by deterministic code; every charted value is checked against the "
        "reference it cites (bars start at zero, single axis, labelled units). Screenshots show the source page "
        "with the quoted passage highlighted at capture time.",
        "**Images.** External images are limited to openly licensed Wikimedia Commons files with attribution; "
        "images of identifiable people are excluded by default.",
        "**Limitations.** Public sources only; no access to registries behind paywalls, court dockets or "
        "non-public information. Absence of adverse information is not evidence of absence. Language models "
        "can misread sources; material points must be verified against primary records.",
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
