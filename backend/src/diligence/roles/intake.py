"""Stage 1 – Intake router: intent classification for incoming user messages."""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..schemas import IntakeDecision
from .context import AgentContext
from .prompts import INTAKE, build_instructions
from .runner import run_agent


def build_intake_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="intake_router",
        instructions=build_instructions(INTAKE),
        model=settings.llm.model_for("intake"),
        model_settings=model_settings(settings, "intake"),
        output_type=IntakeDecision,
    )


async def classify_request(services, message: str) -> IntakeDecision:
    ctx = AgentContext.for_role(services, case_id="", role="intake", stage="intake")
    agent = build_intake_agent(services.settings)
    return await run_agent(ctx, agent, message, max_turns=2, enforce_budget=False)
