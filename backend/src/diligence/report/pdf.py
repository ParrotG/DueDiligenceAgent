"""PDF export (WeasyPrint, from the report HTML) and page previews (pypdfium2)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

log = logging.getLogger(__name__)
_LOCK = asyncio.Lock()  # WeasyPrint layout is CPU-heavy: one conversion at a time


class PdfError(RuntimeError):
    pass


def pdf_available() -> tuple[bool, str]:
    """(available, detail) - WeasyPrint needs the Pango system libraries."""
    try:
        import weasyprint

        return True, f"WeasyPrint {weasyprint.__version__}"
    except (ImportError, OSError) as exc:  # missing pango / cairo shared libraries
        return False, f"WeasyPrint unavailable: {exc}"


def _html_to_pdf(html_path: Path, pdf_path: Path) -> Path:
    import weasyprint

    doc = weasyprint.HTML(filename=str(html_path), base_url=str(html_path.parent) + "/")
    doc.write_pdf(str(pdf_path), presentational_hints=True, pdf_tags=True)
    return pdf_path


async def html_to_pdf(html_path: Path, pdf_path: Path) -> Path:
    ok, detail = pdf_available()
    if not ok:
        raise PdfError(detail)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    async with _LOCK:
        try:
            return await asyncio.to_thread(_html_to_pdf, html_path, pdf_path)
        except Exception as exc:  # noqa: BLE001 - surface any layout/IO failure as PdfError
            raise PdfError(f"WeasyPrint failed: {type(exc).__name__}: {exc}") from exc


def render_pages(pdf: Path, out_dir: Path, pages: list[int] | None = None, scale: float = 1.4) -> list[Path]:
    """Render PDF pages (0-based indexes; default all) to PNG previews."""
    import pypdfium2 as pdfium

    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        idx = pages if pages is not None else list(range(len(doc)))
        paths = []
        for i in idx:
            if 0 <= i < len(doc):
                img = doc[i].render(scale=scale).to_pil()
                path = out_dir / f"page_{i + 1:02d}.png"
                img.save(path)
                paths.append(path)
        return paths
    finally:
        doc.close()


def page_count(pdf: Path) -> int:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        return len(doc)
    finally:
        doc.close()
