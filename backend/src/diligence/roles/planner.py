"""Stage 3 – Research planner: decompose the brief into independent research tasks."""

from __future__ import annotations

import re

from agents import Agent

from ..llm import model_settings
from ..schemas import ResearchBrief, ResearchPlan, ResearchTask
from .context import AgentContext
from .prompts import PLANNER, build_instructions
from .runner import run_agent

_PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def build_planner_agent(settings) -> Agent[AgentContext]:
    wf = settings.workflow
    return Agent[AgentContext](
        name="research_planner",
        instructions=build_instructions(
            PLANNER, max_tasks=wf.max_tasks, dimensions=", ".join(wf.dimensions)
        ),
        model=settings.llm.model_for("planner"),
        model_settings=model_settings(settings, "planner"),
        output_type=ResearchPlan,
    )


def _planner_input(
    brief: ResearchBrief,
    user_notes: str,
    extra_questions: list[str] | None,
    existing: list[ResearchTask] | None,
) -> str:
    parts = ["## Confirmed research brief\n" + brief.model_dump_json(indent=1, exclude={"source_ids", "candidates"})]
    if user_notes:
        parts.append("## Reviewer notes (authoritative)\n" + user_notes)
    if existing:
        lines = [f"- {t.id}: {t.title} — {t.question}" for t in existing]
        parts.append("## Existing tasks (extension mode – do not duplicate)\n" + "\n".join(lines))
    if extra_questions:
        parts.append("## Additional questions to cover with NEW tasks\n" + "\n".join(f"- {q}" for q in extra_questions))
    parts.append("Produce the research plan.")
    return "\n\n".join(parts)


def _normalise_plan(plan: ResearchPlan, max_tasks: int, existing: list[ResearchTask] | None) -> ResearchPlan:
    """Enforce unique sequential ids, drop duplicates and cap the number of tasks."""
    taken = {t.id for t in existing or []}
    start = 1 + max((int(m.group(1)) for t in existing or [] if (m := re.match(r"T(\d+)$", t.id))), default=0)
    seen_questions = {t.question.strip().lower() for t in existing or []}
    tasks: list[ResearchTask] = []
    ranked = sorted(plan.tasks, key=lambda t: _PRIORITY_ORDER.get(t.priority, 1))
    for task in ranked:
        q = task.question.strip().lower()
        if q in seen_questions:
            continue
        seen_questions.add(q)
        tasks.append(task)
        if len(tasks) >= max_tasks:
            break
    counter = start
    for task in tasks:
        while f"T{counter}" in taken:
            counter += 1
        task.id = f"T{counter}"
        taken.add(task.id)
        counter += 1
    plan.tasks = tasks
    return plan


async def run_planner(
    services,
    case_id: str,
    brief: ResearchBrief,
    *,
    user_notes: str = "",
    extra_questions: list[str] | None = None,
    existing: list[ResearchTask] | None = None,
) -> ResearchPlan:
    ctx = AgentContext.for_role(services, case_id, role="planner", stage="planning")
    agent = build_planner_agent(services.settings)
    plan: ResearchPlan = await run_agent(
        ctx,
        agent,
        _planner_input(brief, user_notes, extra_questions, existing),
        max_turns=services.settings.workflow.planner_max_turns,
    )
    limit = services.settings.workflow.max_tasks
    if extra_questions:
        limit = max(1, min(limit, len(extra_questions) * 2))
    return _normalise_plan(plan, limit, existing)
