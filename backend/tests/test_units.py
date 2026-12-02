"""Unit tests for storage, library, references, quote checking, links, PDF pages and web helpers."""

from __future__ import annotations

import httpx
import pytest
import respx

from diligence import references as R
from diligence.config import FetchSettings
from diligence.report.citations import clean_citations, cited_in, parse_group, renumber
from diligence.roles.clarify import normalise_scope
from diligence.roles.context import AgentContext
from diligence.roles.tools import find_in_source, list_links, read_pdf_pages
from diligence.schemas import CaseScope, ClaimRecord, QuestionRecord
from diligence.storage.library import locate_in_text
from diligence.web.fetch import Fetcher, FetchError, extract_links
from diligence.web.pdf import extract_text, page_at, split_pages
from diligence.web.source_tier import classify_source

from .fakes import ABOUT_URL, SCOPE, fake_fetch
from .test_report import invoke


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
def test_store_ids_meta_and_board(services):
    store = services.store
    cid = store.create_case("Due diligence on Acme", "Acme")
    assert [store.next_id(cid, "S") for _ in range(3)] == ["S1", "S2", "S3"]
    store.update_meta(cid, a=1, b="x")
    assert store.update_meta(cid, a=None) == {"b": "x"}
    qid = store.new_board_id(cid, "question")
    store.save_item(cid, "question", QuestionRecord(id=qid, question="q?"))
    cid2 = store.new_board_id(cid, "claim")
    store.save_item(cid, "claim", ClaimRecord(id=cid2, kind="hypothesis", statement="s", support=[1]))
    assert (qid, cid2) == ("Q1", "C1")
    q = store.get_item(cid, "Q1")
    q.status = "answered"
    store.save_item(cid, "question", q)
    assert [x.id for x in store.list_items(cid, "question", statuses=["answered"])] == ["Q1"]
    assert isinstance(store.get_item(cid, "C1"), ClaimRecord)


async def test_library_add_dedupe_search_and_quote(services):
    cid = services.store.create_case("x")
    doc = await fake_fetch(ABOUT_URL)
    rec, new = services.library.add(cid, doc)
    assert new and rec.id == "S1" and rec.links == 3
    rec2, new2 = services.library.add(cid, doc)
    assert not new2 and rec2.id == "S1"
    hits = services.library.search(cid, "desalination plants")
    assert hits and hits[0]["source_id"] == "S1"
    assert services.library.locate_quote(cid, "S1", "founded in 1989 by Jane Tan") is not None
    assert services.library.read(cid, "S1", 0, 20)["next_offset"] == 20


async def test_references_record_extend_and_apa(services):
    cid = services.store.create_case("x")
    src, _ = services.library.add(cid, await fake_fetch(ABOUT_URL))
    res = R.record_reference(services, cid, src.id, quotes=["founded in 1989 by Jane Tan", "made up sentence here"],
                             assessment="Company website: first-hand but self-presentation.", reliability="medium",
                             primary=True, by="researcher:T1")
    assert res.new and res.ref.n == 1 and len(res.added) == 1 and len(res.rejected) == 1
    again = R.record_reference(services, cid, src.id, quotes=["founded in 1989 by Jane Tan"], summary="Revenue table",
                               assessment="", by="reviewer")
    assert not again.new and again.ref.n == 1 and [e.kind for e in again.added] == ["summary"]   # duplicate quote skipped
    bad = R.record_reference(services, cid, src.id, quotes=["not in the text at all, really"], assessment="x")
    assert bad.error and bad.rejected
    assert R.reliability(services.store.get_reference(cid, 1)) == "medium"
    apa = R.apa(src)
    assert apa.startswith("*About Acme Water*. (2021, May 1).") and apa.endswith(ABOUT_URL)


def test_citations_parse_renumber_and_clean():
    assert parse_group("3, 5-7") == [3, 5, 6, 7] and cited_in("a [2][4] b [2, 9] c [x] [1](link)") == [2, 4, 9]
    assert renumber("x [7][3] y [3, 9]", {7: 1, 3: 2}) == "x [1][2] y [2]"
    assert cited_in("[2024] SGHC 84 [3]") == [3] and renumber("[2024] SGHC 84 [3]", {3: 1}) == "[2024] SGHC 84 [1]"
    from .test_revision import _report

    rep = _report()
    rep.executive_summary += " [404]"
    assert clean_citations(rep, {1}) >= 2 and "[404]" not in rep.executive_summary and rep.timeline[0].refs == [1]


