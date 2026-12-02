"""Supervisor agent: directs the investigation in stateless rounds over the board.

Each round gets the board digest plus what is new since the last round (finished research,
reviewer comments, user answers, notes from the workflow) and the plan it left for itself. It
acts through board tools (spawn / close research, answers, claims, review responses) and
returns a :class:`SupervisorTurn` that tells the investigation loop what to do next.
"""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..schemas import SupervisorTurn
from .board import SUPERVISOR_BOARD_TOOLS, board_digest
from .context import AgentContext
from .memory_tools import note_lesson
from .examples import examples_for
from .prompts import SUPERVISOR, build_instructions
from .runner import run_agent
from .tools import READ_TOOLS


def build_supervisor_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="supervisor",
        instructions=build_instructions(SUPERVISOR, extra=examples_for("supervisor", settings)),
        model=settings.llm.model_for("supervisor"),
        model_settings=model_settings(settings, "supervisor"),
        tools=list(SUPERVISOR_BOARD_TOOLS) + list(READ_TOOLS) + [note_lesson],
        output_type=SupervisorTurn,
    )


def supervisor_input(services, case_id: str, round_no: int, news: list[str], plan: str) -> str:
    store = services.store
    from ..workflow.budget import budget_line

    wf = services.workflow_for(case_id)
    tasks = store.list_tasks(case_id)
    running = sum(t["status"] == "running" for t in tasks)
    pending = sum(t["status"] == "pending" for t in tasks)
    parts = [f"# Round {round_no}"]
    parts.append("## Your plan from the last round\n" + (plan.strip() or "(first round: make a plan)"))
    parts.append("## New since your last round\n" + ("\n\n".join(news) if news else "(nothing new)"))
    parts.append(board_digest(services, case_id))
    parts.append(
        "## Limits\n"
        f"Research slots: {wf.max_parallel_research} in parallel (running {running}, queued {pending}). "
        f"Reference number of research tasks for a case: about {wf.max_research_tasks} (created so far: {len(tasks)}). "
        f"Round {round_no} of at most {wf.supervisor_max_rounds}." + budget_line(services, case_id)
    )
    return "\n\n".join(parts)


async def run_supervisor_round(services, case_id: str, round_no: int, news: list[str], plan: str) -> SupervisorTurn:
    ctx = AgentContext.for_role(services, case_id, role="supervisor", stage="investigating",
                                task_id=f"R{round_no}")
    agent = build_supervisor_agent(services.settings)
    return await run_agent(ctx, agent, supervisor_input(services, case_id, round_no, news, plan),
                           max_turns=services.workflow_for(case_id).supervisor_max_turns)
