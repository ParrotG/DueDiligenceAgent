"""Reviewer agent: challenges the supervisor's reasoning and keeps the user informed.

It checks the inference from evidence to claims, proposes alternative explanations and the
observations that would distinguish them, points out omissions, may test an alternative with a
few searches, writes a plain-language progress note for the user and may ask the user a
non-blocking question. Its comments become review records (V#) on the board.
"""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..schemas import ReviewerTurn, ReviewRecord
from .board import ask_user, board_digest, reviews_block
from .context import AgentContext
from .examples import examples_for
from .prompts import REVIEWER, build_instructions
from .runner import run_agent
from .tools import RESEARCH_TOOLS, list_my_references

REVIEWER_TOOLS = [t for t in RESEARCH_TOOLS if t is not list_my_references] + [ask_user]


def build_reviewer_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="reviewer",
        instructions=build_instructions(REVIEWER, extra=examples_for("reviewer", settings),
                                        language=settings.workflow.report_language,
                                        max_items=settings.workflow.reviewer_max_items or 5),
        model=settings.llm.model_for("reviewer"),
        model_settings=model_settings(settings, "reviewer"),
        tools=list(REVIEWER_TOOLS),
        output_type=ReviewerTurn,
    )


def reviewer_input(services, case_id: str, reason: str, recent: list[str]) -> str:
    store = services.store
    parts = [f"## Why you are consulted now\n{reason}", board_digest(services, case_id)]
    answered = [v for v in store.list_items(case_id, "review") if v.status != "open"]
    if answered:
        parts.append("## Earlier comments and the supervisor's responses\n" + reviews_block(answered[-12:]))
    if recent:
        parts.append("## Recent research results\n" + "\n\n".join(recent))
    parts.append("Review now.")
    return "\n\n".join(parts)


async def run_review(services, case_id: str, round_no: int, reason: str, recent: list[str]) -> ReviewerTurn:
    store = services.store
    ctx = AgentContext.for_role(services, case_id, role="reviewer", stage="investigating", task_id=f"R{round_no}")
    agent = build_reviewer_agent(services.settings)
    turn: ReviewerTurn = await run_agent(ctx, agent, reviewer_input(services, case_id, reason, recent),
                                         max_turns=services.workflow_for(case_id).reviewer_max_turns,
                                         salvage_turns=0)
    for vid in turn.resolved_reviews:
        v = store.get_item(case_id, vid.strip())
        if isinstance(v, ReviewRecord) and v.status != "dismissed":
            v.status = "addressed"
            v.response = v.response or "resolved (reviewer)"
            store.save_item(case_id, "review", v)
    limit = services.workflow_for(case_id).reviewer_max_items
    items = sorted(turn.items, key=lambda i: not i.blocking)
    if limit and len(items) > limit:
        ctx.emit("warning", f"reviewer: {len(items) - limit} comment(s) over the limit of {limit} dropped")
        items = items[:limit]
    turn.items = items
    for item in turn.items:
        rec = ReviewRecord(id=store.new_board_id(case_id, "review"), round=round_no, target=item.target.strip(),
                           kind=item.kind, comment=item.comment.strip(), suggestion=item.suggestion.strip(),
                           blocking=item.blocking)
        store.save_item(case_id, "review", rec)
    if turn.progress_note.strip():
        ctx.emit("progress", turn.progress_note.strip(), {"ready": turn.ready, "comments": len(turn.items)})
    return turn
