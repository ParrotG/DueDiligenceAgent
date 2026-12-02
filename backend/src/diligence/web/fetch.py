"""Page fetching and main-text extraction.

Pipeline for one URL:

1. Safety checks (scheme, blocked domains, local/private hosts).
2. Disk cache lookup (keyed by URL, TTL from config).
3. Static fetch with HTTPX (streamed, size-capped).
4. Content handling by type: HTML -> Trafilatura (main text) + hyperlinks, PDF -> page-marked
   layout text (docling native pipeline, see :mod:`.pdf`; the PDF bytes are kept for page views),
   text -> as is.
5. If the static result is unusable (blocked, too short, JS shell) and
   Playwright is enabled, render the page in headless Chromium and extract again.
"""

from __future__ import annotations

from typing import Any

import asyncio
import hashlib
import ipaddress
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
import trafilatura

from ..config import FetchSettings
from .source_tier import registered_domain

log = logging.getLogger(__name__)


@dataclass
class FetchedDocument:
    url: str
    final_url: str
    status: int
    title: str
    site: str
    published: str | None
    author: str | None
    text: str
    method: str            # httpx | playwright | pdf | text
    content_type: str
    fetched_at: str
    truncated: bool = False
    links: list[dict] = field(default_factory=list)   # [{"url", "text"}] in page order
    pages: int = 0                                     # PDF page count
    pdf: bytes | None = field(default=None, repr=False)
    hidden_removed: int = 0                            # hidden HTML elements dropped (injection firewall)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("pdf", None)
        return d


class FetchError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