def test_normalise_scope_renumbers_questions_and_sources():
    scope = CaseScope.model_validate({**SCOPE, "questions": [{"id": "x", "question": "A?", "why": ""},
                                                             {"id": "y", "question": " ", "why": ""},
                                                             {"id": "z", "question": "B?", "why": ""}]})
    out = normalise_scope(scope, {"S1"})
    assert [q.id for q in out.questions] == ["Q1", "Q2"] and out.source_ids == ["S1"]


# -------------------------------------------------------------------- links & PDF pages
def test_extract_links():
    html = ('<a href="/a">Annual report</a><a href="https://x.org/b#c">B</a><a href="mailto:a@b">m</a>'
            '<a href="#top">top</a><a href="/a">dup</a><a href="https://site.test/page">self</a>')
    links = extract_links(html, "https://site.test/page")
    assert [l["url"] for l in links] == ["https://site.test/a", "https://x.org/b"]


async def test_list_links_ranks_by_keywords(services):
    cid = services.store.create_case("x")
    src, _ = services.library.add(cid, await fake_fetch(ABOUT_URL))
    ctx = AgentContext.for_role(services, cid, role="researcher", stage="t", task_id="T1")
    out = await invoke(list_links, ctx, source_id=src.id, keywords="annual report", scope="all", limit=10)
    assert out.splitlines()[1].startswith("- Annual report 2022 — https://acme.example.com/annual-report-2022.pdf")
    ext = await invoke(list_links, ctx, source_id=src.id, keywords="", scope="external", limit=10)
    assert "twitter.com" in ext and "[external]" in ext and "investors" not in ext


