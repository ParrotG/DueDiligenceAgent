"""Publishing: Markdown + Word + PDF for one report version, plus optional visual layout QA."""

from __future__ import annotations

import asyncio
import logging

from ..render import render_report
from ..vision import VisionError, parse_verdict
from .bundle import load_bundle
from .docx_builder import build_docx
from .pdf import PdfError, docx_to_pdf, page_count, render_pages

log = logging.getLogger(__name__)

LAYOUT_REVIEW = """\
This is page {page} of a generated due-diligence report (rendered PDF page). Check the LAYOUT only:
overlapping or clipped elements, tables or images running off the page, unreadable or broken text,
large awkward gaps, captions separated from their figures. Ignore the content of the text.
Reply exactly as:
VERDICT: pass | issues
ISSUES: bullet list (or "none")"""


async def publish(services, case_id: str, version: int, *, emit=None, layout_review: bool = True) -> dict:
    emit = emit or (lambda *a, **k: None)
    settings = services.settings
    store = services.store
    bundle = load_bundle(services, case_id, version)
    reports = settings.case_dir(case_id) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    result: dict = {"files": {}, "pages": 0, "layout": [], "warnings": []}

    markdown = render_report(store, case_id, bundle.report, version, figures=bundle.figures)
    md_path = reports / f"report_v{version}.md"
    md_path.write_text(markdown, "utf-8")
    store.update_report_markdown(case_id, version, markdown)
    result["files"]["md"] = str(md_path)
    result["markdown"] = markdown
    formats = settings.report.formats

    docx_path = None
    if "docx" in formats or "pdf" in formats:
        docx_path = reports / f"report_v{version}.docx"
        await asyncio.to_thread(build_docx, bundle, docx_path)
        result["files"]["docx"] = str(docx_path)
        emit("published", f"Word report written: {docx_path.name}")

    if "pdf" in formats and docx_path is not None:
        pdf_path = reports / f"report_v{version}.pdf"
        try:
            await docx_to_pdf(docx_path, pdf_path, settings.report)
            result["files"]["pdf"] = str(pdf_path)
            result["pages"] = await asyncio.to_thread(page_count, pdf_path)
            emit("published", f"PDF written: {pdf_path.name} ({result['pages']} pages)")
            if layout_review:
                result["layout"] = await _layout_review(services, case_id, version, pdf_path, result["pages"], emit)
        except PdfError as exc:
            result["warnings"].append(f"PDF not produced: {exc}")
            emit("warning", f"PDF not produced: {exc}")
        if "docx" not in formats:
            docx_path.unlink(missing_ok=True)
            result["files"].pop("docx", None)

    meta = store.get_meta(case_id)
    files = dict(meta.get("report_files") or {})
    files[str(version)] = {k: v for k, v in result["files"].items()}
    layout = dict(meta.get("layout_review") or {})
    if result["layout"]:
        layout[str(version)] = result["layout"]
    store.update_meta(case_id, report_files=files, layout_review=layout or None)
    return result


async def _layout_review(services, case_id: str, version: int, pdf_path, pages: int, emit) -> list[dict]:
    n = services.settings.report.layout_review_pages
    vision = services.vision
    if not n or vision is None or pages == 0:
        return []
    # cover + the first content pages after the contents page
    idx = [0] + [i for i in range(2, pages)][: max(0, n - 1)]
    out_dir = services.settings.case_dir(case_id) / "reports" / f"previews_v{version}"
    paths = await asyncio.to_thread(render_pages, pdf_path, out_dir, idx)
    notes = []
    for i, path in zip(idx, paths):
        try:
            text = await vision.ask([path], LAYOUT_REVIEW.format(page=i + 1), case_id=case_id,
                                    purpose=f"layout p{i + 1}")
        except VisionError as exc:
            notes.append({"page": i + 1, "verdict": "error", "notes": str(exc)[:200]})
            continue
        verdict = parse_verdict(text) or "unknown"
        notes.append({"page": i + 1, "verdict": verdict, "notes": text[:600]})
        emit("layout_review", f"page {i + 1}: {verdict}")
    return notes
