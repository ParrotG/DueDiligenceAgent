"""PDF export (LibreOffice) and page previews (pypdfium2).

Conversion strategy:
1. UNO script (``scripts/lo_convert.py``) run with a Python that has ``uno``: updates the
   table of contents (page numbers) and exports the PDF.
2. Fallback: ``soffice --headless --convert-to pdf`` (contents list without page numbers).
Each conversion uses a throw-away LibreOffice profile so parallel runs do not collide.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import ReportSettings

log = logging.getLogger(__name__)
SCRIPT = Path(__file__).parent / "scripts" / "lo_convert.py"
_LOCK = asyncio.Lock()  # LibreOffice is heavy: one conversion at a time


class PdfError(RuntimeError):
    pass


def find_soffice(settings: ReportSettings) -> str | None:
    if settings.soffice_path:
        return settings.soffice_path if Path(settings.soffice_path).exists() else None
    return shutil.which("soffice") or shutil.which("libreoffice")


def find_uno_python(settings: ReportSettings) -> str | None:
    candidates = [settings.uno_python] if settings.uno_python else ["/usr/bin/python3", "/usr/local/bin/python3"]
    for py in candidates:
        if py and Path(py).exists():
            try:
                subprocess.run([py, "-c", "import uno"], check=True, capture_output=True, timeout=20)
                return py
            except (subprocess.SubprocessError, OSError):
                continue
    return None


def pdf_available(settings: ReportSettings) -> bool:
    return settings.pdf_engine != "none" and find_soffice(settings) is not None


async def _run(cmd: list[str], timeout: float) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise PdfError(f"LibreOffice timed out after {timeout:.0f}s")
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace")[-2000:]


async def docx_to_pdf(docx: Path, pdf: Path, settings: ReportSettings) -> Path:
    soffice = find_soffice(settings)
    if settings.pdf_engine == "none" or soffice is None:
        raise PdfError("LibreOffice (soffice) is not installed")
    pdf.parent.mkdir(parents=True, exist_ok=True)
    async with _LOCK:
        with tempfile.TemporaryDirectory(prefix="lo-profile-") as profile:
            py = await asyncio.to_thread(find_uno_python, settings)
            if py:
                code, out = await _run([py, str(SCRIPT), soffice, str(docx), str(pdf), profile],
                                       settings.convert_timeout_s)
                if code == 0 and pdf.is_file():
                    return pdf
                log.warning("UNO conversion failed (%s): %s; falling back to --convert-to", code, out[-300:])
            with tempfile.TemporaryDirectory(prefix="lo-out-") as outdir:
                code, out = await _run(
                    [soffice, "--headless", "--norestore", f"-env:UserInstallation=file://{profile}",
                     "--convert-to", "pdf", "--outdir", outdir, str(docx)], settings.convert_timeout_s)
                produced = Path(outdir) / (docx.stem + ".pdf")
                if code != 0 or not produced.is_file():
                    raise PdfError(f"LibreOffice conversion failed ({code}): {out[-500:]}")
                shutil.move(str(produced), pdf)
    return pdf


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
