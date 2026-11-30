"""A – Learning Gate (with C's retrospective): signals -> lesson proposals -> human approval.

``learn_from_case`` runs after a report is accepted (or on demand from the CLI / API):

1. harvest the approved plan as a few-shot exemplar (B, no LLM);
2. collect reviewer and process signals (deterministic);
3. one tool-less LLM call (the *learning analyst*) drafts at most N lessons;
4. a deterministic screen drops case-specific lessons, names of the case, PII and duplicates;
5. the survivors are stored as ``proposed`` and wait for a reviewer in the inbox.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Literal

from agents import Agent
from pydantic import BaseModel

from ..llm import model_settings
from ..roles.context import AgentContext
from ..roles.runner import run_agent
from .exemplars import case_names, harvest_plan, name_pattern, profile
from .prompts import LEARNER
from .repo import Learning, LearningRepo
from .signals import Signal, process_signals, reviewer_signals

ROLES = ("intake", "brief", "planner", "researcher", "critic", "verifier", "synthesizer", "editor",
         "illustrator", "global")
PII = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d\s().-]{7,}\d")   # e-mail addresses, phone numbers


class LessonProposal(BaseModel):
    kind: Literal["preference", "tactic"]
    scope: Literal[ROLES]
    title: str
    content: str
    rationale: str
    generality: Literal["reusable", "case_specific"]


class LessonBatch(BaseModel):
    proposals: list[LessonProposal]


@dataclass
class LearnResult:
    proposed: list[int] = field(default_factory=list)
    exemplar: int | None = None
    screened_out: list[str] = field(default_factory=list)
    signals: int = 0


async def learn_from_case(services, case_id: str) -> LearnResult:
    cfg, store = services.settings.learning, services.store
    repo = LearningRepo(services.db)
    result = LearnResult(exemplar=harvest_plan(store, repo, case_id))
    signals = reviewer_signals(store, case_id) + process_signals(store, case_id)
    result.signals = len(signals)
    brief_row = store.latest_brief(case_id)
    if not signals or brief_row is None:  # nothing to learn from: no LLM call
        return result

    existing = repo.list(status="approved") + repo.list(status="proposed")
    batch: LessonBatch = await run_agent(
        AgentContext.for_role(services, case_id, role="learner", stage="learning"),
        build_learner_agent(services.settings),
        _learner_input(brief_row[1], signals, [e for e in existing if e.kind != "exemplar"]),
        max_turns=2,
    )
    names = case_names(brief_row[1])
    for proposal in batch.proposals[:cfg.max_proposals]:
        if problem := _screen(proposal, names, existing):
            result.screened_out.append(f"{proposal.title}: {problem}")
            continue
        status = "proposed" if cfg.require_approval else "approved"
        lid = repo.add(kind=proposal.kind, scope=proposal.scope, title=proposal.title[:80],
                       content=proposal.content[:400], rationale=proposal.rationale[:400],
                       status=status, source_case_id=case_id)
        existing.append(repo.get(lid))
        result.proposed.append(lid)
    services.events.emit(case_id, "learning", f"learning: {len(result.proposed)} lesson(s) proposed, "
                         f"{len(result.screened_out)} screened out" + (", plan saved as exemplar" if result.exemplar else ""),
                         stage="learning", agent="learner", data=result.__dict__)
    return result


def build_learner_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="learning_analyst",
        instructions=LEARNER.format(max_proposals=settings.learning.max_proposals),
        model=settings.llm.model_for("learner"),
        model_settings=model_settings(settings, "learner"),
        output_type=LessonBatch,
    )


def _learner_input(brief, signals: list[Signal], active: list[Learning]) -> str:
    def block(title: str, lines: list[str]) -> str:
        return f"## {title}\n" + ("\n".join(lines) if lines else "(none)")

    return "\n\n".join([
        block("Case profile", [f"- {k}: {v}" for k, v in profile(brief).items() if v]),
        block("Reviewer signals", [s.line() for s in signals if s.origin == "reviewer"]),
        block("Process signals", [s.line() for s in signals if s.origin == "process"]),
        block("Active lessons", [f"- ({e.scope}) {e.title}: {e.content}" for e in active]),
        "Draft the lessons.",
    ])


def _screen(p: LessonProposal, names: dict[str, str], existing: list[Learning]) -> str:
    """Return why a proposal must not be stored, or '' if it may go to the inbox."""
    text = f"{p.title} {p.content}"
    if p.generality == "case_specific":
        return "case-specific"
    if any(name_pattern(n).search(text) for n in names):
        return "mentions this case's names"
    if PII.search(text):
        return "contains personal data"
    if any(difflib.SequenceMatcher(None, p.content.lower(), e.content.lower()).ratio() > 0.8 for e in existing):
        return "duplicate of an existing lesson"
    return ""
