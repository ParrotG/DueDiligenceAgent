"""PDF text extraction and page rendering.

Text: docling's *native* PDF pipeline (``docling-slim[format-pdf]``: docling-parse, no layout /
OCR / table models, no torch). It returns every text line with its page and bounding box; we
rebuild a layout-preserving text per page – lines are grouped into rows by their vertical
position and ordered left to right, wide horizontal gaps are kept as column gaps – so that table
rows of financial statements stay on one line. Each page starts with a ``[Page N]`` marker,
which the page tools (``read_pdf_pages``, ``view_pdf_page``) and quote locators rely on.

Scanned PDFs have no text layer; agents can look at such pages with ``view_pdf_page`` (vision).
``pypdf`` is the fallback when docling is unavailable or fails.
"""

from __future__ import annotations

import io
import logging
import re
import threading
from dataclasses import dataclass

log = logging.getLogger(__name__)

PAGE_MARKER = re.compile(r"^\[Page (\d+)\]$", re.MULTILINE)
_lock = threading.Lock()
_converter = None


@dataclass
class PdfText:
    text: str              # page-marked layout text
    pages: int             # pages in the document
    title: str
    engine: str            # docling | pypdf


def page_marker(n: int) -> str:
    return f"[Page {n}]"


# --------------------------------------------------------------------------- docling
def _docling_converter():
    global _converter
    if _converter is None:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import NativePdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling.pipeline.native_pdf_pipeline import NativePdfPipeline

        opts = NativePdfPipelineOptions(generate_page_images=False, generate_picture_images=False)
        _converter = DocumentConverter(format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_cls=NativePdfPipeline, pipeline_options=opts)})
    return _converter


@dataclass
class _Cell:
    left: float
    right: float
    top: float
    bottom: float
    text: str


def _layout_page(cells: list[_Cell]) -> str:
    """Rows of cells (top to bottom), each row left to right with column gaps preserved."""
    cells = [c for c in cells if c.text.strip()]
    if not cells:
        return ""
    cells.sort(key=lambda c: (-c.top, c.left))
    rows: list[list[_Cell]] = []
    for c in cells:
        h = max(1.0, c.top - c.bottom)
        if rows:
            ref = rows[-1][0]
            # same row when the vertical centres are within half a line height
            if abs((ref.top + ref.bottom) / 2 - (c.top + c.bottom) / 2) <= 0.5 * max(h, ref.top - ref.bottom):
                rows[-1].append(c)
                continue
        rows.append([c])
    lines: list[str] = []
    prev_bottom = None
    for row in rows:
        row.sort(key=lambda c: c.left)
        heights = [max(1.0, c.top - c.bottom) for c in row]
        line_h = sorted(heights)[len(heights) // 2]
        top = max(c.top for c in row)
        if prev_bottom is not None and prev_bottom - top > 1.2 * line_h:
            lines.append("")                   # paragraph gap
        parts: list[str] = []
        last_right = None
        for c in row:
            if last_right is not None:
                gap = c.left - last_right
                parts.append("   " if gap > 1.5 * line_h else " ")
            parts.append(" ".join(c.text.split()))
            last_right = c.right
        lines.append("".join(parts))
        prev_bottom = min(c.bottom for c in row)
    return "\n".join(lines)


def _docling_text(body: bytes, max_pages: int) -> PdfText:
    from docling.datamodel.base_models import DocumentStream

    with _lock:  # the converter is shared; conversions are fast (no models)
        result = _docling_converter().convert(
            DocumentStream(name="document.pdf", stream=io.BytesIO(body)),
            max_num_pages=max_pages, raises_on_error=True,
        )
    doc = result.document
    pages: dict[int, list[_Cell]] = {}
    for item, _level in doc.iterate_items():
        text = getattr(item, "text", "") or ""
        for prov in getattr(item, "prov", None) or []:
            b = prov.bbox
            if b.coord_origin.name != "BOTTOMLEFT":
                h = doc.pages[prov.page_no].size.height if prov.page_no in doc.pages else 0
                b = b.to_bottom_left_origin(page_height=h)
            pages.setdefault(prov.page_no, []).append(_Cell(b.l, b.r, b.t, b.b, text))
            break
    count = len(doc.pages) or (max(pages) if pages else 0)
    out = []
    for n in range(1, count + 1):
        out.append(page_marker(n))
        out.append(_layout_page(pages.get(n, [])) or "(no text layer on this page – use view_pdf_page)")
        out.append("")
    title = (doc.name or "").strip()
    if title in ("document", "document.pdf"):
        title = ""
    return PdfText("\n".join(out).strip(), count, title, "docling")


# --------------------------------------------------------------------------- pypdf
def _pypdf_text(body: bytes, max_pages: int, max_chars: int) -> PdfText:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(body))
    out, size = [], 0
    for i, page in enumerate(reader.pages[:max_pages], 1):
        text = page.extract_text() or ""
        out += [page_marker(i), text or "(no text layer on this page – use view_pdf_page)", ""]
        size += len(text)
        if size > max_chars:
            break
    title = (reader.metadata.title if reader.metadata else "") or ""
    return PdfText("\n".join(out).strip(), len(reader.pages), str(title), "pypdf")


def extract_text(body: bytes, *, engine: str = "docling", max_pages: int = 400, max_chars: int = 1_500_000) -> PdfText:
    if engine == "docling":
        try:
            return _docling_text(body, max_pages)
        except Exception as exc:  # noqa: BLE001 - fall back to pypdf
            log.info("docling failed (%s); falling back to pypdf", exc)
    return _pypdf_text(body, max_pages, max_chars)


# --------------------------------------------------------------------------- pages
def split_pages(text: str) -> dict[int, str]:
    """Page number -> text of that page, from a page-marked document."""
    marks = list(PAGE_MARKER.finditer(text))
    out: dict[int, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out[int(m.group(1))] = text[m.end():end].strip("\n")
    return out


def page_at(text: str, offset: int) -> int | None:
    """Page number of the character ``offset`` in a page-marked document."""
    page = None
    for m in PAGE_MARKER.finditer(text):
        if m.start() > offset:
            break
        page = int(m.group(1))
    return page


def render_page_png(body: bytes, page: int, *, scale: float = 2.0) -> bytes:
    """Render one page (1-based) to PNG with pdfium."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(body)
    try:
        if not 1 <= page <= len(pdf):
            raise ValueError(f"page {page} out of range (1-{len(pdf)})")
        image = pdf[page - 1].render(scale=scale).to_pil()
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        pdf.close()
