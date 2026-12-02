"""Retrieval (agentic RAG) and the standard protocols: MCP (case library) and A2A (research agent)."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from diligence.api.a2a import A2AResearchClient, research_client
from diligence.api.app import create_app
from diligence.mcp_server import InProcessMCP, build_mcp
from diligence.rag import chunk_spans
from diligence.roles.context import AgentContext
from diligence.roles.tools import ask_library, find_in_source
from diligence.schemas import ResearchTask
from diligence.web.fetch import FetchedDocument
from diligence.workflow.orchestrator import Orchestrator
from diligence import references as R

from .test_report import invoke

ANNUAL = "\n".join([
    "[Page 1]", "Acme Water Ltd Annual Report 2022. Chairman's statement: a difficult year for the Group.",
    "[Page 2]", "Financial review. Revenue for FY2022 was SGD 640.0 million, down from SGD 812.4 million, as two "
    "desalination projects in the Middle East were delayed. " + "Operational details follow. " * 8,
    "[Page 3]", "Contingent liabilities. In May 2022 a former contractor filed a writ of summons against the "
    "Company in the High Court claiming SGD 45 million for unpaid works. The Company disputes the claim. "
    + "Further notes on provisions. " * 8,
    "[Page 4]", "Independent auditor's report. KPMG LLP expressed an unmodified opinion with an emphasis of "
    "matter on going concern.",
])


def _doc(url: str, text: str, pages: int = 0) -> FetchedDocument:
    return FetchedDocument(url=url, final_url=url, status=200, title="Acme Water Annual Report 2022", site="acme",
                           published="2023-04-01", author=None, text=text, method="pdf" if pages else "httpx",
                           content_type="application/pdf" if pages else "text/html",
                           fetched_at=datetime.now(timezone.utc).isoformat(), pages=pages)


def _case_with_library(services) -> tuple[str, str]:
    case_id = services.store.create_case("Due diligence on Acme Water")
    services.store.set_title(case_id, "Acme Water Ltd")
    rec, _ = services.library.add(case_id, _doc("https://acme.example.com/ar2022.pdf", ANNUAL, pages=4))
    other, _ = services.library.add(case_id, _doc("https://news.example.com/acme",
                                                  "Acme Water opened a new office in Dubai in 2023."))
    R.record_reference(services, case_id, rec.id, quotes=["a former contractor filed a writ of summons against the "
                                                          "Company in the High Court"],
                       assessment="annual report, primary", reliability="high", primary=True)
    return case_id, rec.id


# ----------------------------------------------------------------------------- RAG
def test_chunking_cuts_at_sentence_ends_and_overlaps():
    spans = chunk_spans(ANNUAL, 400, 80)
    assert spans[0][0] == 0 and spans[-1][1] == len(ANNUAL)
    assert all(b[0] < a[1] for a, b in zip(spans, spans[1:]))            # overlapping
    assert all(ANNUAL[e - 1] in ".\n " or e == len(ANNUAL) for _, e in spans[:-1])


async def test_ask_library_finds_passages_by_meaning_with_pages(services):
    case_id, sid = _case_with_library(services)
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id="T1")
    # "income" and "lawsuit" do not occur in the text: found through the embedding (meaning)
    out = await invoke(ask_library, ctx, question="How much income did the company make?", source_id=sid, k=2)
    assert "SGD 640.0 million" in out and "page 2" in out and "meaning" in out
    out = await invoke(ask_library, ctx, question="Is there a lawsuit against Acme?", source_id="", k=3)
    assert "writ of summons" in out and "page 3" in out and "cited as [1]" in out
    # the exact tool still finds exact words
    assert "KPMG LLP" in await invoke(find_in_source, ctx, source_id=sid, keywords="KPMG")
    stats = services.rag.stats(case_id)
    assert stats["sources"] == 2 and stats["embedded"] == stats["chunks"] > 4


async def test_retrieval_falls_back_to_keywords_without_embeddings(services):
    services.rag.embedder = None
    case_id, sid = _case_with_library(services)
    passages = await services.rag.search(case_id, "writ of summons High Court")
    assert passages and passages[0].via == "keywords" and passages[0].page == 3


# ----------------------------------------------------------------------------- MCP
async def test_mcp_server_in_process(services):
    case_id, sid = _case_with_library(services)
    async with InProcessMCP(build_mcp(services, case_id)) as server:
        names = {t.name for t in await server.list_tools()}
        assert {"search_references", "get_reference", "ask_library", "find_in_source", "case_overview"} <= names
        r = await server.call_tool("get_reference", {"n": 1})
        assert "writ of summons" in r.content[0].text
        r = await server.call_tool("ask_library", {"question": "lawsuit by a contractor", "k": 2})
        assert "writ of summons" in r.content[0].text and "page 3" in r.content[0].text


async def test_mcp_over_streamable_http(services):
    from agents.mcp import MCPServerStreamableHttp

    case_id, _ = _case_with_library(services)
    app = create_app(services)
    async with app.router.lifespan_context(app):
        import httpx2  # the HTTP client of the MCP SDK v2

        def factory(headers=None, timeout=None, auth=None):
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost", headers=headers,
                                      timeout=timeout, auth=auth)

        async with MCPServerStreamableHttp({"url": "http://localhost/mcp", "httpx_client_factory": factory}) as server:
            names = {t.name for t in await server.list_tools()}
            assert {"list_cases", "search_references", "ask_library"} <= names
            r = await server.call_tool("list_cases", {})
            assert case_id in r.content[0].text
            r = await server.call_tool("search_references", {"case_id": case_id, "query": "writ"})
            assert "[1]" in r.content[0].text


# ----------------------------------------------------------------------------- A2A
async def test_a2a_agent_card_and_research_task(services):
    app = create_app(services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            card = (await c.get("/.well-known/agent-card.json")).json()
            assert card["url"] == "http://t/a2a" and card["skills"][0]["id"] == "research_question"
            case_id = await Orchestrator(services).start("Due diligence on Acme Water")
            body = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": {
                "kind": "message", "role": "user", "messageId": "m1", "contextId": case_id,
                "parts": [{"kind": "text", "text": "Research litigation against Acme Water"}]}}}
            res = (await c.post("/a2a", json=body)).json()["result"]
            assert res["kind"] == "task" and res["status"]["state"] == "completed"
            data = res["artifacts"][0]["parts"][0]["data"]
            assert data["refs"] and "[1]" in data["answer"]
            got = (await c.post("/a2a", json={"jsonrpc": "2.0", "id": 2, "method": "tasks/get",
                                              "params": {"id": res["id"]}})).json()["result"]
            assert got["status"]["state"] == "completed"
            err = (await c.post("/a2a", json={"jsonrpc": "2.0", "id": 3, "method": "tasks/cancel",
                                              "params": {"id": res["id"]}})).json()["error"]
            assert err["code"] == -32002
            err = (await c.post("/a2a", json={"jsonrpc": "2.0", "id": 4, "method": "message/send", "params": {
                "message": {"parts": [{"kind": "text", "text": "x"}], "contextId": "nope"}}})).json()["error"]
            assert err["code"] == -32602
            assert (await c.post("/a2a", json={"jsonrpc": "2.0", "id": 5, "method": "x"})).json()["error"]["code"] \
                == -32601


async def test_investigation_delegates_research_over_a2a(services):
    services.settings.workflow.research_transport = "a2a"
    app = create_app(services)
    async with app.router.lifespan_context(app):
        services.a2a_transport = httpx.ASGITransport(app=app)
        assert isinstance(research_client(services), A2AResearchClient)
        orch = Orchestrator(services, auto=True)
        case_id = await orch.start("Due diligence on Acme Water Ltd")
        out = await orch.advance(case_id)
        assert out.status == "done"
    tasks = services.store.list_tasks(case_id)
    assert tasks and all(t["status"] == "done" for t in tasks) and all(t["refs"] for t in tasks)
    services.settings.workflow.research_transport = "local"


async def test_a2a_client_reports_remote_failures(services):
    app = create_app(services)
    async with app.router.lifespan_context(app):
        client = A2AResearchClient("http://t", transport=httpx.ASGITransport(app=app))
        case_id = services.store.create_case("x")

        def boom(task_id, outs):
            raise RuntimeError("model unavailable")

        services.model_provider.model.research_hook = boom
        services.store.add_task(case_id, ResearchTask(id="T1", question="Anything?"))
        try:
            await client.run_task(case_id, services.store.get_task(case_id, "T1")["task"])
        except RuntimeError as exc:
            assert "remote research failed" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("expected a failure")
        assert services.store.get_task(case_id, "T1")["status"] == "failed"
