from __future__ import annotations

import os

os.environ["DILIGENCE_OVERRIDES_FILE"] = os.devnull  # never pick up a developer's UI overrides

import pytest
from agents import set_trace_processors

from diligence.config import Settings
from diligence.observability import SqliteTraceProcessor
from diligence.services import Services

from .fakes import FakeProvider, fake_fetch, fake_search


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        storage={"data_dir": str(tmp_path / "data")},
        sandbox={"backend": "none"},
        workflow={"max_parallel_workers": 2, "worker_max_rounds": 2, "max_tasks": 4},
        report={"formats": ["md", "html"], "layout_review_pages": 0},
    )


@pytest.fixture
def services(settings):
    svc = Services.create(settings, with_llm=False)
    svc.model_provider = FakeProvider()
    svc.searcher.search = fake_search
    svc.fetcher.fetch = fake_fetch
    set_trace_processors([SqliteTraceProcessor(svc.store)])
    yield svc
    svc.db.close()
