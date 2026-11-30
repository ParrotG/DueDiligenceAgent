"""Service container: builds and owns all long-lived components."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings, get_settings
from .llm import configure_llm, model_provider_for
from .observability import EventBus, SqliteTraceProcessor
from .sandbox import SandboxProvider
from .storage.db import Database
from .storage.library import DocumentLibrary
from .storage.store import CaseStore
from .web.fetch import Fetcher
from .vision import build_vision
from .web.search import WebSearcher

log = logging.getLogger(__name__)


@dataclass
class Services:
    settings: Settings
    db: Database
    store: CaseStore
    library: DocumentLibrary
    searcher: WebSearcher
    fetcher: Fetcher
    events: EventBus
    sandbox: SandboxProvider
    # Optional Agents SDK ModelProvider override (used by offline tests / alternative backends).
    model_provider: Any = field(default=None)
    # Image understanding service (None = disabled / not configured).
    vision: Any = field(default=None)

    @property
    def sessions_db(self) -> Path:
        return self.settings.sessions_db_path

    @classmethod
    def create(cls, settings: Settings | None = None, *, with_llm: bool = True) -> "Services":
        settings = settings or get_settings()
        db = Database(settings.cases_db_path)
        store = CaseStore(db)
        services = cls(
            settings=settings,
            db=db,
            store=store,
            library=DocumentLibrary(store, settings),
            searcher=WebSearcher(settings.search),
            fetcher=Fetcher(settings.fetch, settings.cache_dir / "fetch"),
            events=EventBus(store),
            sandbox=SandboxProvider(settings.sandbox),
        )
        if with_llm:
            configure_llm(settings, trace_processors=[SqliteTraceProcessor(store)])
            services.model_provider = model_provider_for(settings)
            services.vision = build_vision(settings, store)
        return services

    async def aclose(self) -> None:
        await self.fetcher.aclose()
        self.db.close()

    async def __aenter__(self) -> "Services":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
