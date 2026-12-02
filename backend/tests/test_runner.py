"""Agent-runner behaviour: strict output schemas and graceful max-turns degradation."""

from __future__ import annotations

import json

import pytest

from .fakes import stream_from_response
from agents import Agent, AgentOutputSchema
from agents.items import ModelResponse
from agents.models.interface import Model, ModelProvider
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence import schemas
from diligence.roles.context import AgentContext
from diligence.roles.runner import run_agent
from diligence.roles.board import SUPERVISOR_BOARD_TOOLS
from diligence.roles.reviewer import REVIEWER_TOOLS
from diligence.roles.synthesizer import SYNTH_TOOLS
from diligence.roles.tools import CLARIFY_TOOLS, RESEARCH_TOOLS

REPORT = {"answer": "nothing", "confidence": "low", "leads": [], "open_issues": [], "queries_tried": []}


@pytest.mark.parametrize("model", [
    schemas.ClarifyTurn, schemas.ResearchReport, schemas.SupervisorTurn, schemas.ReviewerTurn,
    schemas.FinalReport, schemas.ReportEditPlan, schemas.FigureSelection,
])
def test_output_types_are_strict_schema_compatible(model):
    schema = AgentOutputSchema(model, strict_json_schema=True).json_schema()
    assert schema["type"] == "object"


def test_tool_schemas_are_strict():
    for tool in [*CLARIFY_TOOLS, *RESEARCH_TOOLS, *SUPERVISOR_BOARD_TOOLS, *REVIEWER_TOOLS, *SYNTH_TOOLS]:
        assert tool.strict_json_schema and tool.params_json_schema["additionalProperties"] is False


