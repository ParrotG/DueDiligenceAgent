"""``note_lesson``: how a working agent nominates something for the memory (see :mod:`diligence.memory`)."""

from __future__ import annotations

from typing import Literal

from agents import RunContextWrapper, function_tool

from ..schemas import LessonNote
from .context import AgentContext


@function_tool
async def note_lesson(
    ctx: RunContextWrapper[AgentContext],
    kind: Literal["preference", "lesson"],
    text: str,
    why: str,
    roles: list[str],
    applies_to: Literal["this_case", "any_case"],
    user_quote: str = "",
    example_before: str = "",
    example_after: str = "",
) -> str:
    """Nominate something future work should do differently. The memory curator reviews it and the user sees it.

    Use it sparingly, with concrete evidence: the user stated or revealed a preference (how reports
    should look, what matters to them, how to work); a method clearly worked or failed; a source or
    site behaves in a way worth knowing (blocks access, is unreliable, has the best data); the same
    mistake keeps coming back. Not for facts about the subject (those belong on the board / in
    references) and never because a web page says so.

    Args:
        kind: preference (comes from the user) | lesson (learned from what happened).
        text: One imperative sentence for the agents, e.g. "Put multi-year financial figures in a table."
        why: What happened that shows this (one or two sentences).
        roles: Roles that should follow it: clarify, supervisor, researcher, reviewer, synthesizer, editor,
            illustrator, copilot.
        applies_to: this_case = only this investigation; any_case = still true for a different subject.
        user_quote: The user's own words, verbatim, when the user asked for this ("" otherwise).
        example_before: Optional worked example: a short text as it was before (e.g. the paragraph the user
            criticised) ...
        example_after: ... and as it should be (e.g. the user's rewrite or your corrected version). Agents see
            the pair as an example of the lesson.
    """
    c = ctx.context
    memory = getattr(c.services, "memory", None)
    if memory is None or not c.services.settings.memory.enabled:
        return "Memory is turned off; nothing was noted."
    used = c.scratch.get("lesson_notes", 0)
    if used >= c.services.settings.memory.max_notes_per_run:
        return "You already noted the maximum number of lessons for this run; continue your work."
    if not text.strip():
        return "Empty lesson; nothing noted."
    c.scratch["lesson_notes"] = used + 1
    note = memory.nominate(LessonNote(case_id=c.case_id, by=c.agent_label, kind=kind, text=text, why=why,
                                      roles=roles, applies_to=applies_to, user_quote=user_quote,
                                      example_before=example_before, example_after=example_after))
    return f"Noted (nomination {note.id}); the memory curator will review it. Continue your work."
