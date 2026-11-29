"""Unit tests for storage, library, quote checking, planner normalisation and web helpers."""

from __future__ import annotations

import httpx
import pytest
import respx

from diligence.config import FetchSettings
from diligence.roles.planner import _normalise_plan
from diligence.schemas import FindingRecord, ResearchPlan, ResearchTask
from diligence.storage.library import locate_in_text
from diligence.web.fetch import Fetcher, FetchError
from diligence.web.source_tier import classify_source

from .fakes import fake_fetch


# ------------------------------------------------------------- quote checks
TEXT = "Hyflux Ltd entered court-supervised\n  restructuring in May 2018, owing “S$2.95 billion” to creditors."


def test_locate_exact_ignoring_whitespace_case_and_quotes():
    m = locate_in_text(TEXT, 'hyflux ltd entered court-supervised restructuring in may 2018, owing "S$2.95 billion"')
    assert m is not None and m.score == 1.0
    assert m.text.startswith("Hyflux Ltd entered") and "\n" in m.text  # original text returned


def test_locate_fuzzy_minor_typo():
    m = locate_in_text(TEXT, "Hyflux Ltd entered court supervised restructuring in May 2018, owing S$2.95 bilion")
    assert m is not None and 0.85 <= m.score < 1.0


def test_locate_rejects_paraphrase():
    assert locate_in_text(TEXT, "Hyflux went bankrupt in 2018 with debts of three billion dollars") is None
    assert locate_in_text(TEXT, "short") is None


# ------------------------------------------------------------------ store
def test_store_ids_meta_and_findings(services):
    store = services.store
    cid = store.create_case("Due diligence on Acme", "Acme")
    assert [store.next_id(cid, "S") for _ in range(3)] == ["S1", "S2", "S3"]
    assert store.next_id(cid, "E") == "E1"
    store.update_meta(cid, a=1, b="x")
    assert store.update_meta(cid, a=None) == {"b": "x"}
    store.insert_finding(FindingRecord(id="F1", case_id=cid, task_id="T1", statement="s", kind="fact",
                                       significance="low", risk_flag=True, confidence="high",
                                       evidence_ids=["E1"], status="draft"))
    store.update_finding(cid, "F1", status="supported", evidence_ids=["E1", "E2"])
    f = store.list_findings(cid, statuses=["supported"])[0]
    assert f.evidence_ids == ["E1", "E2"] and f.risk_flag is True


async def test_library_add_dedupe_search_and_quote(services):
    cid = services.store.create_case("x")
    doc = await fake_fetch("https://acme.example.com/about")
    rec, new = services.library.add(cid, doc)
    assert new and rec.id == "S1"
    rec2, new2 = services.library.add(cid, doc)
    assert not new2 and rec2.id == "S1"
    hits = services.library.search(cid, "desalination plants")
    assert hits and hits[0]["source_id"] == "S1"
    assert services.library.locate_quote(cid, "S1", "founded in 1989 by Jane Tan") is not None
    assert services.library.read(cid, "S1", 0, 20)["next_offset"] == 20


# ---------------------------------------------------------------- planner
def _task(i, q, p="medium"):
    return ResearchTask(id=i, title=q, dimension="d", question=q, rationale="", seed_queries=[],
                        success_criteria="", priority=p)


def test_normalise_plan_ids_dedupe_cap_and_extension():
    plan = ResearchPlan(objective="o", out_of_scope=[], tasks=[_task("a", "Q1"), _task("b", "Q2", "high"),
                                                               _task("c", "q1"), _task("d", "Q3", "low")])
    out = _normalise_plan(plan, max_tasks=2, existing=None)
    assert [t.id for t in out.tasks] == ["T1", "T2"] and out.tasks[0].question == "Q2"
    ext = ResearchPlan(objective="o", out_of_scope=[], tasks=[_task("T1", "Q9"), _task("T2", "Q2")])
    out2 = _normalise_plan(ext, max_tasks=5, existing=[_task("T1", "Q2"), _task("T2", "Q1")])
    assert [(t.id, t.question) for t in out2.tasks] == [("T3", "Q9")]


# -------------------------------------------------------------------- web
def test_source_tiers():
    assert classify_source("https://www.sec.gov/cgi-bin/browse-edgar") == "official"
    assert classify_source("https://data.gov.sg/x") == "official"
    assert classify_source("https://www.reuters.com/a") == "major_media"
    assert classify_source("https://en.wikipedia.org/wiki/X") == "reference"
    assert classify_source("https://someblog.net/x") == "other"


HTML = """<html><head><title>Acme profile</title></head><body><nav>menu</nav><article><h1>Acme</h1>
<p>{body}</p></article><footer>footer</footer></body></html>"""


@respx.mock
async def test_fetcher_extracts_html_and_rejects_errors():
    body = "Acme Water Ltd is a water treatment company headquartered in Singapore. " * 20
    respx.get("https://acme.test/profile").mock(
        return_value=httpx.Response(200, html=HTML.format(body=body)))
    respx.get("https://acme.test/missing").mock(return_value=httpx.Response(404, html="not found"))
    async with Fetcher(FetchSettings(playwright_enabled=False, blocked_domains=["bad.com"]), None) as f:
        doc = await f.fetch("https://acme.test/profile")
        assert doc.method == "httpx" and "water treatment company" in doc.text and "menu" not in doc.text
        with pytest.raises(FetchError):
            await f.fetch("https://acme.test/missing")
        with pytest.raises(FetchError):
            await f.fetch("https://www.bad.com/x")
        with pytest.raises(FetchError):
            await f.fetch("http://127.0.0.1/admin")
        with pytest.raises(FetchError):
            await f.fetch("file:///etc/passwd")
