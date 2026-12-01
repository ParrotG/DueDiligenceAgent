"""Web API: REST endpoints, the AG-UI workflow stream with checkpoints, annotations and the assistant."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from diligence.api.app import create_app


def sse_events(text: str) -> list[dict]:
    out = []
    for chunk in text.split("\n\n"):
        for line in chunk.splitlines():
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def run_input(thread_id: str, **extra) -> dict:
    return {"threadId": thread_id, "runId": f"run-{uuid.uuid4().hex[:8]}", "messages": [], "tools": [],
            "context": [], "state": {}, "forwardedProps": {}, **extra}


@pytest.fixture
async def client(services):
    app = create_app(services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=60) as c:
            c.app = app
            yield c


async def agui(client, path: str, body: dict) -> list[dict]:
    r = await client.post(path, json=body, headers={"accept": "text/event-stream"})
    assert r.status_code == 200, r.text
    return sse_events(r.text)


def outcome(events: list[dict]) -> dict:
    last = events[-1]
    assert last["type"] in ("RUN_FINISHED", "RUN_ERROR"), last
    return last


async def test_case_lifecycle_over_agui(client, services):
    services.settings.workflow.review_report = True
    r = await client.post("/api/cases", json={"request": "Due diligence on Acme Water Ltd as a potential supplier"})
    assert r.status_code == 201
    case_id = r.json()["id"]
    await client.app.state.runs.wait(case_id)

    # Attach: replay history, then the open checkpoint as an AG-UI interrupt
    evs = await agui(client, "/api/agui/workflow", run_input(case_id, forwardedProps={"after_seq": 0}))
    assert evs[0]["type"] == "RUN_STARTED" and evs[1]["type"] == "STATE_SNAPSHOT"
    assert any(e["type"] == "CUSTOM" and e["name"] == "case_event" for e in evs)
    fin = outcome(evs)
    interrupt = fin["outcome"]["interrupts"][0]
    assert fin["outcome"]["type"] == "interrupt" and interrupt["reason"] == "diligence:confirm_scope"
    assert interrupt["responseSchema"]["properties"]["action"]["enum"] == ["confirm", "reply"]
    assert interrupt["metadata"]["payload"]["scope"]["questions"]

    # Reply to the clarify agent: the stream shows the agent working until the next checkpoint
    evs = await agui(client, "/api/agui/workflow", run_input(case_id, resume=[
        {"interruptId": interrupt["id"], "status": "resolved", "payload": {"action": "reply", "text": "The SGX one."}}]))
    types = [e["type"] for e in evs]
    assert "STEP_STARTED" in types and "SUBAGENT_STARTED" in types and "SUBAGENT_FINISHED" in types
    assert "TEXT_MESSAGE_CONTENT" in types or "TOOL_CALL_START" in types
    assert all(e.get("subagentRunId") for e in evs if e["type"].startswith(("TEXT_MESSAGE", "TOOL_CALL")))
    fin = outcome(evs)
    assert fin["outcome"]["interrupts"][0]["reason"] == "diligence:confirm_scope"

    # Wrong interrupt id is rejected without touching the case
    bad = await agui(client, "/api/agui/workflow", run_input(case_id, resume=[
        {"interruptId": "999", "status": "resolved", "payload": {"action": "confirm"}}]))
    assert outcome(bad)["type"] == "RUN_ERROR"

    scope_id = fin["outcome"]["interrupts"][0]["id"]
    evs = await agui(client, "/api/agui/workflow", run_input(case_id, resume=[
        {"interruptId": scope_id, "status": "resolved", "payload": {"action": "confirm"}}]))
    assert any(e["type"] == "STATE_DELTA" for e in evs)          # live token usage
    fin = outcome(evs)
    review = fin["outcome"]["interrupts"][0]
    assert review["reason"] == "diligence:review_report"
    assert "html" in review["metadata"]["payload"]["files"]

    # REST views
    state = (await client.get(f"/api/cases/{case_id}")).json()
    assert state["interrupt"]["kind"] == "review_report" and state["counts"]["references"] > 0
    assert state["counts"]["questions_by_status"] == {"answered": 2} and state["user_questions"]
    refs = (await client.get(f"/api/cases/{case_id}/references")).json()
    assert refs and refs[0]["apa"] and refs[0]["excerpts"] and refs[0]["source"]["id"]
    assert (await client.get(f"/api/cases/{case_id}/references/{refs[0]['n']}")).json()["n"] == refs[0]["n"]
    assert (await client.get(f"/api/cases/{case_id}/references/999")).status_code == 404
    board = (await client.get(f"/api/cases/{case_id}/board")).json()
    assert len(board["questions"]) == 2 and board["claims"] and board["reviews"] and board["round"] > 0
    scope = (await client.get(f"/api/cases/{case_id}/scope")).json()
    assert scope["confirmed"] and len(scope["conversation"]) == 4
    tasks = (await client.get(f"/api/cases/{case_id}/tasks")).json()
    assert tasks[0]["result"]["answer"] and tasks[0]["refs"]
    srcs = (await client.get(f"/api/cases/{case_id}/sources")).json()
    assert srcs and "path" not in srcs[0] and any(s["ref"] for s in srcs)

    # Answer the reviewer's non-blocking question
    uq = board["user_questions"][0]
    r = await client.post(f"/api/cases/{case_id}/user_questions/{uq['id']}", json={"answer": "Yes, include it."})
    assert r.status_code == 200 and r.json()["status"] == "answered"
    assert (await client.post(f"/api/cases/{case_id}/user_questions/{uq['id']}", json={"answer": "x"})).status_code == 409
    news = services.store.get_meta(case_id)["investigation"]["news"]
    assert any("Yes, include it." in n for n in news)
    text = await client.get(f"/api/cases/{case_id}/sources/{srcs[0]['id']}/text")
    assert text.status_code == 200 and "Acme" in text.text
    reports = (await client.get(f"/api/cases/{case_id}/reports")).json()
    assert reports[0]["files"]["html"] == "report_v1.html"
    page = await client.get(f"/api/cases/{case_id}/files/reports/report_v1.html")
    assert page.status_code == 200 and 'data-block="exec.p1"' in page.text
    assert (await client.get(f"/api/cases/{case_id}/files/../cases.db")).status_code == 404
    blocks = (await client.get(f"/api/cases/{case_id}/reports/1/blocks")).json()

    # Annotate, then request a revision carrying the annotation
    quote = blocks["exec.p1"].split(" ")[0:3]
    r = await client.post(f"/api/cases/{case_id}/annotations", json={
        "report_version": 1, "block": "exec.p1", "quote": " ".join(quote), "kind": "wording",
        "comment": "Say 'supplier' instead of 'company'."})
    assert r.status_code == 201, r.text
    note = r.json()
    assert note["id"] == "N1" and note["section"] == "Executive summary"
    r = await client.post(f"/api/cases/{case_id}/annotations", json={
        "report_version": 1, "block": "exec.p1", "quote": "not in the text", "comment": "x"})
    assert r.status_code == 422

    evs = await agui(client, "/api/agui/workflow", run_input(case_id, resume=[
        {"interruptId": review["id"], "status": "resolved", "payload": {"action": "revise", "instructions": ""}}]))
    assert outcome(evs)["outcome"]["interrupts"][0]["reason"] == "diligence:review_report"
    note = (await client.get(f"/api/cases/{case_id}/annotations")).json()[0]
    assert note["status"] == "submitted" and note["submitted_in"] == 1
    human = [e for e in services.store.list_events(case_id) if e["message"].startswith("report revision requested")]
    assert human and "[N1] wording at exec.p1" in json.loads(human[-1]["data"])["instructions"]

    diff = (await client.get(f"/api/cases/{case_id}/reports/diff", params={"a": 1, "b": 2})).json()
    assert diff["stats"]["same"] + diff["stats"]["changed"] > 0 and diff["blocks"]



async def test_copilot_reads_case_and_needs_approval_to_act(client, services):
    services.settings.workflow.review_report = True
    services.settings.workflow.confirm_scope = False
    case_id = (await client.post("/api/cases", json={"request": "Due diligence on Acme Water Ltd"})).json()["id"]
    await client.app.state.runs.wait(case_id)
    assert services.store.get_case(case_id)["status"] == "await_report_review"

    msg = {"id": "u1", "role": "user", "content": "What is the status?"}
    evs = await agui(client, "/api/agui/copilot", run_input(case_id, messages=[msg]))
    types = [e["type"] for e in evs]
    assert types[0] == "RUN_STARTED" and "TOOL_CALL_START" in types and types[-1] == "RUN_FINISHED"
    assert any(e["type"] == "TOOL_CALL_RESULT" and "await_report_review" in e["content"] for e in evs)
    assert services.store.get_chat(case_id)  # history persisted from MESSAGES_SNAPSHOT

    # An action tool pauses for approval (AG-UI interrupt) and only runs once approved
    msg2 = {"id": "u2", "role": "user", "content": "Please accept the report."}
    evs = await agui(client, "/api/agui/copilot", run_input(case_id, messages=[msg2]))
    fin = outcome(evs)
    assert fin["outcome"]["type"] == "interrupt"
    approval = fin["outcome"]["interrupts"][0]
    assert approval["reason"] == "tool_approval" and approval["metadata"]["tool_name"] == "respond_to_checkpoint"
    assert services.store.get_case(case_id)["status"] == "await_report_review"  # nothing happened yet

    snapshot = next(e for e in reversed(evs) if e["type"] == "MESSAGES_SNAPSHOT")["messages"]
    evs = await agui(client, "/api/agui/copilot", run_input(case_id, messages=snapshot, resume=[
        {"interruptId": approval["id"], "status": "resolved", "payload": {"approved": True}}]))
    assert outcome(evs)["outcome"]["type"] == "success"
    await client.app.state.runs.wait(case_id)
    assert services.store.get_case(case_id)["status"] == "done"


async def test_control_and_settings(client, services, monkeypatch, tmp_path):
    r = await client.post("/api/cases", json={"request": "Due diligence on Acme Water Ltd", "start": False})
    case_id = r.json()["id"]
    assert (await client.post(f"/api/cases/{case_id}/control", json={"action": "pause"})).status_code == 409
    r = await client.post(f"/api/cases/{case_id}/control", json={"action": "start"})
    assert r.status_code == 200 and r.json()["running"] is True
    assert (await client.post(f"/api/cases/{case_id}/control", json={"action": "start"})).status_code == 409
    await client.app.state.runs.wait(case_id)

    view = (await client.get("/api/settings")).json()
    paths = {f["path"]: f for g in view["groups"] for f in g["fields"]}
    assert paths["llm.vision.mode"]["type"] == "enum" and "native" in paths["llm.vision.mode"]["options"]
    assert paths["report.formats"]["type"] == "multi"
    assert "llm.api_key" not in paths and "secrets" in view

    from diligence import config
    from diligence.api import settings_api

    override = tmp_path / "override.toml"
    monkeypatch.setattr(config, "OVERRIDES_FILE", override)
    monkeypatch.setattr(settings_api, "OVERRIDES_FILE", override)
    r = await client.put("/api/settings", json={"changes": {"llm.api_key": "x"}})
    assert r.status_code == 422
    r = await client.put("/api/settings", json={"changes": {"report.max_figures": "lots"}})
    assert r.status_code == 422 and not override.exists()
    new = settings_api.apply_changes({"report.max_figures": 5, "llm.vision.mode": "off"}, [])
    assert new.report.max_figures == 5 and new.llm.vision.mode == "off"
    assert "max_figures = 5" in override.read_text()
    new = settings_api.apply_changes({}, ["report.max_figures"])
    assert "max_figures" not in override.read_text()

    r = await client.delete(f"/api/cases/{case_id}")
    assert r.status_code == 204 and services.store.get_case(case_id) is None
