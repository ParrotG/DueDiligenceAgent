"""Stage 2 – Research brief: scope the subject, expand aliases, detect ambiguity."""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..schemas import IntakeDecision, ResearchBrief
from .context import AgentContext
from .prompts import BRIEF, build_instructions
from .runner import run_agent
from .tools import BRIEF_TOOLS


def build_brief_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="brief_analyst",
        instructions=build_instructions(BRIEF),
        model=settings.llm.model_for("brief"),
        model_settings=model_settings(settings, "brief"),
        tools=list(BRIEF_TOOLS),
        output_type=ResearchBrief,
    )


def _brief_input(
    request: str,
    intake: IntakeDecision | None,
    feedback: str,
    previous: ResearchBrief | None,
) -> str:
    parts = [f"## User request\n{request}"]
    if intake:
        parts.append(
            "## Intake analysis\n"
            f"- subject: {intake.subject}\n- purpose: {intake.purpose or '(not stated)'}\n"
            f"- focus areas: {', '.join(intake.focus_areas) or '(none)'}"
        )
    if previous is not None:
        parts.append(
            "## Previous brief (to be revised)\n" + previous.model_dump_json(indent=1, exclude={"source_ids"})
        )
    if feedback:
        parts.append(
            "## Reviewer feedback (authoritative – follow it, e.g. the chosen candidate entity)\n" + feedback
        )
    parts.append("Produce the research brief.")
    return "\n\n".join(parts)


async def run_brief(
    services,
    case_id: str,
    request: str,
    *,
    intake: IntakeDecision | None = None,
    feedback: str = "",
    previous: ResearchBrief | None = None,
) -> ResearchBrief:
    ctx = AgentContext.for_role(services, case_id, role="brief", stage="briefing")
    agent = build_brief_agent(services.settings)
    brief: ResearchBrief = await run_agent(
        ctx,
        agent,
        _brief_input(request, intake, feedback, previous),
        max_turns=services.settings.workflow.brief_max_turns,
    )
    valid = {s.id for s in services.store.list_sources(case_id)}
    cited = [s for s in brief.source_ids if s in valid]
    brief.source_ids = cited or list(ctx.fetched_sources)
    return brief