class Fetcher:
    def __init__(self, settings: FetchSettings, cache_dir: Path | None = None, *, strip_hidden: bool = True):
        self.settings = settings
        self.strip_hidden = strip_hidden    # drop hidden HTML before extraction (injection firewall)
        self.cache_dir = cache_dir
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
        self._client: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(settings.concurrency)
        self._pw = None
        self._browser = None
        self._pw_lock = asyncio.Lock()
        self._pw_unavailable = False  # set once Chromium fails to launch; avoids retrying per page
        self._blocked_hosts: set[str] = set()  # refused both plain and rendered fetches (bot walls)

    # ----------------------------------------------------------- lifecycle
    async def __aenter__(self) -> "Fetcher":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._pw:
            await self._pw.stop()
            self._pw = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=self.settings.timeout_s,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
                },
            )
        return self._client

    # ------------------------------------------------------------- public
    async def fetch(self, url: str, *, render: bool = False, use_cache: bool = True) -> FetchedDocument:
        """Fetch ``url`` and return extracted text. ``render`` forces Playwright."""
        self._check_url(url)
        if use_cache and (cached := self._cache_get(url, render)):
            return cached
        async with self._sem:
            doc: FetchedDocument | None = None
            error: Exception | None = None
            if not render:
                try:
                    doc = await self._fetch_static(url)
                    if doc.status in (429, 503):  # transient throttling: back off once
                        await asyncio.sleep(2.0)
                        doc = await self._fetch_static(url)
                except Exception as exc:
                    error = exc
                    log.info("static fetch failed for %s: %s", url, exc)
            host = (urlparse(url).hostname or "").lower()
            if (doc is None or self._is_poor(doc)) and self.settings.playwright_enabled and not self._pw_unavailable \
                    and host not in self._blocked_hosts:
                if doc is None or doc.method != "pdf":
                    try:
                        rendered = await self._fetch_rendered(url)
                        if rendered.status in (401, 403) and (doc is None or doc.status in (401, 403)):
                            self._blocked_hosts.add(host)
                        if doc is None or len(rendered.text) > len(doc.text):
                            doc = rendered
                    except Exception as exc:
                        error = error or exc
                        log.info("rendered fetch failed for %s: %s", url, exc)
            if doc is None:
                raise FetchError(f"could not fetch {url}: {error}")
            if doc.status in (401, 403):
                raise FetchError(f"HTTP {doc.status} for {url}: the site refuses automated access; "
                                 "look for the same document elsewhere (official site, registry, other outlets)",
                                 status=doc.status)
            if doc.status in (404, 410):
                raise FetchError(f"HTTP {doc.status} for {url}: the page does not exist (moved or removed); search "
                                 "for the same document under another URL (official site, exchange or registry "
                                 "filings, other outlets) and note it if no copy can be found", status=doc.status)
            if doc.status >= 400:
                raise FetchError(f"HTTP {doc.status} for {url}", status=doc.status)
            if not doc.text.strip():
                raise FetchError(f"no extractable text at {url} (HTTP {doc.status})")
        doc = self._truncate(doc)
        if use_cache:
            self._cache_put(url, render, doc)
        return doc

    async def get_json(self, url: str, params: dict | None = None) -> Any:
        """GET a JSON API (e.g. Wikimedia Commons) with the configured user agent."""
        self._check_url(url)
        headers = {"Accept": "application/json"}
        if ua := self._user_agent_for(url):
            headers["User-Agent"] = ua
        async with self._sem:
            resp = await self._http().get(url, params=params, headers=headers)
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code} for {url}")
        return resp.json()

    async def download(self, url: str, *, max_bytes: int = 8_000_000, accept: str = "image/*") -> tuple[bytes, str, str]:
        """Download a binary resource (images). Returns ``(body, content_type, final_url)``."""
        self._check_url(url)
        headers = {"Accept": accept}
        if ua := self._user_agent_for(url):
            headers["User-Agent"] = ua
        async with self._sem:
            async with self._http().stream("GET", url, headers=headers) as resp:
                final_url = str(resp.url)
                self._check_url(final_url)  # redirects must not lead to private hosts either
                if resp.status_code >= 400:
                    raise FetchError(f"HTTP {resp.status_code} for {url}")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise FetchError(f"resource larger than {max_bytes} bytes: {url}")
                    chunks.append(chunk)
        return b"".join(chunks), ctype, final_url

    async def screenshot(self, url: str, *, highlight: list[str] | None = None, width: int = 900,
                         height: int = 1000, scale: float = 2.0) -> tuple[bytes, bool]:
        """Screenshot a page, optionally highlighting the first matching text snippet.

        Returns ``(png, highlighted)``. The capture is clipped around the highlight when found.
        """
        self._check_url(url)
        if not self.settings.playwright_enabled or self._pw_unavailable:
            raise FetchError("Playwright is disabled or unavailable")
        browser = await self._get_browser()
        context = await browser.new_context(
            user_agent=self.settings.user_agent, viewport={"width": width, "height": height},
            device_scale_factor=scale,
        )
        try:
            page = await context.new_page()
            timeout_ms = int(self.settings.playwright_timeout_s * 1000)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            if resp is not None and resp.status >= 400:
                raise FetchError(f"HTTP {resp.status} for {url}")
            self._check_url(page.url)
            try:
                await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 6000))
            except Exception:
                pass
            box = await page.evaluate(_HIGHLIGHT_JS, [h for h in (highlight or []) if h]) if highlight else None
            clip = None
            if box:
                top = max(0, box["top"] - 140)
                bottom = min(height, box["bottom"] + 140)
                clip = {"x": 0, "y": top, "width": width, "height": max(200, bottom - top)}
            png = await page.screenshot(type="png", clip=clip)
            return png, bool(box)
        finally:
            await context.close()

    # ------------------------------------------------------------ helpers
    def _check_url(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise FetchError(f"unsupported URL scheme: {url}")
        host = (parsed.hostname or "").lower()
        if not host or host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
            raise FetchError(f"refusing to fetch local host: {url}")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise FetchError(f"refusing to fetch private address: {url}")
        except ValueError:
            pass  # not an IP literal
        domain = registered_domain(url)
        for blocked in self.settings.blocked_domains:
            if domain == blocked or domain.endswith("." + blocked):
                raise FetchError(f"domain is blocked by configuration: {domain}")

    def _user_agent_for(self, url: str) -> str | None:
        domain = registered_domain(url)
        for suffix, ua in self.settings.domain_user_agents.items():
            if domain == suffix or domain.endswith("." + suffix):
                return ua
        return None

    def _is_poor(self, doc: FetchedDocument) -> bool:
        return doc.status >= 400 or len(doc.text) < self.settings.min_text_chars

    async def _fetch_static(self, url: str) -> FetchedDocument:
        client = self._http()
        headers = {}
        if ua := self._user_agent_for(url):
            headers["User-Agent"] = ua
        async with client.stream("GET", url, headers=headers) as resp:
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            is_pdf = ctype == "application/pdf" or urlparse(str(resp.url)).path.lower().endswith(".pdf")
            limit = self.settings.max_pdf_bytes if is_pdf else self.settings.max_bytes
            chunks: list[bytes] = []
            size = 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    break
                chunks.append(chunk)
            body = b"".join(chunks)
            final_url = str(resp.url)
            status = resp.status_code
            encoding = resp.encoding or "utf-8"

        if body[:5] == b"%PDF-" or (ctype == "application/pdf" and status < 400):
            return await asyncio.to_thread(self._from_pdf, url, final_url, status, body)
        if ctype.startswith("text/plain") or ctype in ("application/json", "text/csv"):
            text = body.decode(encoding, errors="replace")
            return self._make_doc(url, final_url, status, "", text, None, None, "text", ctype)
        html = body.decode(encoding, errors="replace")
        return self._from_html(url, final_url, status, html, "httpx", ctype or "text/html")

    async def _fetch_rendered(self, url: str) -> FetchedDocument:
        browser = await self._get_browser()
        context = await browser.new_context(user_agent=self.settings.user_agent)
        try:
            page = await context.new_page()
            timeout_ms = int(self.settings.playwright_timeout_s * 1000)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 8000))
            except Exception:
                pass  # many pages never go fully idle; use what has rendered
            html = await page.content()
            status = resp.status if resp else 0
            return self._from_html(url, page.url, status, html, "playwright", "text/html")
        finally:
            await context.close()

    async def _get_browser(self):
        async with self._pw_lock:
            if self._browser is None:
                try:
                    from playwright.async_api import async_playwright
                except ImportError as exc:  # pragma: no cover
                    raise FetchError("playwright is not installed") from exc
                self._pw = await async_playwright().start()
                try:
                    self._browser = await self._pw.chromium.launch(headless=True)
                except Exception as exc:
                    self._pw_unavailable = True
                    log.warning("Playwright disabled for this session: %s", exc)
                    raise FetchError(
                        "Chromium for Playwright is not installed; run "
                        "`uv run playwright install chromium` (or disable fetch.playwright_enabled)"
                    ) from exc
            return self._browser

    def _from_html(
        self, url: str, final_url: str, status: int, html: str, method: str, ctype: str
    ) -> FetchedDocument:
        if status >= 400 or "<" not in html[:4096] or len(html.strip()) < 64:
            # error page, empty body or not HTML: nothing to extract (and trafilatura would only
            # log parser errors); the caller retries rendered or reports the failure.
            return self._make_doc(url, final_url, status, "", "", None, None, method, ctype)
        hidden = 0
        if self.strip_hidden:
            from ..safety.injection import strip_hidden_html

            html, hidden = strip_hidden_html(html)
        extracted = trafilatura.bare_extraction(
            html,
            url=final_url,
            with_metadata=True,
            include_tables=True,
            include_comments=False,
            favor_recall=True,
        )
        title = site = ""
        published = author = None
        text = ""
        if extracted is not None:
            get = (lambda k: extracted.get(k)) if isinstance(extracted, dict) else (
                lambda k: getattr(extracted, k, None)
            )
            text = get("text") or ""
            title = get("title") or ""
            site = get("sitename") or ""
            published = get("date")
            author = get("author")
        if not text:
            text = trafilatura.html2txt(html) or ""
        doc = self._make_doc(url, final_url, status, title, text, published, author, method, ctype, site)
        doc.links = extract_links(html, final_url, self.settings.max_links)
        doc.hidden_removed = hidden
        return doc

    def _from_pdf(self, url: str, final_url: str, status: int, body: bytes) -> FetchedDocument:
        from .pdf import extract_text

        s = self.settings
        try:
            res = extract_text(body, engine=s.pdf_engine, max_pages=s.max_pdf_pages, max_chars=s.max_pdf_chars)
        except Exception as exc:
            raise FetchError(f"PDF parsing failed for {url}: {exc}") from exc
        doc = self._make_doc(url, final_url, status, res.title, res.text, None, None, "pdf", "application/pdf")
        doc.pages, doc.pdf = res.pages, body
        return doc

    def _make_doc(
        self, url, final_url, status, title, text, published, author, method, ctype, site=""
    ) -> FetchedDocument:
        return FetchedDocument(
            url=url,
            final_url=final_url,
            status=status,
            title=(title or "").strip(),
            site=site or registered_domain(final_url),
            published=published,
            author=author,
            text=_clean_text(text),
            method=method,
            content_type=ctype,
            fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    def _truncate(self, doc: FetchedDocument) -> FetchedDocument:
        limit = self.settings.max_pdf_chars if doc.method == "pdf" else self.settings.max_chars
        if len(doc.text) > limit:
            doc.text = doc.text[:limit]
            doc.truncated = True
        return doc

    # --------------------------------------------------------------- cache
    def _cache_path(self, url: str, render: bool) -> Path | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha256(f"{url}|{int(render)}".encode()).hexdigest()
        return self.cache_dir / key[:2] / f"{key}.json"

    def _cache_get(self, url: str, render: bool) -> FetchedDocument | None:
        path = self._cache_path(url, render)
        if not path or not path.exists():
            return None
        age_h = (time.time() - path.stat().st_mtime) / 3600
        if age_h > self.settings.cache_ttl_hours:
            return None
        try:
            doc = FetchedDocument(**json.loads(path.read_text("utf-8")))
            if doc.method == "pdf":
                pdf_path = path.with_suffix(".pdf")
                if not pdf_path.exists():
                    return None
                doc.pdf = pdf_path.read_bytes()
            return doc
        except Exception:
            return None

    def _cache_put(self, url: str, render: bool, doc: FetchedDocument) -> None:
        path = self._cache_path(url, render)
        if not path:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc.to_dict(), ensure_ascii=False), "utf-8")
        if doc.pdf is not None:
            path.with_suffix(".pdf").write_bytes(doc.pdf)


