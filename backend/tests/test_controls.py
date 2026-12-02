"""User control over depth and resources, and the efficiency measures.

* depth presets and per-case settings; the token budget (wrap up at 80 %, stop at 100 %);
* "wrap up now", closing a research task and notes to the supervisor;
* context compaction of old tool outputs; the shared search cache;
* few-shot worked examples in the role prompts.
"""

from __future__ import annotations

import httpx
import pytest
from agents import Agent, function_tool
from agents.items import ModelResponse
from agents.models.interface import Model, ModelProvider
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence import schemas
from diligence.api.app import create_app
from diligence.roles.context import AgentContext
from diligence.roles.runner import compact_history, run_agent
from diligence.roles.supervisor import build_supervisor_agent, supervisor_input
from diligence.roles.tools import web_search
from diligence.workflow import investigation
from diligence.workflow.orchestrator import Orchestrator

from .fakes import fake_search, stream_from_response
from .test_report import invoke


# ----------------------------------------------------------------------------- depth presets
def test_depth_presets_and_case_overrides(services):
    wf = services.settings.workflow
    quick = wf.for_case({"depth": "quick"})
    assert quick.max_research_tasks == 4 and quick.search_budget["researcher"] == 6
    assert quick.search_budget["clarify"] == wf.search_budget["clarify"]          # merged, not replaced
    deep = wf.for_case({"depth": "deep", "token_budget": 2_000_000})
    assert deep.max_research_tasks == 16 and deep.token_budget == 2_000_000
    assert wf.for_case({"depth": "unknown"}).max_research_tasks == wf.max_research_tasks
    assert wf.estimate_tokens("quick") < wf.estimate_tokens("deep")

    case_id = services.store.create_case("x")
    services.store.update_meta(case_id, options={"depth": "quick"})
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id="T1")
    assert ctx.max_searches == 6 and ctx.max_fetches == 6
    assert "about 4" in supervisor_input(services, case_id, 1, [], "")


async def test_api_case_options(services):
    app = create_app(services)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/cases", json={"request": "Due diligence on Acme Water", "start": False,
                                                 "depth": "quick", "token_budget": 900000})
            assert r.status_code == 201 and r.json()["options"]["depth"] == "quick"
            case_id = r.json()["id"]
            assert (await c.post("/api/cases", json={"request": "Acme", "start": False, "depth": "x"})).status_code == 400
            r = await c.patch(f"/api/cases/{case_id}", json={"depth": "deep", "token_budget": 0})
            assert r.json()["options"] == {"auto": False, "depth": "deep", "token_budget": 0}
            # wrap-up only during the investigation
            assert (await c.post(f"/api/cases/{case_id}/control", json={"action": "wrap_up"})).status_code == 409
            depths = (await c.get("/api/depths")).json()
            assert depths["default"] == "standard" and depths["presets"]["quick"]["max_research_tasks"] == 4
            assert (await c.get(f"/api/cases/{case_id}")).json()["budget"]["depth"] == "deep"


async def test_depth_and_budget_are_chosen_with_the_scope(services):
    orch = Orchestrator(services)
    case_id = await orch.start("Due diligence on Acme Water Ltd")
    out = await orch.advance(case_id)
    payload = out.interrupt.payload
    assert payload["depth"] == "standard" and set(payload["depths"]) == {"quick", "standard", "deep"}
    orch.stop_after = "scope"
    await orch.advance(case_id, {"action": "confirm", "depth": "quick", "token_budget": 1_000_000})
    options = services.store.get_meta(case_id)["options"]
    assert options["depth"] == "quick" and options["token_budget"] == 1_000_000
    assert services.workflow_for(case_id).max_research_tasks == 4


