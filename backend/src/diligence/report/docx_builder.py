"""Word (.docx) report builder (python-docx) with a programmatic house template.

Layout: cover (risk badge, metadata, disclaimer) -> contents -> executive summary ->
subject at a glance -> key risks -> thematic sections (with figures) -> timeline ->
information gaps -> appendices (evidence index, sources, data & figure credits,
methodology / responsible-AI statement).

Citations ``[F#]`` become internal hyperlinks to the evidence index; evidence lines link to
the source list; sources link to their URLs. Figures carry numbered captions, a provenance
line and alt text (accessibility).
"""

from __future__ import annotations

import io
import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from . import icons, style
from .charts import compact_number
from .bundle import ReportBundle

CONTENT_WIDTH_CM = 16.6
DISCLAIMER = (
    "Preliminary screening based solely on publicly available sources collected and analysed by an "
    "AI-assisted system. It is not legal, financial or investment advice. Allegations are reported as "
    "allegations. Verify material points with primary records before relying on them."
)


def _rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color.lstrip("#").upper())


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# =========================================================================== OOXML helpers
class _Ids:
    bookmark = 100


def add_bookmark(paragraph, name: str) -> None:
    _Ids.bookmark += 1
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(_Ids.bookmark))
    start.set(qn("w:name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(_Ids.bookmark))
    paragraph._p.insert(0, start)
    paragraph._p.append(end)


def _run_props(run_el, *, size: float | None = None, color: str | None = None, bold: bool = False,
               italic: bool = False, underline: bool = False) -> None:
    rpr = OxmlElement("w:rPr")
    if bold:
        rpr.append(OxmlElement("w:b"))
    if italic:
        rpr.append(OxmlElement("w:i"))
    if color:
        c = OxmlElement("w:color")
        c.set(qn("w:val"), color.lstrip("#"))
        rpr.append(c)
    if size:
        sz = OxmlElement("w:sz")
        sz.set(qn("w:val"), str(int(size * 2)))
        rpr.append(sz)
    if underline:
        u = OxmlElement("w:u")
        u.set(qn("w:val"), "single")
        rpr.append(u)
    run_el.append(rpr)


def _hyperlink(paragraph, text: str, *, anchor: str = "", url: str = "", size: float | None = None,
               color: str = style.ACCENT, bold: bool = False, underline: bool = False) -> None:
    link = OxmlElement("w:hyperlink")
    if anchor:
        link.set(qn("w:anchor"), anchor)
    else:
        r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
        link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    _run_props(run, size=size, color=color, bold=bold, underline=underline)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _field(paragraph, instr: str, placeholder: str = "", size: float | None = None) -> None:
    def fld(kind):
        r = OxmlElement("w:r")
        if size:
            _run_props(r, size=size, color=style.INK_2)
        f = OxmlElement("w:fldChar")
        f.set(qn("w:fldCharType"), kind)
        r.append(f)
        return r

    paragraph._p.append(fld("begin"))
    r = OxmlElement("w:r")
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = f" {instr} "
    r.append(it)
    paragraph._p.append(r)
    paragraph._p.append(fld("separate"))
    if placeholder:
        run = paragraph.add_run(placeholder)
        if size:
            run.font.size = Pt(size)
    paragraph._p.append(fld("end"))


def _shade(cell, hex_color: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color.lstrip("#"))
    tcpr.append(shd)


def _table_borders(table, color: str = "D9D9D9", inside: bool = True) -> None:
    tblpr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        visible = inside or edge in ("top", "bottom")
        el.set(qn("w:val"), "single" if visible and edge not in ("left", "right", "insideV") else "nil")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), color)
        borders.append(el)
    tblpr.append(borders)


def _cell_margins(table, top=60, bottom=60, left=100, right=100) -> None:
    tblpr = table._tbl.tblPr
    mar = OxmlElement("w:tblCellMar")
    for edge, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:w"), str(v))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tblpr.append(mar)


def _repeat_header(row) -> None:
    trpr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    trpr.append(el)