# Find the first snippet on the page (window.find), overlay a highlight on its client rects and
# return their vertical extent relative to the viewport (after scrolling it into view).
_HIGHLIGHT_JS = """
(cands) => {
  // reveal collapsed content (e.g. <details>) so that hidden passages can be found
  document.querySelectorAll('details:not([open])').forEach(d => d.setAttribute('open', ''));
  for (const c of cands) {
    const sel = window.getSelection();
    sel.removeAllRanges();
    window.scrollTo(0, 0);
    if (!window.find(c, false, false, true, false, false, false) || !sel.rangeCount) continue;
    const range = sel.getRangeAt(0);
    const el = range.startContainer.parentElement;
    if (el) el.scrollIntoView({block: 'center'});
    const rects = Array.from(range.getClientRects());
    sel.removeAllRanges();
    if (!rects.length) continue;
    let top = Infinity, bottom = -Infinity;
    for (const r of rects) {
      const d = document.createElement('div');
      Object.assign(d.style, {position: 'absolute', left: (r.left + scrollX - 2) + 'px',
        top: (r.top + scrollY - 1) + 'px', width: (r.width + 4) + 'px', height: (r.height + 2) + 'px',
        background: 'rgba(255, 213, 0, 0.40)', outline: '2px solid #e0a800', zIndex: 2147483647,
        pointerEvents: 'none'});
      document.body.appendChild(d);
      top = Math.min(top, r.top); bottom = Math.max(bottom, r.bottom);
    }
    return {top, bottom};
  }
  return null;
}
"""


_SKIP_SCHEMES = ("mailto:", "javascript:", "tel:", "data:", "#")


def extract_links(html: str, base_url: str, limit: int = 400) -> list[dict]:
    """Hyperlinks of a page (absolute http(s) URLs with their anchor text), deduplicated, in page
    order. Navigation boilerplate is not removed here; :func:`rank_links` scores links per query."""
    try:
        import lxml.html

        root = lxml.html.fromstring(html)
    except Exception:
        return []
    seen: set[str] = set()
    out: list[dict] = []
    own = urldefrag(base_url)[0]
    for a in root.iter("a"):
        href = (a.get("href") or "").strip()
        if not href or href.lower().startswith(_SKIP_SCHEMES):
            continue
        url = urldefrag(urljoin(base_url, href))[0]
        if not url.startswith(("http://", "https://")) or url == own or url in seen:
            continue
        text = " ".join((a.text_content() or "").split()) or (a.get("title") or "").strip()
        seen.add(url)
        out.append({"url": url, "text": text[:200]})
        if len(out) >= limit:
            break
    return out


def _clean_text(text: str) -> str:
    lines = [line.rstrip() for line in (text or "").replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if line.strip():
            blank = 0
            out.append(line)
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out).strip()
