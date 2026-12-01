"""External and captured images with provenance (conservative policy).

* Reference images come only from **Wikimedia Commons**, whose API exposes licence, author
  and restriction metadata. Only licences in ``report.allowed_image_licenses`` are accepted;
  non-free files and files flagged with personality rights (identifiable people) are
  rejected unless ``report.allow_people_images`` is set.
* **Evidence screenshots** capture an archived source page with the quoted passage
  highlighted: the strongest visual for a due-diligence reader, and low copyright risk
  (a small excerpt, attributed, used for verification).

Every image becomes an :class:`~diligence.schemas.AssetRecord` (A#) stored under
``data/cases/<id>/assets/`` with its URL, licence, author and attribution line.
"""

from __future__ import annotations

import hashlib
import html
import io
import re
from dataclasses import dataclass, field
from datetime import date

from ..schemas import AssetRecord

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
ALLOWED_MIME = {"image/jpeg", "image/png", "image/svg+xml", "image/webp", "image/gif", "image/tiff"}
MAX_IMAGE_PX = 1800


class ImageError(RuntimeError):
    pass


@dataclass
class ImageCandidate:
    key: str                    # W1, W2 ... (per agent run)
    title: str
    url: str                    # rendered thumbnail URL (PNG/JPEG)
    page_url: str
    license: str
    license_url: str
    author: str
    description: str
    width: int
    height: int
    mime: str
    restrictions: list[str] = field(default_factory=list)
    allowed: bool = True
    reason: str = ""

    @property
    def attribution(self) -> str:
        who = f" by {self.author}" if self.author else ""
        lic = f", {self.license}" + (f" ({self.license_url})" if self.license_url else "")
        return f"“{self.title}”{who}{lic}, via Wikimedia Commons"


