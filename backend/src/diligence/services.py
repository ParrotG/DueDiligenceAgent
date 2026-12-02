"""Service container: builds and owns all long-lived components."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings, get_settings
from .live import LiveHub
from .memory import Memory
from .llm import configure_llm
from .observability import EventBus, SqliteTraceProcessor
from .rag import build_retriever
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
    llm_enabled: bool = False             # configure_llm ran (real provider)
    # Semantic retrieval over the case library (rag.Retriever).
    rag: Any = field(default=None)
    # httpx transport for the A2A research client (tests route it to the in-process app).
    a2a_transport: Any = field(default=None)
    # Image understanding service (None = disabled / not configured).
    vision: Any = field(default=None)
    # Live AG-UI event hub for web clients (workflow + agent streams).
    live: LiveHub = field(default_factory=LiveHub)
    # Learned lessons / preferences and the curator queue (diligence.memory.Memory).
    memory: Any = field(default=None)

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
            fetcher=Fetcher(settings.fetch, settings.cache_dir / "fetch", strip_hidden=_strip_hidden(settings)),
            events=EventBus(store),
            sandbox=SandboxProvider(settings.sandbox),
        )
        services.memory = Memory(services)
        services.rag = build_retriever(services, with_llm)
        services.events.subscribe(services.live.on_case_event)
        store.on_tokens = services.live.publish_tokens
        if with_llm:
            configure_llm(settings, trace_processors=[SqliteTraceProcessor(store)])
            services.llm_enabled = True
            services.vision = build_vision(settings, store)
        return services

    def workflow_for(self, case_id: str | None):
        """Workflow settings of one case: the global ones with the case's depth preset and budget."""
        wf = self.settings.workflow
        if not case_id:
            return wf
        return wf.for_case(self.store.get_meta(case_id).get("options") or {})

    async def reconfigure(self, settings: Settings) -> None:
        """Apply new settings (web UI) without restarting: rebuild the settings-bound components.

        The database, event bus and live hub are kept; the storage location cannot change at runtime.
        """
        settings.storage = self.settings.storage
        old_fetcher = self.fetcher
        self.settings = settings
        self.library.settings = settings
        self.searcher = WebSearcher(settings.search)
        self.fetcher = Fetcher(settings.fetch, settings.cache_dir / "fetch", strip_hidden=_strip_hidden(settings))
        self.sandbox = SandboxProvider(settings.sandbox)
        if self.llm_enabled:
            configure_llm(settings, trace_processors=[SqliteTraceProcessor(self.store)])
            self.rag = build_retriever(self, True)
            self.vision = build_vision(settings, self.store)
        await old_fetcher.aclose()

    async def aclose(self) -> None:
        if self.memory is not None:  # let the curator file what the agents just noted
            try:
                await asyncio.wait_for(self.memory.wait_idle(), timeout=120)
            except (asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001
                log.warning("memory curator did not finish: %s", exc)
        await self.fetcher.aclose()
        self.db.close()

    async def __aenter__(self) -> "Services":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()


def _strip_hidden(settings: Settings) -> bool:
    return settings.guardrails.enabled and settings.guardrails.injection_scan
