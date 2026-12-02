"""Clarify agent: the dialogue with the user before the investigation.

Scopes the subject (quick identity research), asks for the purpose and proposes the questions
the investigation should answer. Every turn returns a :class:`ClarifyTurn` (a reply to the user
plus the current :class:`CaseScope`); the user edits the questions and confirms, or replies.
"""

from __future__ import annotations

from agents import Agent

from ..llm import model_settings
from ..safety.requests import request_guardrail
from ..schemas import CaseScope, ClarifyTurn
from .context import AgentContext
from .prompts import CLARIFY, build_instructions
from .runner import run_agent
from .tools import CLARIFY_TOOLS


def build_clarify_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="clarify",
        instructions=build_instructions(CLARIFY),
        model=settings.llm.model_for("clarify"),
        model_settings=model_settings(settings, "clarify"),
        tools=list(CLARIFY_TOOLS),
        output_type=ClarifyTurn,
        input_guardrails=[request_guardrail] if settings.guardrails.enabled else [],
    )


def clarify_input(history: list[dict], previous: CaseScope | None) -> str:
    lines = ["## Conversation"]
    for m in history:
        who = "User" if m.get("role") == "user" else "You"
        lines.append(f"{who}: {m.get('text', '').strip()}")
    parts = ["\n".join(lines)]
    if previous is not None:
        parts.append("## Your current scope proposal (update it; keep what the user did not question)\n"
                     + previous.model_dump_json(indent=1))
    parts.append("Reply to the user's latest message and return the updated scope.")
    return "\n\n".join(parts)


def normalise_scope(scope: CaseScope, known_sources: set[str]) -> CaseScope:
    """Renumber questions Q1..Qn, drop empty ones and unknown source ids."""
    qs = [q for q in scope.questions if q.question.strip()]
    for i, q in enumerate(qs, 1):
        q.id = f"Q{i}"
    scope.questions = qs
    scope.source_ids = [s for s in dict.fromkeys(scope.source_ids) if s in known_sources]
    return scope


async def run_clarify(services, case_id: str, history: list[dict], previous: CaseScope | None) -> ClarifyTurn:
    ctx = AgentContext.for_role(services, case_id, role="clarify", stage="clarifying")
    agent = build_clarify_agent(services.settings)
    turn: ClarifyTurn = await run_agent(ctx, agent, clarify_input(history, previous),
                                        max_turns=services.settings.workflow.clarify_max_turns)
    known = {s.id for s in services.store.list_sources(case_id)}
    turn.scope = normalise_scope(turn.scope, known)
    return turn