def _strip_html(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def normalise_license(name: str) -> str:
    s = (name or "").strip().lower().replace("_", " ")
    s = re.sub(r"\s+\d+(\.\d+)?\b.*$", "", s)  # drop version / jurisdiction ports
    return s.strip()


def license_allowed(name: str, allowed: list[str]) -> bool:
    norm = normalise_license(name)
    return bool(norm) and any(norm == a.lower() for a in allowed)


async def search_commons(services, query: str, limit: int = 8) -> list[ImageCandidate]:
    """Search Wikimedia Commons files and annotate each with the licence policy decision."""
    settings = services.settings.report
    params = {
        "action": "query", "format": "json", "formatversion": "2", "generator": "search",
        # No `filetype:` filter: CirrusSearch drops many logo/SVG hits with it. Documents and media are
        # filtered by MIME type below instead, so fetch a wider page.
        "gsrsearch": query, "gsrnamespace": "6", "gsrlimit": str(min(limit * 4, 50)),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1280",
    }
    data = await services.fetcher.get_json(COMMONS_API, params)
    pages = sorted((data.get("query") or {}).get("pages", []), key=lambda p: p.get("index", 0))
    out: list[ImageCandidate] = []
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        get = lambda k: _strip_html((meta.get(k) or {}).get("value", ""))  # noqa: E731
        mime = info.get("mime", "")
        if mime not in ALLOWED_MIME:
            continue
        restrictions = [r for r in get("Restrictions").split("|") if r]
        cand = ImageCandidate(
            key=f"W{len(out) + 1}",
            title=p.get("title", "").removeprefix("File:"),
            url=info.get("thumburl") or info.get("url", ""),
            page_url=info.get("descriptionurl", ""),
            license=get("LicenseShortName") or get("License"),
            license_url=get("LicenseUrl"),
            author=get("Artist")[:120],
            description=get("ImageDescription")[:300],
            width=int(info.get("thumbwidth") or info.get("width") or 0),
            height=int(info.get("thumbheight") or info.get("height") or 0),
            mime=mime, restrictions=restrictions,
        )
        if get("NonFree").lower() == "true":
            cand.allowed, cand.reason = False, "non-free file"
        elif not license_allowed(cand.license, settings.allowed_image_licenses):
            cand.allowed, cand.reason = False, f"licence '{cand.license or 'unknown'}' not in allow-list"
        elif "personality" in [r.lower() for r in restrictions] and not settings.allow_people_images:
            cand.allowed, cand.reason = False, "depicts identifiable people (personality rights)"
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def normalise_image(data: bytes, max_px: int = MAX_IMAGE_PX) -> tuple[bytes, str, int, int]:
    """Verify and re-encode an image (strips metadata / active content). Returns (bytes, mime, w, h)."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            has_alpha = im.mode in ("RGBA", "LA", "P")
            im = im.convert("RGBA" if has_alpha else "RGB")
            im.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            if has_alpha:
                im.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "image/png", im.width, im.height
            im.save(buf, format="JPEG", quality=88)
            return buf.getvalue(), "image/jpeg", im.width, im.height
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageError(f"not a valid image: {exc}") from exc


def store_asset(services, case_id: str, data: bytes, **fields) -> AssetRecord:
    """Normalise ``data`` and persist it as an asset (A#)."""
    clean, mime, w, h = normalise_image(data)
    sha = hashlib.sha256(clean).hexdigest()
    for existing in services.store.list_assets(case_id):
        if existing.sha256 == sha:
            return existing
    asset_id = services.store.next_id(case_id, "A")
    ext = ".png" if mime == "image/png" else ".jpg"
    rel = f"assets/{asset_id}{ext}"
    path = services.settings.case_dir(case_id) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(clean)
    rec = AssetRecord(id=asset_id, case_id=case_id, path=rel, mime=mime, width=w, height=h, sha256=sha, **fields)
    services.store.save_asset(rec)
    return rec


async def import_commons_image(services, case_id: str, cand: ImageCandidate) -> AssetRecord:
    if not cand.allowed:
        raise ImageError(f"{cand.key} is not allowed: {cand.reason}")
    data, ctype, final_url = await services.fetcher.download(cand.url)
    return store_asset(
        services, case_id, data, kind="logo" if "logo" in cand.title.lower() else "image",
        url=final_url, page_url=cand.page_url, title=cand.title, license=cand.license,
        license_url=cand.license_url, author=cand.author, attribution=cand.attribution,
    )


def quote_snippets(quote: str) -> list[str]:
    """Search strings for locating a quote on a live page, most specific first."""
    q = " ".join(quote.split())
    words = q.split()
    snippets = [q[:140]]
    if len(words) > 8:
        snippets.append(" ".join(words[:8]))
        mid = len(words) // 2
        snippets.append(" ".join(words[max(0, mid - 4): mid + 4]))
    snippets.append(" ".join(words[:5]))
    return [s for s in dict.fromkeys(snippets) if len(s) >= 12]


def _excerpt(services, case_id: str, ref_n: int, excerpt: int):
    store = services.store
    ref = store.get_reference(case_id, int(ref_n))
    if ref is None:
        raise ImageError(f"unknown reference [{ref_n}]")
    quotes = [e for e in ref.excerpts if e.kind == "quote"]
    if not quotes:
        raise ImageError(f"reference [{ref_n}] has no verbatim quote")
    ex = quotes[min(max(excerpt, 1), len(quotes)) - 1]
    src = store.get_source(case_id, ref.source_id)
    if src is None:
        raise ImageError(f"source {ref.source_id} not found")
    return ref, ex, src


async def capture_evidence_screenshot(services, case_id: str, ref_n: int, excerpt: int = 1) -> tuple[AssetRecord, bool]:
    """Screenshot the source page of a reference with the quoted passage highlighted."""
    store = services.store
    ref, ex, src = _excerpt(services, case_id, ref_n, excerpt)
    if src.method == "pdf" or src.final_url.lower().endswith(".pdf"):
        raise ImageError(f"[{ref_n}] is a PDF; screenshots are only taken of web pages")
    png, found = await services.fetcher.screenshot(src.final_url, highlight=quote_snippets(ex.text))
    today = date.today().isoformat()
    rec = store_asset(
        services, case_id, png, kind="screenshot", url=src.final_url, page_url=src.final_url,
        title=f"{src.site}: {src.title}"[:160], license="Screenshot of a public web page (excerpt, for verification)",
        author=src.site, attribution=f"Screenshot of {src.final_url}, captured {today}"
        + ("; quoted passage highlighted" if found else "; passage not located on the live page"),
        source_id=src.id,
    )
    return rec, found


def evidence_excerpt_png(services, case_id: str, ref_n: int, excerpt: int = 1, context_chars: int = 260) -> tuple[bytes, str]:
    """Render an excerpt card of a reference from the archived source text. Returns (png, source_id)."""
    from . import charts

    ref, ex, src = _excerpt(services, case_id, ref_n, excerpt)
    text = services.library.text(case_id, src.id)
    start = ex.start if ex.start is not None else max(0, text.find(ex.text))
    end = ex.end if ex.end is not None else start + len(ex.text)
    before = text[max(0, start - context_chars):start]
    after = text[end:end + context_chars]
    if " " in before:
        before = before.split(" ", 1)[1] if start - context_chars > 0 else before
    label = f"Reference [{ref.n}]" + (f", page {ex.page}" if ex.page else "")
    r = charts.evidence_card(
        site=src.site, title=src.title or src.final_url, url=src.final_url, tier=src.tier,
        accessed=src.fetched_at[:10], before=before, quote=ex.text, after=after,
        source_id=src.id, label=label, dpi=services.settings.report.figure_dpi,
    )
    return r.png, src.id
