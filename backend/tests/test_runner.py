"""Agent-runner behaviour: strict output schemas and graceful max-turns degradation."""

from __future__ import annotations

import json

import pytest
from agents import Agent, AgentOutputSchema
from agents.items import ModelResponse
from agents.models.interface import Model, ModelProvider
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence import schemas
from diligence.roles.context import AgentContext
from diligence.roles.runner import run_agent
from diligence.roles.tools import BRIEF_TOOLS, RESEARCH_TOOLS


@pytest.mark.parametrize("model", [
    schemas.IntakeDecision, schemas.ResearchBrief, schemas.ResearchPlan, schemas.SubReportDraft,
    schemas.CriticReview, schemas.VerificationBatch, schemas.FinalReport,
])
def test_output_types_are_strict_schema_compatible(model):
    schema = AgentOutputSchema(model, strict_json_schema=True).json_schema()
    assert schema["type"] == "object"


def test_tool_schemas_are_strict():
    for tool in [*BRIEF_TOOLS, *RESEARCH_TOOLS]:
        assert tool.strict_json_schema and tool.params_json_schema["additionalProperties"] is False


class LoopingModel(Model):
    """Calls a tool forever unless tool_choice is 'none'."""

    def __init__(self):
        self.n = 0

    async def get_response(self, **kw) -> ModelResponse:
        self.n += 1
        if kw["model_settings"].tool_choice == "none":
            out = [assistant_message(json.dumps({"verdicts": []}))]
        else:
            out = [function_call("search_library", {"query": "x", "limit": 2}, call_id=f"c{self.n}")]
        return ModelResponse(output=out, usage=Usage(requests=1, total_tokens=10), response_id=None)

    def stream_response(self, *a, **k):  # pragma: no cover
        raise NotImplementedError


class LoopingProvider(ModelProvider):
    def __init__(self):
        self.model = LoopingModel()

    def get_model(self, name):
        return self.model


async def test_max_turns_forces_final_answer(services):
    services.model_provider = LoopingProvider()
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="verifier", stage="verifying")
    agent = Agent[AgentContext](name="v", tools=list(BRIEF_TOOLS), output_type=schemas.VerificationBatch, model="m")
    out = await run_agent(ctx, agent, "go", max_turns=3)
    assert out == schemas.VerificationBatch(verdicts=[])
    assert any("hit max_turns" in e["message"] for e in services.store.list_events(case_id))
    runs = services.db.query("SELECT error FROM llm_runs WHERE case_id=?", (case_id,))
    assert any(r["error"] == "finalize_after_max_turns" for r in runs)