def _no_split(row) -> None:
    trpr = row._tr.get_or_add_trPr()
    trpr.append(OxmlElement("w:cantSplit"))


def _col_widths(table, widths_cm: list[float]) -> None:
    """Fixed column widths (cell widths for Word, grid + table width for LibreOffice)."""
    table.autofit = False
    tblpr = table._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblpr.append(layout)
    tblw = tblpr.find(qn("w:tblW"))
    if tblw is None:
        tblw = OxmlElement("w:tblW")
        tblpr.append(tblw)
    tblw.set(qn("w:type"), "dxa")
    tblw.set(qn("w:w"), str(int(sum(widths_cm) * 567)))
    for col, w in zip(table._tbl.tblGrid.findall(qn("w:gridCol")), widths_cm):
        col.set(qn("w:w"), str(int(w * 567)))
    for row in table.rows:
        for cell, w in zip(row.cells, widths_cm):
            cell.width = Cm(w)


def _alt_text(inline_shape, text: str, title: str = "") -> None:
    doc_pr = inline_shape._inline.docPr
    doc_pr.set("descr", text[:1000])
    if title:
        doc_pr.set("title", title[:200])


def _update_fields_on_open(doc) -> None:
    settings = doc.settings.element
    el = OxmlElement("w:updateFields")
    el.set(qn("w:val"), "true")
    settings.append(el)


