"""Web search via DDGS (metasearch over DuckDuckGo / Bing / Brave / ... backends).

DDGS is synchronous, so calls are moved to a worker thread. A simple global
rate limiter and retry-with-backoff protect against upstream throttling.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass
from typing import Literal

from ddgs import DDGS

from ..config import SearchSettings

log = logging.getLogger(__name__)


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str
    source: str = ""   # publisher (news results only)
    date: str = ""     # publication date (news results only)

    def to_dict(self) -> dict:
        return asdict(self)


class SearchError(RuntimeError):
    pass


class WebSearcher:
    def __init__(self, settings: SearchSettings):
        self.settings = settings
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def search(
        self,
        query: str,
        *,
        kind: Literal["text", "news"] = "text",
        max_results: int | None = None,
        timelimit: str | None = None,
    ) -> list[SearchHit]:
        """Run a web or news search and return normalised, de-duplicated hits.

        ``timelimit`` follows DDGS conventions: ``d`` / ``w`` / ``m`` / ``y``.
        """
        query = query.strip()
        if not query:
            return []
        if timelimit not in (None, "d", "w", "m", "y"):  # never pass an invalid filter to ddgs
            timelimit = None
        max_results = max_results or self.settings.max_results
        last_error: Exception | None = None
        for attempt in range(self.settings.retries + 1):
            await self._throttle()
            try:
                raw = await asyncio.to_thread(self._call, query, kind, max_results, timelimit)
                return self._normalise(raw, kind)
            except Exception as exc:  # ddgs raises several exception types
                last_error = exc
                level = logging.INFO if "no results" in str(exc).lower() else logging.WARNING
                log.log(level, "search failed (attempt %s): %s", attempt + 1, exc)
                await asyncio.sleep(1.5 * (attempt + 1))
        # "No results found" is reported by ddgs as an exception; treat it as empty.
        if last_error and "no results" in str(last_error).lower():
            return []
        raise SearchError(f"search failed for {query!r}: {last_error}")

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self.settings.min_interval_s - (time.monotonic() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()

    def _call(self, query: str, kind: str, max_results: int, timelimit: str | None) -> list[dict]:
        kwargs = dict(
            region=self.settings.region,
            safesearch=self.settings.safesearch,
            max_results=max_results,
            backend=self.settings.backend,
        )
        if timelimit:
            kwargs["timelimit"] = timelimit
        with DDGS() as ddgs:
            if kind == "news":
                return ddgs.news(query, **kwargs)
            return ddgs.text(query, **kwargs)

    @staticmethod
    def _normalise(raw: list[dict], kind: str) -> list[SearchHit]:
        hits: list[SearchHit] = []
        seen: set[str] = set()
        for item in raw or []:
            url = item.get("href") or item.get("url") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            hits.append(
                SearchHit(
                    title=(item.get("title") or "").strip(),
                    url=url,
                    snippet=(item.get("body") or "").strip(),
                    source=(item.get("source") or "") if kind == "news" else "",
                    date=(item.get("date") or "") if kind == "news" else "",
                )
            )
        return hits
