from __future__ import annotations

import os

os.environ["DILIGENCE_OVERRIDES_FILE"] = os.devnull  # never pick up a developer's UI overrides

import pytest
from agents import set_trace_processors

from diligence.config import Settings
from diligence.observability import SqliteTraceProcessor
from diligence.services import Services

from .fakes import FakeEmbedder, FakeProvider, fake_fetch, fake_search


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        storage={"data_dir": str(tmp_path / "data")},
        sandbox={"backend": "none"},
        workflow={"max_parallel_research": 2},
        # the secondary report features are off by default; the tests exercise them
        report={"formats": ["md", "html"], "layout_review_pages": 0, "illustrate": True, "max_custom_charts": 3,
                "evidence_screenshots": 2, "reference_images": 1},
    )


@pytest.fixture
def services(settings):
    svc = Services.create(settings, with_llm=False)
    svc.model_provider = FakeProvider()
    svc.searcher.search = fake_search
    svc.fetcher.fetch = fake_fetch
    svc.rag.embedder = FakeEmbedder()
    set_trace_processors([SqliteTraceProcessor(svc.store)])
    yield svc
    svc.db.close()
