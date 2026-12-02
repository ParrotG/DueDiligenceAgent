"""Memory: nomination -> curator -> gate -> prompts; user decisions; API; report download names."""

from __future__ import annotations

import httpx
import pytest

from diligence.api.app import create_app
from diligence.schemas import CaseScope, CuratorDecision, CuratorTurn, LessonNote
from diligence.workflow.orchestrator import Orchestrator

from .fakes import SCOPE


def _case(services, request: str = "Due diligence on Acme Water Ltd. From now on, always use tables for figures.") -> str:
    store = services.store
    case_id = store.create_case(request, title="Acme Water Ltd")
    store.save_scope(case_id, CaseScope.model_validate(SCOPE), confirmed=True)
    return case_id


def _note(services, case_id: str, text: str, **kw):
    note = LessonNote(case_id=case_id, by=kw.pop("by", "editor"), text=text, **kw)
    return services.memory.lessons.add_note(note)


def _decide(**kw) -> CuratorDecision:
    base = {"notes": [], "action": "add", "kind": "lesson", "scope": "case", "roles": ["researcher"], "text": "",
            "why": "because"}
    return CuratorDecision(**{**base, **kw})


def test_gate_scopes_and_proposals(services):
    memory = services.memory
    case_id = _case(services)
    n1 = _note(services, case_id, "a")
    n2 = _note(services, case_id, "b")
    n3 = _note(services, case_id, "c")
    n4 = _note(services, case_id, "d")
    n5 = _note(services, case_id, "e")
    out = memory.apply(case_id, [n1, n2, n3, n4, n5], CuratorTurn(decisions=[
        # inferred global lesson -> active for this case + promotion proposal
        _decide(notes=[n1.id], scope="global", text="Check the exchange filings before news articles."),
        # explicit, verified user request -> global at once
        _decide(notes=[n2.id], scope="global", kind="preference", roles=["synthesizer", "writer"],
                text="Use tables for multi-year figures.", user_quote="always use tables for figures", explicit=True),
        # quote the user never wrote -> inferred, needs approval
        _decide(notes=[n3.id], scope="global", text="Keep summaries under 100 words.",
                user_quote="keep it under 100 words", explicit=True),
        # names the subject -> stays with the case
        _decide(notes=[n4.id], scope="global", text="Treat Acme Holdings statements with caution."),
        _decide(notes=[n5.id], action="skip", reason="vague"),
    ]))
    rows = {x.text: x for x in memory.lessons.list()}
    a = rows["Check the exchange filings before news articles."]
    assert (a.scope, a.case_id, a.status, a.proposal.action) == ("case", case_id, "active", "promote")
    b = rows["Use tables for multi-year figures."]
    assert (b.scope, b.case_id, b.origin, b.proposal) == ("global", None, "user", None)
    assert b.roles == ["synthesizer"] and b.evidence[0].quote
    c = rows["Keep summaries under 100 words."]
    assert c.origin == "inferred" and c.scope == "case" and c.proposal.action == "promote"
    d = rows["Treat Acme Holdings statements with caution."]
    assert d.scope == "case" and d.proposal is None and "kept with this case" in out[3]
    assert out[4].startswith("skipped")
    notes = {n.id: n for n in memory.lessons.list_notes(case_id=case_id)}
    assert all(n.status == "done" for n in notes.values()) and notes[n1.id].lesson_id == a.id

    # inferred change to a global lesson -> proposal; the user approves it
    n6 = _note(services, case_id, "f")
    memory.apply(case_id, [n6], CuratorTurn(decisions=[
        _decide(notes=[n6.id], action="update", target=b.id, scope="global", roles=["synthesizer", "editor"],
                kind="preference", text="Use tables for figures over three or more periods.")]))
    b = memory.lessons.get(b.id)
    assert b.text == "Use tables for multi-year figures." and b.proposal.action == "update"
    b = memory.decide(b.id, approve=True)
    assert b.text == "Use tables for figures over three or more periods." and b.roles == ["synthesizer", "editor"]
    assert b.proposal is None

    # case lessons change directly; promotion needs the user
    n7 = _note(services, case_id, "g")
    memory.apply(case_id, [n7], CuratorTurn(decisions=[_decide(notes=[n7.id], action="retire", target=d.id)]))
    assert memory.lessons.get(d.id).status == "retired"
    assert {x.id for x in memory.pending_for(case_id)} == {a.id, c.id}
    a = memory.decide(a.id, approve=True)
    assert a.scope == "global" and a.case_id is None
    c = memory.decide(c.id, approve=False)
    assert c.scope == "case" and c.proposal is None and c.status == "active"
    assert [h["action"] for h in memory.lessons.history(a.id)] == ["added", "approved promote"]

    # another case sees the global lessons but not this case's lessons
    other = _case(services, "Due diligence on Beta Corp")
    seen = {x.id for x in memory.lessons.list(case_id=other)}
    assert a.id in seen and b.id in seen and c.id not in seen
    services.store.delete_case(case_id)
    assert memory.lessons.get(c.id) is None and memory.lessons.get(a.id) is not None