# ----------------------------------------------------------------------------- budget / wrap-up
async def test_token_budget_stops_research_and_the_report_says_so(services):
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water Ltd")
    services.store.update_meta(case_id, options={"token_budget": 1500})
    out = await orch.advance(case_id)
    assert out.status == "done"
    meta = services.store.get_meta(case_id)
    assert meta.get("stopped_by") == "budget"
    events = services.store.list_events(case_id)
    assert any("token budget used up" in e["message"] for e in events)
    synth_prompt = [m for m in services.model_provider.model.calls if m == "synthesizer"]
    assert synth_prompt  # the report is still written
    assert services.store.latest_report(case_id) is not None


async def test_spawn_is_refused_near_the_budget(services):
    from diligence.roles.board import spawn_research

    case_id = services.store.create_case("x")
    services.store.update_meta(case_id, options={"token_budget": 1000})
    services.store.add_tokens(case_id, 850)
    ctx = AgentContext.for_role(services, case_id, role="supervisor", stage="investigating")
    out = await invoke(spawn_research, ctx, question="Anything?", guidance="", question_ids=[], claim_ids=[])
    assert out.startswith("Not dispatched") and services.store.list_tasks(case_id) == []


async def test_wrap_up_stops_research_and_finishes(services, monkeypatch):
    monkeypatch.setattr(investigation, "POLL_S", 0.05)
    model = services.model_provider.model
    pressed = {}

    def hook(task_id, outs):   # the user presses "wrap up" while T1 is researching
        if not pressed:
            pressed["at"] = task_id
            services.store.update_meta(case_id, wrap_up=True)
        return None

    model.research_hook = hook
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water Ltd")
    out = await orch.advance(case_id)
    assert out.status == "done"
    meta = services.store.get_meta(case_id)
    assert meta.get("stopped_by") == "user" and not meta.get("wrap_up")
    assert any("wrapped up" in e["message"] for e in services.store.list_events(case_id))
    assert model.review_calls == 0         # no reviewer round after a wrap-up


async def test_user_closes_a_task_and_writes_to_the_supervisor(services):
    from diligence.schemas import ResearchTask

    app = create_app(services)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            case_id = services.store.create_case("Due diligence on Acme")
            services.store.set_status(case_id, "investigating")
            services.store.add_task(case_id, ResearchTask(id="T1", question="Who owns Acme?"))
            assert (await c.post(f"/api/cases/{case_id}/tasks/T1/close")).json() == {"ok": True}
            assert services.store.get_task(case_id, "T1")["status"] == "cancelled"
            assert (await c.post(f"/api/cases/{case_id}/tasks/T1/close")).status_code == 409
            r = await c.post(f"/api/cases/{case_id}/supervisor_note", json={"text": "Focus on the 2022 bond default."})
            assert r.status_code == 200
    news = services.store.get_meta(case_id)["investigation"]["news"]
    assert any("closed T1" in n for n in news) and any("2022 bond default" in n for n in news)


# ----------------------------------------------------------------------------- compaction
def test_compact_history_cuts_old_long_outputs():
    items = [{"role": "user", "content": "go"}]
    for i in range(8):
        items.append({"type": "function_call", "call_id": f"c{i}", "name": "read", "arguments": "{}"})
        items.append({"type": "function_call_output", "call_id": f"c{i}", "output": f"S{i} page text " + "x" * 5000})
    out, saved = compact_history(items, keep=3, min_chars=1200)
    outputs = [o["output"] for o in out if o.get("type") == "function_call_output"]
    assert all("compacted" in o for o in outputs[:5]) and not any("compacted" in o for o in outputs[5:])
    assert outputs[0].startswith("S0 page text") and saved > 20000
    assert items[2]["output"].endswith("x")            # the original history is untouched
    assert compact_history(items, keep=0, min_chars=1200) == (items, 0)