def make_pdf(pages: list[list[tuple[int, int, str]]]) -> bytes:
    """A minimal PDF (Helvetica text at (x, y) positions) for extraction tests."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids, page_objs = [], []
    font_id = 3
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for lines in pages:
        stream = "".join(f"BT /F1 11 Tf {x} {y} Td ({t}) Tj ET\n" for x, y, t in lines)
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
        content_id = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {content_id} 0 R "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = "%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out.encode("latin-1")))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    xref = len(out.encode("latin-1"))
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return out.encode("latin-1")


PDF = make_pdf([
    [(72, 780, "Acme Water annual report 2022"), (72, 700, "Income statement")],
    [(72, 760, "Revenue"), (300, 760, "640.0"), (400, 760, "812.4"),
     (72, 740, "Net profit"), (300, 740, "(12.5)"), (400, 740, "40.1")],
])


def test_pdf_layout_text_keeps_table_rows():
    res = extract_text(PDF, engine="docling")
    assert res.engine == "docling" and res.pages == 2
    pages = split_pages(res.text)
    assert "Acme Water annual report 2022" in pages[1]
    assert any(line.split() == ["Revenue", "640.0", "812.4"] for line in pages[2].splitlines())
    assert page_at(res.text, res.text.index("Net profit")) == 2
    fallback = extract_text(PDF, engine="pypdf")
    assert fallback.engine == "pypdf" and "Revenue" in split_pages(fallback.text)[2]


async def test_pdf_page_tools(services):
    from datetime import datetime, timezone

    from diligence.web.fetch import FetchedDocument

    res = extract_text(PDF)
    doc = FetchedDocument(url="https://acme.example.com/ar.pdf", final_url="https://acme.example.com/ar.pdf",
                          status=200, title="Annual report", site="acme.example.com", published=None, author=None,
                          text=res.text, method="pdf", content_type="application/pdf",
                          fetched_at=datetime.now(timezone.utc).isoformat(), pages=res.pages, pdf=PDF)
    cid = services.store.create_case("x")
    src, _ = services.library.add(cid, doc)
    assert src.pages == 2 and services.library.pdf_bytes(cid, src.id) == PDF
    ctx = AgentContext.for_role(services, cid, role="researcher", stage="t", task_id="T1")
    out = await invoke(read_pdf_pages, ctx, source_id=src.id, pages="2")
    assert "--- page 2 ---" in out and "Net profit" in out and "Income statement" not in out
    found = await invoke(find_in_source, ctx, source_id=src.id, keywords="Net profit", window=80)
    assert ", page 2 ---" in found
    res = R.record_reference(services, cid, src.id, quotes=["Income statement"], assessment="filing", primary=True)
    assert res.added[0].page == 1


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
async def test_fetcher_extracts_html_and_rejects_errors(caplog):
    body = "Acme Water Ltd is a water treatment company headquartered in Singapore. " * 20
    respx.get("https://acme.test/profile").mock(
        return_value=httpx.Response(200, html=HTML.format(body=body)))
    respx.get("https://acme.test/missing").mock(return_value=httpx.Response(404, html="not found"))
    respx.get("https://acme.test/forbidden").mock(return_value=httpx.Response(403, text="Forbidden"))
    async with Fetcher(FetchSettings(playwright_enabled=False, blocked_domains=["bad.com"]), None) as f:
        doc = await f.fetch("https://acme.test/profile")
        assert doc.method == "httpx" and "water treatment company" in doc.text and "menu" not in doc.text
        with pytest.raises(FetchError, match="under another URL") as missing:
            await f.fetch("https://acme.test/missing")
        assert missing.value.status == 404
        with pytest.raises(FetchError, match="refuses automated access") as forbidden:
            await f.fetch("https://acme.test/forbidden")
        assert forbidden.value.status == 403
        with pytest.raises(FetchError):
            await f.fetch("https://www.bad.com/x")
        with pytest.raises(FetchError):
            await f.fetch("http://127.0.0.1/admin")
        with pytest.raises(FetchError):
            await f.fetch("file:///etc/passwd")
    assert not [r for r in caplog.records if r.name.startswith("trafilatura") and r.levelno >= 40]


def test_model_settings_request_streamed_usage(settings):
    """Streamed Chat Completions report token usage only when include_usage is requested."""
    from diligence.llm import model_settings

    assert model_settings(settings, "researcher").include_usage is True
    settings.llm.api = "responses"
    assert model_settings(settings, "researcher").include_usage is None


async def test_search_ignores_invalid_recency_filter(settings):
    from diligence.web.search import WebSearcher

    seen = {}
    searcher = WebSearcher(settings.search)
    searcher._call = lambda q, kind, n, t: seen.update(t=t) or []
    searcher.settings.min_interval_s = 0
    await searcher.search("acme", timelimit="}call:default_api:web_search{")
    assert seen["t"] is None


async def test_streamed_parallel_tool_calls_without_index_are_split():
    """Gemini streams parallel tool calls with index=None; each must get its own index."""
    from types import SimpleNamespace as NS

    from diligence.llm import _IndexedToolCallStream

    def chunk(*calls):
        return NS(choices=[NS(index=0, delta=NS(tool_calls=[NS(index=i, id=d, function=NS(arguments=a))
                                                            for i, d, a in calls]))])

    async def gen():
        yield chunk((None, "a", '{"q":'))
        yield chunk((None, None, '"x"}'))           # continuation of call "a"
        yield chunk((None, "b", '{"q":"y"}'), (None, "c", '{"q":"z"}'))
        yield chunk((5, "d", "{}"))                  # an explicit index passes through

    out = [tc.index async for ch in _IndexedToolCallStream(gen()) for tc in ch.choices[0].delta.tool_calls]
    assert out == [0, 0, 1, 2, 5]


def test_provider_errors_keep_their_reason():
    """Gemini returns the error body as a JSON list; the reason must reach the UI."""
    import httpx
    import openai

    from diligence.llm import describe_error

    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    resp = httpx.Response(400, request=req, json=[{"error": {"code": 400, "message": "Please pass a valid API key",
                                                             "status": "INVALID_ARGUMENT"}}])
    exc = openai.BadRequestError("Error code: 400", response=resp, body=None)
    text = describe_error(exc)
    assert "Please pass a valid API key" in text and "DILIGENCE_LLM__API_KEY" in text and "HTTP 400" in text
    assert describe_error(ValueError("boom")) == "ValueError: boom"


def test_report_title_loses_a_stray_quote():
    from diligence.schemas import tidy_title

    assert tidy_title('Report: Sembcorp (Power & Water Screening)"') == "Report: Sembcorp (Power & Water Screening)"
    assert tidy_title('“Acme Water”  review') == "“Acme Water” review"
    assert tidy_title('The "Acme" case') == 'The "Acme" case'
    assert tidy_title("Acme's  report") == "Acme's report"