class LoopingModel(Model):
    """Calls a tool forever unless tool_choice is 'none'."""

    def __init__(self):
        self.n = 0

    async def get_response(self, **kw) -> ModelResponse:
        self.n += 1
        if kw["model_settings"].tool_choice == "none":
            out = [assistant_message(json.dumps(REPORT))]
        else:
            out = [function_call("search_library", {"query": "x", "limit": 2}, call_id=f"c{self.n}")]
        return ModelResponse(output=out, usage=Usage(requests=1, total_tokens=10), response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


class LoopingProvider(ModelProvider):
    def __init__(self):
        self.model = LoopingModel()

    def get_model(self, name):
        return self.model


async def test_max_turns_forces_final_answer(services):
    services.model_provider = LoopingProvider()
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating")
    agent = Agent[AgentContext](name="v", tools=list(RESEARCH_TOOLS), output_type=schemas.ResearchReport, model="m")
    out = await run_agent(ctx, agent, "go", max_turns=3)
    assert out == schemas.ResearchReport(**REPORT)
    assert any("hit max_turns" in e["message"] for e in services.store.list_events(case_id))
    runs = services.db.query("SELECT error FROM llm_runs WHERE case_id=?", (case_id,))
    assert any(r["error"] == "finalize_after_max_turns" for r in runs)


# ---------------------------------------------------------------------------
# Prompt-based structured output (providers without json_schema, e.g. DeepSeek)
# ---------------------------------------------------------------------------
async def test_full_workflow_in_json_object_mode(services):
    from diligence.workflow.orchestrator import Orchestrator

    services.settings.llm.structured_output = "json_object"
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water Ltd")
    assert (await orch.advance(case_id)).status == "done"
    assert services.store.latest_report(case_id)[1].overall_risk == "elevated"


class RepairModel(Model):
    """First reply: fenced JSON with a schema error; second reply: valid JSON."""

    def __init__(self):
        self.seen = []

    async def get_response(self, **kw) -> ModelResponse:
        self.seen.append(kw)
        assert kw["output_schema"] is None  # no response_format=json_schema sent
        if len(self.seen) == 1:
            text = '```json\n{"answer": "x"}\n```'
        else:
            text = "Sure! " + json.dumps(REPORT)
        return ModelResponse(output=[assistant_message(text)], usage=Usage(requests=1, total_tokens=5),
                             response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


async def test_prompt_json_repair_and_json_mode(services):
    services.settings.llm.structured_output = "json_object"
    provider = LoopingProvider()
    provider.model = RepairModel()
    services.model_provider = provider
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="editor", stage="t")
    agent = Agent[AgentContext](name="c", instructions="check", output_type=schemas.ResearchReport, model="m")
    out = await run_agent(ctx, agent, "go", max_turns=3)
    assert out == schemas.ResearchReport(**REPORT)
    first = provider.model.seen[0]
    assert "JSON Schema" in first["system_instructions"]
    assert first["model_settings"].extra_args == {"response_format": {"type": "json_object"}}
    assert any("invalid JSON" in e["message"] for e in services.store.list_events(case_id))


def test_prompt_json_agent_skips_json_mode_when_tools_present():
    from diligence.roles.runner import prompt_json_agent

    agent = Agent(name="r", instructions="x", tools=list(CLARIFY_TOOLS), output_type=schemas.ClarifyTurn)
    cloned = prompt_json_agent(agent, schemas.ClarifyTurn, json_mode=True)
    assert cloned.output_type is None and not (cloned.model_settings.extra_args or {})


async def test_reasoning_effort_and_extra_body_reach_the_request():
    from agents import OpenAIChatCompletionsModel, RunConfig, Runner
    from openai import AsyncOpenAI
    from openai.types.chat import ChatCompletion

    from diligence.config import Settings
    from diligence.llm import model_settings

    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return ChatCompletion.model_validate({
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    client = AsyncOpenAI(api_key="k", base_url="https://llm.test/v1")
    client.chat.completions.create = fake_create
    s = Settings(llm={"reasoning_effort": "low", "role_reasoning_effort": {"supervisor": "high"},
                      "extra_body": {"thinking": {"type": "enabled"}}})
    model = OpenAIChatCompletionsModel("m", client)
    agent = Agent(name="p", instructions="x", model=model, model_settings=model_settings(s, "supervisor"))
    await Runner.run(agent, "hi", run_config=RunConfig(tracing_disabled=True))
    assert captured["reasoning_effort"] == "high"
    assert captured["extra_body"] == {"thinking": {"type": "enabled"}}


class SearchingModel(Model):
    """Keeps searching until the salvage phase blocks it, then answers."""

    def __init__(self):
        self.outputs: list[str] = []
        self.n = 0

    async def get_response(self, **kw) -> ModelResponse:
        self.n += 1
        items = kw["input"] if isinstance(kw["input"], list) else []
        self.outputs = [str(i.get("output")) for i in items if isinstance(i, dict) and i.get("type") == "function_call_output"]
        if self.outputs and "Research phase is over" in self.outputs[-1]:
            out = [assistant_message(json.dumps(REPORT))]
        else:
            out = [function_call("web_search", {"query": f"acme T1 {self.n}", "news": False, "recent": ""}, call_id=f"s{self.n}")]
        return ModelResponse(output=out, usage=Usage(requests=1, total_tokens=10), response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


@pytest.mark.parametrize("sandboxed", [False, True])
async def test_salvage_phase_blocks_search_and_nudges_evidence(services, tmp_path, sandboxed):
    from diligence.config import SandboxSettings
    from diligence.sandbox import SandboxProvider
    from diligence.roles.tools import web_search

    provider = LoopingProvider()
    provider.model = SearchingModel()
    services.model_provider = provider
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="research", task_id="T1")
    kwargs = dict(name="r", tools=[web_search], output_type=schemas.ResearchReport, model="m")
    if not sandboxed:
        out = await run_agent(ctx, Agent[AgentContext](**kwargs), "go", max_turns=5, salvage_turns=3)
    else:  # SandboxAgent: the salvage run must not reuse the agent instance of the outer run
        sp = SandboxProvider(SandboxSettings(backend="unix_local"))
        (tmp_path / "lib").mkdir()
        async with sp.open(workspace_dir=tmp_path / "ws", library_dir=tmp_path / "lib") as sbx:
            agent = sp.build_agent(library_dir=sbx.library_dir, **kwargs)
            out = await run_agent(ctx, agent, "go", max_turns=5, salvage_turns=3, sandbox_config=sbx.run_config())
    assert out == schemas.ResearchReport(**REPORT)
    outputs = provider.model.outputs
    assert any("not recorded any reference" in o for o in outputs)    # nudge after >= 4 searches
    assert "Research phase is over" in outputs[-1]                     # search disabled in salvage
    assert ctx.finalizing is False
    assert any("salvage phase" in e["message"] for e in services.store.list_events(case_id))
    runs = services.db.query("SELECT error FROM llm_runs WHERE case_id=?", (case_id,))
    assert any(r["error"] == "salvage_after_max_turns" for r in runs)


async def test_follow_up_runs_do_not_re_check_the_input(services):
    """Regression: after max_turns the forced final run used to re-run the input guardrail, which read the
    "budget exhausted" system message as a prompt injection and refused a legitimate case."""
    from agents import GuardrailFunctionOutput, input_guardrail

    seen: list[str] = []

    @input_guardrail(run_in_parallel=False)
    async def guard(ctx, agent, input):
        seen.append(str(input)[:40])
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=len(seen) > 1)

    services.model_provider = LoopingProvider()
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="clarify", stage="clarifying")
    agent = Agent[AgentContext](name="v", tools=list(RESEARCH_TOOLS), output_type=schemas.ResearchReport, model="m",
                                input_guardrails=[guard])
    out = await run_agent(ctx, agent, "Due diligence on Acme", max_turns=3)
    assert out == schemas.ResearchReport(**REPORT) and len(seen) == 1