# =========================================================================== builder
_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|\[F\d+\]|\[S\d+\]|`[^`]+`)")
_LIST = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


class DocxBuilder:
    def __init__(self, bundle: ReportBundle):
        self.b = bundle
        self.doc = Document()
        self.figure_no = 0
        self.headings: list[str] = []
        self._setup()

    # ---------------------------------------------------------------- setup
    def _setup(self) -> None:
        doc = self.doc
        sec = doc.sections[0]
        sec.orientation = WD_ORIENT.PORTRAIT
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.2)
        sec.top_margin, sec.bottom_margin = Cm(2.2), Cm(2.0)
        sec.header_distance = sec.footer_distance = Cm(1.0)
        sec.different_first_page_header_footer = True

        st = doc.styles
        normal = st["Normal"]
        normal.font.name = style.BODY_FONT
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), style.BODY_FONT)
        normal.font.size = Pt(10.5)
        normal.font.color.rgb = _rgb(style.INK)
        pf = normal.paragraph_format
        pf.space_after = Pt(6)
        pf.line_spacing = 1.15

        for name, size, color, before, after in (
            ("Title", 26, style.ACCENT, 0, 6), ("Heading 1", 16, style.ACCENT, 18, 6),
            ("Heading 2", 12.5, style.INK, 12, 4), ("Heading 3", 11, style.INK, 10, 3),
        ):
            s = st[name]
            s.font.name = style.BODY_FONT
            rpr = s.element.get_or_add_rPr()
            fonts = rpr.find(qn("w:rFonts"))
            if fonts is None:
                fonts = OxmlElement("w:rFonts")
                rpr.append(fonts)
            for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
                fonts.set(qn(attr), style.BODY_FONT)
            for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                fonts.attrib.pop(qn(attr), None)
            s.font.size = Pt(size)
            s.font.bold = True
            s.font.italic = False
            s.font.color.rgb = _rgb(color)
            s.paragraph_format.space_before = Pt(before)
            s.paragraph_format.space_after = Pt(after)
            s.paragraph_format.keep_with_next = True
        title_ppr = st["Title"].element.get_or_add_pPr()
        for b in title_ppr.findall(qn("w:pBdr")):  # default Title style has a bottom rule
            title_ppr.remove(b)

        cap = st["Caption"] if "Caption" in [s.name for s in st] else st.add_style("Caption", WD_STYLE_TYPE.PARAGRAPH)
        cap.font.name = style.BODY_FONT
        cap.font.size = Pt(9)
        cap.font.italic = False
        cap.font.bold = False
        cap.font.color.rgb = _rgb(style.INK_2)
        cap.paragraph_format.space_after = Pt(12)

        small = st.add_style("Small", WD_STYLE_TYPE.PARAGRAPH)
        small.base_style = normal
        small.font.size = Pt(8.5)
        small.font.color.rgb = _rgb(style.INK_2)
        small.paragraph_format.space_after = Pt(2)

        quote = st.add_style("Evidence Quote", WD_STYLE_TYPE.PARAGRAPH)
        quote.base_style = normal
        quote.font.size = Pt(9)
        quote.paragraph_format.left_indent = Cm(0.6)
        quote.paragraph_format.space_after = Pt(3)

        toc = st["TOC Heading"] if "TOC Heading" in [s.name for s in st] else None
        if toc is None:
            toc1 = st.add_style("TOC 1", WD_STYLE_TYPE.PARAGRAPH)
            toc1.base_style = normal
        self._header_footer(sec)
        _update_fields_on_open(doc)
        core = doc.core_properties
        core.title = self.b.report.title
        core.subject = f"Preliminary due-diligence brief: {self.b.report.subject}"
        core.author = f"{self.b.organisation} (AI-assisted)"
        core.keywords = "due diligence; AI-generated; preliminary screening"
        core.comments = "Generated by DiligenceBrief. Verify material findings with primary records."

    def _header_footer(self, sec) -> None:
        hp = sec.header.paragraphs[0]
        hp.text = ""
        r = hp.add_run(f"{self.b.report.subject}  ·  Preliminary due-diligence brief")
        r.font.size, r.font.color.rgb = Pt(8.5), _rgb(style.INK_2)
        fp = sec.footer.paragraphs[0]
        fp.text = ""
        r = fp.add_run(f"{'Draft – pending human review' if self.b.status != 'accepted' else 'Reviewed'}"
                       f"  ·  AI-assisted, verify before reliance  ·  Page ")
        r.font.size, r.font.color.rgb = Pt(8.5), _rgb(style.INK_2)
        _field(fp, "PAGE", "1", size=8.5)
        r = fp.add_run(" of ")
        r.font.size, r.font.color.rgb = Pt(8.5), _rgb(style.INK_2)
        _field(fp, "NUMPAGES", "1", size=8.5)

    # --------------------------------------------------------------- inline text
    def _rich(self, paragraph, text: str) -> None:
        for token in _INLINE.split(text):
            if not token:
                continue
            if re.fullmatch(r"\[F\d+\]", token):
                fid = token[1:-1]
                if fid in self.b.findings:
                    _hyperlink(paragraph, token, anchor=fid, size=8.5)
                continue
            if re.fullmatch(r"\[S\d+\]", token):
                _hyperlink(paragraph, token, anchor=token[1:-1], size=8.5)
                continue
            if token.startswith("**") and token.endswith("**"):
                paragraph.add_run(token[2:-2]).bold = True
            elif token.startswith("`") and token.endswith("`"):
                paragraph.add_run(token[1:-1]).font.name = "Consolas"
            elif token.startswith("*") and token.endswith("*") and len(token) > 2:
                paragraph.add_run(token[1:-1]).italic = True
            else:
                paragraph.add_run(token)

    def _markdown(self, text: str) -> None:
        """Paragraphs, bullet / numbered lists, bold / italic, citations (Markdown subset)."""
        for block in re.split(r"\n\s*\n", (text or "").strip()):
            lines = [ln for ln in block.splitlines() if ln.strip()]
            if not lines:
                continue
            if all(_LIST.match(ln) for ln in lines):
                numbered = bool(re.match(r"^\s*\d", lines[0]))
                for ln in lines:
                    p = self.doc.add_paragraph(style="List Number" if numbered else "List Bullet")
                    self._rich(p, _LIST.sub("", ln, count=1))
                continue
            heading = re.match(r"^#{2,4}\s+(.*)", lines[0])
            if heading:
                self.doc.add_heading(heading.group(1).strip(), level=2)
                lines = lines[1:]
                if not lines:
                    continue
            p = self.doc.add_paragraph()
            self._rich(p, " ".join(ln.strip() for ln in lines))

    # ------------------------------------------------------------------ pieces
    def _heading(self, text: str, level: int = 1, icon: str = "", bookmark: str = "") -> None:
        h = self.doc.add_heading(level=level)
        if icon and (png := icons.png(icon, style.ACCENT, 96)):
            h.add_run().add_picture(io.BytesIO(png), width=Cm(0.55 if level == 1 else 0.45))
            h.add_run("  ")
        h.add_run(text)
        if bookmark:
            add_bookmark(h, bookmark)
        if level == 1:
            self.headings.append(text)

    def _badge(self, level_key: str, table_style: dict, label_prefix: str = "OVERALL RISK", width_cm: float = 8.5):
        color, icon_name, label = table_style.get(level_key, ("#9c9c9c", "circle-question-mark", level_key.upper()))
        text_color = style.INK if _luminance(color) > 0.55 else "#ffffff"
        t = self.doc.add_table(rows=1, cols=1)
        t.alignment = WD_TABLE_ALIGNMENT.LEFT
        _cell_margins(t, 120, 120, 180, 180)
        cell = t.cell(0, 0)
        _col_widths(t, [width_cm])
        _shade(cell, color)
        p = cell.paragraphs[0]
        if png := icons.png(icon_name, text_color, 96, 2.25):
            p.add_run().add_picture(io.BytesIO(png), width=Cm(0.6))
            p.add_run("  ")
        r = p.add_run(f"{label_prefix}: {label}")
        r.bold, r.font.size, r.font.color.rgb = True, Pt(13), _rgb(text_color)
        return t

    def _severity_cell(self, cell, severity: str) -> None:
        color, icon_name, label = style.SEVERITY_STYLE.get(severity, ("#9c9c9c", "info", severity.title()))
        text_color = style.INK if _luminance(color) > 0.55 else "#ffffff"
        _shade(cell, color)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if png := icons.png(icon_name, text_color, 64, 2.25):
            p.add_run().add_picture(io.BytesIO(png), width=Cm(0.42))
            p.add_run(" ")
        r = p.add_run(label)
        r.bold, r.font.size, r.font.color.rgb = True, Pt(9), _rgb(text_color)

    def _figure(self, fig) -> None:
        path: Path = self.b.figure_path(fig)
        if not path.is_file():
            return
        self.figure_no += 1
        from PIL import Image

        with Image.open(path) as im:
            w, h = im.size
        if fig.kind in ("reference_image",):
            width = min(10.0, CONTENT_WIDTH_CM)
        else:
            width = CONTENT_WIDTH_CM if fig.kind != "ownership_structure" else min(CONTENT_WIDTH_CM, 14.0)
        max_h = 12.5
        if h / w * width > max_h:
            width = max_h * w / h
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.keep_with_next = True
        p.paragraph_format.space_before = Pt(6)
        shape = p.add_run().add_picture(str(path), width=Cm(width))
        _alt_text(shape, fig.alt_text or fig.caption or fig.title, fig.title)
        cap = self.doc.add_paragraph(style="Caption")
        add_bookmark(cap, fig.id)
        r = cap.add_run(f"Figure {self.figure_no}. ")
        r.bold, r.font.color.rgb = True, _rgb(style.INK)
        self._rich(cap, fig.caption or fig.title)
        r = cap.add_run(f"  Source: {self.b.figure_credit(fig)}.")
        r.font.size = Pt(8)

    def _figures_for(self, key: str) -> None:
        for fig in self.b.figures_for(key):
            self._figure(fig)

    # ------------------------------------------------------------------ sections
    def cover(self) -> None:
        b, rep = self.b, self.b.report
        p = self.doc.add_paragraph()
        p.paragraph_format.space_before = Pt(40)
        r = p.add_run(b.organisation.upper() + "  ·  PRELIMINARY DUE-DILIGENCE BRIEF")
        r.font.size, r.bold, r.font.color.rgb = Pt(9), True, _rgb(style.INK_2)
        self.doc.add_paragraph(rep.title, style="Title")
        p = self.doc.add_paragraph()
        r = p.add_run(rep.subject)
        r.font.size, r.font.color.rgb = Pt(14), _rgb(style.INK)
        if b.brief and b.brief.investigation_purpose:
            p = self.doc.add_paragraph()
            r = p.add_run(f"Purpose: {b.brief.investigation_purpose}")
            r.font.size, r.font.color.rgb = Pt(10.5), _rgb(style.INK_2)
        self.doc.add_paragraph().paragraph_format.space_after = Pt(18)
        self._badge(rep.overall_risk, style.RISK_STYLE)
        self.doc.add_paragraph().paragraph_format.space_after = Pt(12)

        meta = [
            ("Case", b.case_id), ("Report version", f"v{b.version}"), ("Date", b.generated),
            ("Status", "Accepted by reviewer" if b.status == "accepted" else "Draft – pending human review"),
            ("Prepared by", f"{b.organisation} multi-agent system (AI-assisted)"),
            ("Evidence base", f"{b.counts.get('sources', 0)} archived sources · {b.counts.get('evidence', 0)} "
                              f"verified quotes · {len(b.cited_findings())} cited findings"),
        ]
        t = self.doc.add_table(rows=len(meta), cols=2)
        _table_borders(t, inside=True)
        _cell_margins(t)
        for row, (k, v) in zip(t.rows, meta):
            row.cells[0].paragraphs[0].add_run(k).bold = True
            row.cells[1].paragraphs[0].add_run(v)
        _col_widths(t, [4.0, 12.6])
        self.doc.add_paragraph().paragraph_format.space_after = Pt(24)

        box = self.doc.add_table(rows=1, cols=1)
        _cell_margins(box, 140, 140, 180, 180)
        cell = box.cell(0, 0)
        _col_widths(box, [CONTENT_WIDTH_CM])
        _shade(cell, style.ACCENT_SOFT)
        p = cell.paragraphs[0]
        if png := icons.png("shield-exclamation-point", style.ACCENT, 64):
            p.add_run().add_picture(io.BytesIO(png), width=Cm(0.45))
            p.add_run("  ")
        p.add_run("Important notice").bold = True
        p2 = cell.add_paragraph(DISCLAIMER)
        p2.runs[0].font.size = Pt(9)
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    def contents(self, headings: list[str]) -> None:
        p = self.doc.add_paragraph()
        r = p.add_run("Contents")
        r.bold, r.font.size, r.font.color.rgb = True, Pt(16), _rgb(style.ACCENT)
        # TOC field with cached entries (Word refreshes on open; LibreOffice updates during PDF export)
        first = self.doc.add_paragraph(style="TOC 1" if "TOC 1" in [s.name for s in self.doc.styles] else None)
        first._p.append(_fld_char("begin"))
        instr = OxmlElement("w:r")
        it = OxmlElement("w:instrText")
        it.set(qn("xml:space"), "preserve")
        it.text = ' TOC \\o "1-1" \\h \\z \\u '
        instr.append(it)
        first._p.append(instr)
        first._p.append(_fld_char("separate"))
        entries = headings or ["Executive summary"]
        first.add_run(entries[0])
        last = first
        for h in entries[1:]:
            last = self.doc.add_paragraph(h, style=first.style)
        last._p.append(_fld_char("end"))
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    def executive_summary(self) -> None:
        self._heading("Executive summary", icon="file-text")
        self._badge(self.b.report.overall_risk, style.RISK_STYLE, width_cm=8.5)
        self.doc.add_paragraph().paragraph_format.space_after = Pt(2)
        self._markdown(self.b.report.executive_summary)
        self._figures_for("executive_summary")

    def at_a_glance(self) -> None:
        brief = self.b.brief
        if brief is None:
            return
        rows = [
            ("building", "Legal name", brief.subject_name), ("briefcase", "Entity type", brief.entity_type),
            ("map-pin", "Jurisdiction / HQ", " · ".join(x for x in (brief.jurisdiction, brief.headquarters) if x)),
            ("factory", "Industry", brief.industry), ("globe", "Website", brief.website),
            ("hash", "Identifiers", ", ".join(f"{i.scheme}: {i.value}" for i in brief.identifiers[:6])),
            ("tag", "Aliases", ", ".join(a.name for a in brief.aliases[:8])),
            ("network", "Related entities", "; ".join(f"{r.name} ({r.relation.replace('_', ' ')})"
                                                     for r in brief.related_entities[:8])),
        ]
        rows = [r for r in rows if r[2]]
        if not rows:
            return
        self._heading("Subject at a glance", icon="building")
        t = self.doc.add_table(rows=len(rows), cols=2)
        _table_borders(t)
        _cell_margins(t)
        for row, (icon_name, label, value) in zip(t.rows, rows):
            _shade(row.cells[0], "#f6f8fb")
            p = row.cells[0].paragraphs[0]
            if png := icons.png(icon_name if icons.exists(icon_name) else "info", style.ACCENT, 64):
                p.add_run().add_picture(io.BytesIO(png), width=Cm(0.4))
                p.add_run("  ")
            p.add_run(label).bold = True
            row.cells[1].paragraphs[0].add_run(value)
            _no_split(row)
        _col_widths(t, [4.6, 12.0])
        p = self.doc.add_paragraph(style="Small")
        p.add_run(f"Profile from the scoping stage (sources {', '.join(brief.source_ids) or '-'}); "
                  "identity details should be confirmed against registry records.")

    def key_risks(self) -> None:
        risks = self.b.report.key_risks
        if not risks:
            return
        self._heading("Key risks", icon="shield-exclamation-point")
        t = self.doc.add_table(rows=1, cols=3)
        _table_borders(t)
        _cell_margins(t)
        hdr = t.rows[0]
        for cell, text in zip(hdr.cells, ("Severity", "Risk", "Evidence")):
            _shade(cell, style.ACCENT)
            r = cell.paragraphs[0].add_run(text)
            r.bold, r.font.color.rgb, r.font.size = True, _rgb("#ffffff"), Pt(9.5)
        _repeat_header(hdr)
        order = {"high": 0, "medium": 1, "low": 2}
        for k in sorted(risks, key=lambda x: order.get(x.severity, 3)):
            row = t.add_row()
            _no_split(row)
            self._severity_cell(row.cells[0], k.severity)
            p = row.cells[1].paragraphs[0]
            p.add_run(k.title).bold = True
            p2 = row.cells[1].add_paragraph()
            self._rich(p2, k.description)
            p3 = row.cells[2].paragraphs[0]
            for i, fid in enumerate(k.finding_ids):
                if i:
                    p3.add_run(" ")
                _hyperlink(p3, f"[{fid}]", anchor=fid, size=8.5)
        _col_widths(t, [2.6, 11.4, 2.6])
        self.doc.add_paragraph()
        self._figures_for("key_risks")

    def sections(self) -> None:
        for s in self.b.report.sections:
            self._heading(s.heading, icon=icons.resolve(s.icon, s.heading))
            self._markdown(s.body)
            self._figures_for(s.heading)

    def timeline(self) -> None:
        tl = self.b.report.timeline
        figs = self.b.figures_for("timeline")
        if not tl and not figs:
            return
        self._heading("Timeline", icon="calendar-clock")
        for fig in figs:
            self._figure(fig)
        if tl:
            t = self.doc.add_table(rows=1, cols=3)
            _table_borders(t)
            _cell_margins(t)
            for cell, text in zip(t.rows[0].cells, ("Date", "Event", "Evidence")):
                _shade(cell, "#f6f8fb")
                cell.paragraphs[0].add_run(text).bold = True
            _repeat_header(t.rows[0])
            for e in tl:
                row = t.add_row()
                _no_split(row)
                row.cells[0].paragraphs[0].add_run(e.date).bold = True
                self._rich(row.cells[1].paragraphs[0], e.event)
                p = row.cells[2].paragraphs[0]
                for i, fid in enumerate(e.finding_ids):
                    if i:
                        p.add_run(" ")
                    _hyperlink(p, f"[{fid}]", anchor=fid, size=8.5)
            _col_widths(t, [2.8, 11.2, 2.6])

    def gaps(self) -> None:
        if not self.b.report.information_gaps:
            return
        self._heading("Information gaps and limitations", icon="file-search")
        for g in self.b.report.information_gaps:
            self._rich(self.doc.add_paragraph(style="List Bullet"), g)

    # ------------------------------------------------------------------ appendices
    def appendix_evidence(self) -> None:
        findings = self.b.cited_findings()
        if not findings:
            return
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        self._heading("Appendix A – Evidence index", icon="badge-check")
        p = self.doc.add_paragraph(style="Small")
        p.add_run("Each finding cited in this report with its verified verbatim quotes. Quotes were matched "
                  "against the archived source text; findings were then checked by a fact-checking agent.")
        for f in findings:
            p = self.doc.add_paragraph()
            p.paragraph_format.keep_with_next = True
            p.paragraph_format.space_before = Pt(8)
            r = p.add_run(f.id)
            r.bold, r.font.color.rgb = True, _rgb(style.ACCENT)
            add_bookmark(p, f.id)
            meta = p.add_run(f"  ·  {f.status} · {f.confidence} confidence · {f.kind}"
                             + (" · risk flag" if f.risk_flag else ""))
            meta.font.size, meta.font.color.rgb = Pt(8.5), _rgb(style.INK_2)
            self.doc.add_paragraph(f.statement).paragraph_format.space_after = Pt(2)
            for eid in f.evidence_ids:
                ev = self.b.evidence.get(eid)
                if ev is None:
                    continue
                src = self.b.sources.get(ev.source_id)
                q = self.doc.add_paragraph(style="Evidence Quote")
                _hyperlink(q, f"[{ev.source_id}]", anchor=ev.source_id, size=8.5)
                if src:
                    meta = q.add_run(f" {src.site} ({src.tier}): ")
                    meta.font.size, meta.font.color.rgb = Pt(8.5), _rgb(style.INK_2)
                text = " ".join(ev.quote.split())
                q.add_run(f"“{text[:500]}{'…' if len(text) > 500 else ''}”").italic = True
            if f.verifier_note:
                v = self.doc.add_paragraph(style="Small")
                v.paragraph_format.left_indent = Cm(0.6)
                v.add_run("Fact-check: ").bold = True
                v.add_run(f.verifier_note)

    def appendix_sources(self) -> None:
        sources = self.b.used_sources()
        if not sources:
            return
        self._heading("Appendix B – Sources", icon="newspaper")
        t = self.doc.add_table(rows=1, cols=3)
        _table_borders(t)
        _cell_margins(t)
        for cell, text in zip(t.rows[0].cells, ("ID", "Source", "Dates")):
            _shade(cell, "#f6f8fb")
            cell.paragraphs[0].add_run(text).bold = True
        _repeat_header(t.rows[0])
        for s in sources:
            row = t.add_row()
            _no_split(row)
            p = row.cells[0].paragraphs[0]
            p.add_run(s.id).bold = True
            add_bookmark(p, s.id)
            p = row.cells[1].paragraphs[0]
            p.add_run(s.title or s.final_url)
            p2 = row.cells[1].add_paragraph(style="Small")
            p2.add_run(f"{s.site} · {s.tier.replace('_', ' ')} · ")
            _hyperlink(p2, s.final_url[:90] + ("…" if len(s.final_url) > 90 else ""), url=s.final_url, size=8.5)
            p = row.cells[2].paragraphs[0]
            r = p.add_run((f"Published {s.published[:10]}\n" if s.published else "") + f"Accessed {s.fetched_at[:10]}")
            r.font.size = Pt(8.5)
        _col_widths(t, [1.4, 11.8, 3.4])

    def appendix_figures(self) -> None:
        figs = self.b.figures
        appendix_figs = self.b.figures_for("appendix")
        dps = [self.b.datapoints[d] for f in figs for d in f.datapoint_ids if d in self.b.datapoints]
        if not figs:
            return
        self._heading("Appendix C – Data, figures and image credits", icon="image")
        for fig in appendix_figs:
            self._figure(fig)
        if dps:
            self.doc.add_heading("Quantitative data used in charts", level=2)
            t = self.doc.add_table(rows=1, cols=5)
            _table_borders(t)
            _cell_margins(t)
            for cell, text in zip(t.rows[0].cells, ("ID", "Metric", "Period", "Value", "Evidence")):
                _shade(cell, "#f6f8fb")
                cell.paragraphs[0].add_run(text).bold = True
            _repeat_header(t.rows[0])
            seen = set()
            for d in dps:
                if d.id in seen:
                    continue
                seen.add(d.id)
                row = t.add_row()
                vals = (d.id, f"{d.metric}" + (f" ({d.entity})" if d.entity else ""), d.period,
                        f"{compact_number(d.value)} {d.unit}")
                for cell, v in zip(row.cells, vals):
                    cell.paragraphs[0].add_run(v).font.size = Pt(9)
                ev = self.b.evidence.get(d.evidence_id)
                p = row.cells[4].paragraphs[0]
                r = p.add_run(d.evidence_id + " ")
                r.font.size = Pt(9)
                if ev:
                    _hyperlink(p, f"[{ev.source_id}]", anchor=ev.source_id, size=8.5)
            _col_widths(t, [1.3, 5.6, 2.6, 4.0, 3.1])
        self.doc.add_heading("Figure provenance", level=2)
        for fig in figs:
            p = self.doc.add_paragraph(style="List Bullet")
            r = p.add_run(f"{fig.id} – {fig.title}: ")
            r.bold = True
            asset = self.b.assets.get(fig.asset_id)
            if asset:
                p.add_run(f"{asset.attribution or asset.title}. Licence: {asset.license}. ")
                if asset.page_url:
                    _hyperlink(p, "File page", url=asset.page_url, size=9)
            else:
                kind = "chart rendered from verified data" if fig.origin != "sandbox" else "chart produced in the analysis sandbox"
                p.add_run(f"{kind}; {self.b.figure_credit(fig)}.")
            if fig.review:
                v = self.doc.add_paragraph(style="Small")
                v.paragraph_format.left_indent = Cm(0.6)
                v.add_run("Review: ").bold = True
                v.add_run(fig.review[:400])

    def appendix_method(self) -> None:
        b = self.b
        self._heading("Appendix D – Methodology and responsible-AI statement", icon="scale")
        c = b.counts
        models = sorted({m["model"] for m in b.models if m.get("model")})
        items = [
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
        ]
        for it in items:
            self._rich(self.doc.add_paragraph(style="List Bullet"), it)
        p = self.doc.add_paragraph(style="Small")
        p.add_run(f"Icons: {icons.LICENSE}.")

    # ------------------------------------------------------------------ build
    def build(self) -> Document:
        rep = self.b.report
        planned = ["Executive summary"]
        if self.b.brief:
            planned.append("Subject at a glance")
        if rep.key_risks:
            planned.append("Key risks")
        planned += [s.heading for s in rep.sections]
        if rep.timeline or self.b.figures_for("timeline"):
            planned.append("Timeline")
        if rep.information_gaps:
            planned.append("Information gaps and limitations")
        if self.b.cited_findings():
            planned.append("Appendix A – Evidence index")
        if self.b.used_sources():
            planned.append("Appendix B – Sources")
        if self.b.figures:
            planned.append("Appendix C – Data, figures and image credits")
        planned.append("Appendix D – Methodology and responsible-AI statement")
        self.cover()
        self.contents(planned)
        self.executive_summary()
        self.at_a_glance()
        self.key_risks()
        self.sections()
        self.timeline()
        self.gaps()
        self.appendix_evidence()
        self.appendix_sources()
        self.appendix_figures()
        self.appendix_method()
        return self.doc


def _fld_char(kind: str):
    r = OxmlElement("w:r")
    f = OxmlElement("w:fldChar")
    f.set(qn("w:fldCharType"), kind)
    r.append(f)
    return r


def build_docx(bundle: ReportBundle, path: Path) -> Path:
    doc = DocxBuilder(bundle).build()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path
