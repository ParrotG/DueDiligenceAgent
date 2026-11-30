"""Put what was learned into an agent's instructions (in-context learning).

Called once per agent run from ``roles/runner.run_agent``. For the agent's role it appends:

* approved lessons – preferences (A) and tactics (C), role-specific before global;
* worked examples – seed and harvested few-shot exemplars (B);
* source reputation hints for the roles that choose sources (C).

Every application increments the item's ``uses`` counter and is logged as a
``learning_applied`` event, so each lesson can be traced to the runs it influenced.
"""

from __future__ import annotations

from .exemplars import examples_for
from .repo import LearningRepo
from .reputation import source_hints

HINT_ROLES = ("brief", "researcher", "verifier")


def learned_context(services, case_id: str, role: str) -> tuple[str, list[int]]:
    """Text block for ``role`` and the ids of the learned items it contains."""
    cfg, repo = services.settings.learning, LearningRepo(services.db)
    parts: list[str] = []
    lessons = (repo.active(role, "preference") + repo.active(role, "tactic"))[:cfg.max_lessons_per_role]
    if lessons:
        parts.append("## Lessons from earlier cases (approved by reviewers)\n" + "\n".join(
            f"{n}. {item.content}" for n, item in enumerate(lessons, 1)))
    examples, example_ids = examples_for(services.store, repo, case_id, role, cfg.max_exemplars)
    if examples:
        parts.append(examples)
    if cfg.source_hints and role in HINT_ROLES and (hints := source_hints(services.db, cfg.max_source_hints)):
        parts.append(hints)
    return "\n\n".join(parts), [item.id for item in lessons] + example_ids


def with_learnings(ctx, agent):
    """Clone of ``agent`` with the learned context appended (the agent itself if nothing applies)."""
    cfg = ctx.services.settings.learning
    if not cfg.enabled or ctx.role == "learner" or not isinstance(agent.instructions, str):
        return agent
    extra, used = learned_context(ctx.services, ctx.case_id, ctx.role)
    if not extra:
        return agent
    if used:
        LearningRepo(ctx.services.db).mark_used(used)
        if ctx.case_id:
            ctx.emit("learning_applied", f"{len(used)} learned item(s) applied to {ctx.agent_label}", {"ids": used})
    return agent.clone(instructions=f"{agent.instructions}\n\n{extra}")