class BigReadModel(Model):
    def __init__(self):
        self.inputs: list[list] = []

    async def get_response(self, system_instructions, input, *a, **k) -> ModelResponse:
        self.inputs.append(list(input) if isinstance(input, list) else [])
        n = len(self.inputs)
        if n <= 8:
            out = [function_call("big_page", {"n": n}, call_id=f"b{n}")]
        else:
            out = [assistant_message('{"answer": "done", "confidence": "low", "leads": [], "open_issues": [], '
                                     '"queries_tried": []}')]
        return ModelResponse(output=out, usage=Usage(requests=1, total_tokens=10), response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


class _Provider(ModelProvider):
    def __init__(self, model):
        self.model = model

    def get_model(self, name):
        return self.model


@function_tool
def big_page(n: int) -> str:
    """Return a long page."""
    return f"page {n}: " + "lorem ipsum " * 600


async def test_compaction_applies_to_agent_runs(services):
    model = BigReadModel()
    services.model_provider = _Provider(model)
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id="T1")
    agent = Agent[AgentContext](name="r", tools=[big_page], output_type=schemas.ResearchReport, model="m")
    await run_agent(ctx, agent, "go", max_turns=12)
    last = model.inputs[-1]
    outs = [i["output"] if isinstance(i, dict) else i.output for i in last
            if (i.get("type") if isinstance(i, dict) else getattr(i, "type", "")) == "function_call_output"]
    assert sum("compacted" in o for o in outs) == 8 - services.settings.llm.compact_keep_outputs
    assert any(e["kind"] == "compaction" for e in services.store.list_events(case_id))


# ----------------------------------------------------------------------------- search cache
async def test_agents_share_search_results(services):
    calls = []

    async def counting(query, **kw):
        calls.append(query)
        return await fake_search(query, **kw)

    services.searcher.search = counting
    case_id = services.store.create_case("x")
    a = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id="T1")
    b = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id="T2")
    first = await invoke(web_search, a, query="Acme Water  annual report", news=False, recent="")
    second = await invoke(web_search, b, query="acme water annual report", news=False, recent="")
    assert len(calls) == 1 and b.searches == 0
    assert "Already searched by researcher:T1" in second and "About Acme Water" in second
    assert "About Acme Water" in first
    await invoke(web_search, b, query="acme water annual report", news=True, recent="")   # a different search
    assert len(calls) == 2


# ----------------------------------------------------------------------------- few-shot
def test_role_prompts_carry_worked_examples(services):
    agent = build_supervisor_agent(services.settings)
    assert "## Worked examples" in agent.instructions and "spawn_research(" in agent.instructions
    services.settings.memory.few_shot = False
    assert "## Worked examples" not in build_supervisor_agent(services.settings).instructions
    services.settings.memory.few_shot = True


@pytest.mark.parametrize("role", ["supervisor", "researcher", "reviewer", "synthesizer", "editor"])
def test_every_main_role_has_examples(role):
    from diligence.roles.examples import EXAMPLES

    assert "Weak" in EXAMPLES[role] or "blocking" in EXAMPLES[role].lower() or "route" in EXAMPLES[role]


# ----------------------------------------------------------------------------- report writing after a stop
async def test_budget_stop_caps_the_writer_and_completes_a_cut_off_draft(services):
    from diligence.roles.synthesizer import BUDGET_STOP_TURNS, is_cut_off, run_synthesis

    model = services.model_provider.model
    model.cut_off = True
    case_id = services.store.create_case("Due diligence on Acme Water Ltd")
    services.store.update_meta(case_id, stopped_by="budget")
    report = await run_synthesis(services, case_id, 1)
    body = report.sections[-1].body
    assert "excludes the losses from its headline profit" in body      # continued mid-sentence
    assert report.information_gaps and report.timeline and not is_cut_off(report)
    assert report.title == "Due diligence: Acme Water Ltd"              # stray quote dropped
    assert "completer" in model.calls
    messages = [e["message"] for e in services.store.list_events(case_id)]
    assert any(f"at most {BUDGET_STOP_TURNS} writer turns" in m for m in messages)
    assert any("cut off" in m for m in messages)
    model.cut_off = False


def test_writers_are_not_compacted(services):
    assert {"synthesizer", "editor"} <= set(services.settings.llm.compact_skip_roles)