def test_lessons_reach_the_prompts_of_their_roles(services):
    memory = services.memory
    memory.create(text="Start with the company registry.", kind="lesson", roles=["clarify"], scope="global")
    memory.create(text="Use tables for multi-year figures.", roles=["synthesizer"], scope="global")
    services.settings.memory.max_per_role = 1
    block = memory.prompt_block("clarify", "")
    assert "Start with the company registry." in block and "tables" not in block
    services.settings.memory.max_per_role = 12


async def test_injection_and_use_are_recorded(services):
    memory = services.memory
    rec = memory.create(text="Start with the company registry.", kind="lesson", roles=["clarify"], scope="global")
    orch = Orchestrator(services, stop_after="scope")
    case_id = await orch.start("Due diligence on Acme Water")
    await orch.advance(case_id)
    prompt = services.model_provider.model.instructions["clarify"]
    assert "## Lessons and preferences" in prompt and f"[{rec.id}]" in prompt
    assert memory.lessons.get(rec.id).uses >= 1
    events = [e for e in services.store.list_events(case_id) if e["kind"] == "memory"]
    assert any(rec.id in e["message"] for e in events)


async def test_editor_nominates_and_curator_files_it(services):
    services.model_provider.model.learn = True
    orch = Orchestrator(services, auto=False)
    case_id = await orch.start("Due diligence on Acme Water")
    out = await orch.advance(case_id)
    out = await orch.advance(case_id, {"action": "confirm"})
    assert out.interrupt.kind == "review_report"
    wish = "From now on keep the executive summary short"
    out = await orch.advance(case_id, {"action": "revise", "instructions": wish})
    await services.memory.wait_idle()
    notes = services.memory.lessons.list_notes(case_id=case_id)
    assert notes and notes[0].by == "editor" and notes[0].status == "done"
    lesson = services.memory.lessons.get(notes[0].lesson_id)
    # the quote is in the user's revision request and says "from now on" -> global at once
    assert lesson.scope == "global" and lesson.origin == "user" and lesson.status == "active"
    assert set(lesson.roles) == {"synthesizer", "editor"}
    # the worked example travels with the lesson into the prompts (few-shot)
    assert lesson.example_after == "Elevated risk: disclosed issues [1]."
    block = services.memory.prompt_block("synthesizer", case_id)
    assert 'write: "Elevated risk: disclosed issues [1]."' in block and "instead of:" in block
    # the same wish again updates the lesson instead of adding a duplicate
    out = await orch.advance(case_id, {"action": "revise", "instructions": wish})
    await services.memory.wait_idle()
    notes = services.memory.lessons.list_notes(case_id=case_id)
    assert len(notes) == 2 and notes[1].lesson_id == lesson.id and notes[1].outcome.startswith("updated")
    assert len(services.memory.lessons.list()) == 1


@pytest.fixture
async def client(services):
    app = create_app(services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=60) as c:
            yield c


async def test_memory_api(client, services):
    case_id = _case(services)
    r = await client.post("/api/memory", json={"text": "Prefer primary filings.", "roles": ["researcher"],
                                               "kind": "lesson", "scope": "global"})
    assert r.status_code == 200
    lid = r.json()["id"]
    r = await client.post("/api/memory", json={"text": "x x x", "roles": [], "scope": "global"})
    assert r.status_code == 400
    r = await client.patch(f"/api/memory/{lid}", json={"scope": "case", "case_id": case_id, "roles": ["reviewer"]})
    assert r.json()["scope"] == "case" and r.json()["roles"] == ["reviewer"]
    assert [x["id"] for x in (await client.get("/api/memory", params={"case_id": case_id})).json()] == [lid]
    assert (await client.get("/api/memory", params={"case_id": "other"})).json() == []
    r = await client.post(f"/api/memory/{lid}/decision", json={"approve": True})
    assert r.status_code == 400  # nothing pending
    detail = (await client.get(f"/api/memory/{lid}")).json()
    assert [h["action"] for h in detail["history"]] == ["added", "edited"]
    exported = (await client.get("/api/memory/export")).json()
    assert (await client.post("/api/memory/import", json=exported)).json() == {"imported": 1}
    assert (await client.delete(f"/api/memory/{lid}")).json() == {"ok": True}
    assert (await client.get(f"/api/memory/{lid}")).status_code == 404
    cases = (await client.get("/api/cases")).json()
    assert cases[0]["memory_pending"] == 0


async def test_report_download_name(client, services):
    case_id = _case(services)
    reports = services.settings.case_dir(case_id) / "reports"
    reports.mkdir(parents=True)
    (reports / "report_v1.md").write_text("# x")
    r = await client.get(f"/api/cases/{case_id}/files/reports/report_v1.md", params={"download": True})
    assert r.status_code == 200
    assert 'filename="Acme_Water_Ltd_report.md"' in r.headers["content-disposition"]
