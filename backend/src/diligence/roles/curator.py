"""Memory curator: reviews nominated lessons and files them (see :mod:`diligence.memory`)."""

from __future__ import annotations

from agents import Agent, RunContextWrapper, function_tool

from ..llm import model_settings
from ..schemas import CuratorTurn, LessonNote, LessonRecord
from .context import AgentContext
from .prompts import CURATOR, build_instructions
from .runner import run_agent


def lesson_line(x: LessonRecord) -> str:
    where = "global" if x.scope == "global" else f"case {x.case_id}"
    extra = f" | when: {x.when}" if x.when else ""
    pending = f" | pending proposal: {x.proposal.action}" if x.proposal else ""
    return (f"{x.id} [{where} · {x.kind} · {x.status} · {x.origin} · used {x.uses}x] roles: {', '.join(x.roles)}"
            f"\n  {x.text}{extra}{pending}")


@function_tool
async def search_lessons(ctx: RunContextWrapper[AgentContext], query: str = "", role: str = "",
                         include_retired: bool = False) -> str:
    """Search the memory (all cases and global lessons) by keywords and / or role.

    Args:
        query: Keywords ("" = all).
        role: Only lessons for this role ("" = any).
        include_retired: Also list retired / rejected lessons.
    """
    memory = ctx.context.services.memory
    statuses = None if include_retired else ["active", "proposed"]
    rows = memory.lessons.list(statuses=statuses, role=role.strip().lower())
    words = [w for w in query.lower().split() if len(w) > 2]
    if words:
        rows = [x for x in rows if any(w in f"{x.text} {x.when} {x.why}".lower() for w in words)]
    return "\n".join(lesson_line(x) for x in rows[:40]) or "No matching lessons."


@function_tool
async def get_user_feedback(ctx: RunContextWrapper[AgentContext]) -> str:
    """Everything the user wrote in this case: request, clarify replies, checkpoint decisions,
    annotations, answers to the agents' questions and messages to the case assistant."""
    c = ctx.context
    store = c.services.store
    case = store.get_case(c.case_id) or {}
    lines = [f"Request: {case.get('request', '')}"]
    meta = store.get_meta(c.case_id)
    lines += [f"Clarify reply: {m.get('text', '')}" for m in meta.get("clarify") or [] if m.get("role") == "user"][1:]
    for it in store.list_interrupts(c.case_id):
        r = it.get("response") or {}
        text = "; ".join(f"{k}: {v}" for k, v in r.items() if k not in ("scope",) and v not in ("", None, [], {}))
        if text:
            lines.append(f"Checkpoint {it['kind']}: {text[:800]}")
    lines += [f"Annotation {n.id} on {n.block}: {n.comment}" for n in store.list_annotations(c.case_id)]
    lines += [f"Answer to {u.id} ({u.question}): {u.answer}" for u in store.list_items(c.case_id, "user_question")
              if getattr(u, "answer", "")]
    for m in store.get_chat(c.case_id):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            lines.append(f"To the assistant: {m['content'][:600]}")
    return "\n".join(lines)[:12000]


@function_tool
async def recent_events(ctx: RunContextWrapper[AgentContext], kind: str = "warning", limit: int = 20) -> str:
    """Recent workflow events of this case (warnings, human decisions, render checks ...).

    Args:
        kind: Event kind: warning | human | render_check | report_drafted | stage ...
        limit: Maximum number of events (latest first).
    """
    c = ctx.context
    rows = [e for e in c.services.store.list_events(c.case_id, limit=5000) if e["kind"] == kind.strip()]
    return "\n".join(f"{e['ts']} {e['agent']}: {e['message'][:300]}" for e in rows[-max(1, min(limit, 60)):]) \
        or f"No '{kind}' events."


CURATOR_TOOLS = [search_lessons, get_user_feedback, recent_events]


def build_curator_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="memory_curator",
        instructions=build_instructions(CURATOR),
        model=settings.llm.model_for("curator"),
        model_settings=model_settings(settings, "curator"),
        tools=list(CURATOR_TOOLS),
        output_type=CuratorTurn,
    )


def curator_input(services, case_id: str, notes: list[LessonNote]) -> str:
    store, memory = services.store, services.memory
    case = store.get_case(case_id) or {}
    scope_row = store.latest_scope(case_id)
    subject = scope_row[1].subject_name if scope_row else case.get("title", "")
    parts = [f"## This case\n{case_id}: {case.get('title', '')} (subject: {subject})"]
    lines = []
    for n in notes:
        lines.append(f"- Nomination {n.id} from {n.by}: {n.kind}, suggested for {', '.join(n.roles) or '-'}, "
                     f"{'any case' if n.applies_to == 'any_case' else 'this case'}\n  Text: {n.text}\n  Why: {n.why}"
                     + (f"\n  User quote: \"{n.user_quote}\"" if n.user_quote else "")
                     + (f"\n  Worked example (kept with the lesson): \"{n.example_before[:200]}\" -> "
                        f"\"{n.example_after[:200]}\"" if n.example_after else "")
                     + (f"\n  The user's message: \"{n.user_context[:600]}\"" if n.user_context else ""))
    parts.append("## Nominations\n" + "\n".join(lines))
    roles = {r for n in notes for r in n.roles}
    existing = [x for x in memory.lessons.list(case_id=case_id, statuses=["active", "proposed"])
                if not roles or roles & set(x.roles)]
    parts.append("## Existing lessons for these roles (this case and global)\n"
                 + ("\n".join(lesson_line(x) for x in existing[:60]) or "(none yet)"))
    parts.append("Decide now.")
    return "\n\n".join(parts)


async def run_curator(services, case_id: str, notes: list[LessonNote]) -> CuratorTurn:
    ctx = AgentContext.for_role(services, case_id, role="curator", stage="memory")
    return await run_agent(ctx, build_curator_agent(services.settings), curator_input(services, case_id, notes),
                           max_turns=services.settings.memory.curator_max_turns)
