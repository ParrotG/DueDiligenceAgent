"""Stage 4 – Research worker: researcher <-> critic feedback loop for one task.

Round structure::

    researcher (tools: search / fetch / library / record_evidence [+ sandbox shell/python/files])
        -> SubReportDraft
    deterministic check: drop evidence ids that do not exist
    critic (no tools; sees the draft and the quoted evidence)
        -> CriticReview (resolved? weak findings? follow-up queries)
    repeat until resolved or ``worker_max_rounds`` reached

The final draft's findings are persisted with status ``draft`` for the verifier.
"""

from __future__ import annotations

from dataclasses import dataclass

from agents import Agent

from ..llm import model_settings
from ..schemas import (
    CriticReview,
    EvidenceRecord,
    FindingRecord,
    ResearchBrief,
    ResearchTask,
    SubReport,
    SubReportDraft,
)
from .context import AgentContext
from .prompts import CRITIC, RESEARCHER, build_instructions
from .runner import run_agent
from .tools import RESEARCH_TOOLS


def build_researcher_agent(services, sandbox=None) -> Agent[AgentContext]:
    """Researcher agent; a ``SandboxAgent`` with shell/python/file tools when ``sandbox`` is live."""
    settings = services.settings
    kwargs = dict(
        name="researcher",
        instructions=build_instructions(RESEARCHER),
        model=settings.llm.model_for("researcher"),
        model_settings=model_settings(settings, "researcher"),
        tools=list(RESEARCH_TOOLS),
        output_type=SubReportDraft,
    )
    if sandbox is not None:
        return services.sandbox.build_agent(library_dir=sandbox.library_dir, **kwargs)
    return Agent[AgentContext](**kwargs)


def build_critic_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="critic",
        instructions=build_instructions(CRITIC),
        model=settings.llm.model_for("critic"),
        model_settings=model_settings(settings, "critic"),
        output_type=CriticReview,
    )


def brief_digest(brief: ResearchBrief) -> str:
    """Compact subject profile shared with workers (keeps prompts small)."""
    aliases = ", ".join(a.name for a in brief.aliases[:12]) or "-"
    ids = ", ".join(f"{i.scheme}: {i.value}" for i in brief.identifiers[:6]) or "-"
    related = "; ".join(f"{r.name} ({r.relation})" for r in brief.related_entities[:10]) or "-"
    return (
        f"Subject: {brief.subject_name} ({brief.entity_type}; {brief.jurisdiction}; HQ {brief.headquarters})\n"
        f"Website: {brief.website or '-'} | Industry: {brief.industry or '-'}\n"
        f"Identifiers: {ids}\nAliases: {aliases}\nRelated: {related}\n"
        f"Summary: {brief.summary}\n"
        f"Investigation purpose: {brief.investigation_purpose or '-'}"
    )


def _task_block(task: ResearchTask) -> str:
    return (
        f"Task {task.id} [{task.dimension}, priority {task.priority}]: {task.title}\n"
        f"Question: {task.question}\nSuccess criteria: {task.success_criteria}\n"
        f"Seed queries: {'; '.join(task.seed_queries)}"
    )


def _researcher_input(
    brief: ResearchBrief, task: ResearchTask, draft: SubReportDraft | None, review: CriticReview | None, round_no: int
) -> str:
    parts = ["## Subject profile\n" + brief_digest(brief), "## Your task\n" + _task_block(task)]
    if draft is not None and review is not None:
        parts.append(f"## Your previous draft (round {round_no - 1})\n" + draft.model_dump_json(indent=1))
        parts.append(
            "## Critic feedback\n"
            f"coverage {review.coverage_score}/10, evidence {review.evidence_quality}\n"
            f"Issues: {'; '.join(review.issues) or '-'}\n"
            f"Weak findings (indexes): {review.weak_findings}\n"
            f"Instructions: {review.follow_up_instructions}\n"
            f"Suggested queries: {'; '.join(review.suggested_queries)}\n"
            "Produce an improved, complete draft (keep good findings, fix or drop weak ones)."
        )
    parts.append(f"Set task_id to {task.id}.")
    return "\n\n".join(parts)


def _evidence_lines(services, case_id: str, evidence_ids: list[str], ev_map: dict[str, EvidenceRecord]) -> list[str]:
    lines = []
    for eid in evidence_ids:
        ev = ev_map.get(eid)
        if not ev:
            lines.append(f"    {eid}: (unknown evidence id)")
            continue
        src = services.store.get_source(case_id, ev.source_id)
        meta = f"{ev.source_id} {src.tier} {src.site} {src.published or ''}".strip() if src else ev.source_id
        lines.append(f"    {eid} [{meta}]: \"{ev.quote[:500]}\"")
    return lines


def _critic_input(services, case_id: str, brief: ResearchBrief, task: ResearchTask, draft: SubReportDraft,
                  ev_map: dict[str, EvidenceRecord]) -> str:
    lines = [
        "## Subject profile\n" + brief_digest(brief),
        "## Task\n" + _task_block(task),
        "## Draft answer\n" + draft.answer_summary,
        "## Findings",
    ]
    for i, f in enumerate(draft.findings):
        lines.append(f"[{i}] ({f.kind}, significance {f.significance}, confidence {f.confidence}, "
                     f"risk={f.risk_flag}) {f.statement}")
        lines.extend(_evidence_lines(services, case_id, f.evidence_ids, ev_map) or ["    (no evidence)"])
    lines.append("## Gaps reported\n" + ("; ".join(draft.gaps) or "-"))
    lines.append("## Queries tried\n" + ("; ".join(draft.queries_tried) or "-"))
    return "\n".join(lines)


@dataclass
class _Progress:
    """Latest researcher draft / critic review; survives a failure in a later round."""

    draft: SubReportDraft | None = None
    review: CriticReview | None = None
    rounds: int = 0


async def _research_rounds(services, case_id, brief, task, ctx, critic_ctx, researcher, critic, sandbox,
                           progress: _Progress) -> None:
    """Researcher <-> critic loop; ``progress`` is updated after every agent run."""
    store = services.store
    wf = services.settings.workflow
    draft: SubReportDraft | None = None
    review: CriticReview | None = None
    for round_no in range(1, wf.worker_max_rounds + 1):
        ctx.reset_budget()
        ctx.emit("stage", f"{task.id} round {round_no}: researching")
        if sandbox is not None:
            await sandbox.sync_library()  # include sources archived by other agents meanwhile
        draft = await run_agent(
            ctx, researcher, _researcher_input(brief, task, draft, review, round_no),
            max_turns=wf.researcher_max_turns, salvage_turns=wf.salvage_turns,
            sandbox_config=sandbox.run_config() if sandbox is not None else None,
        )
        ev_map = {e.id: e for e in store.list_evidence(case_id)}
        for f in draft.findings:
            f.evidence_ids = [e for e in dict.fromkeys(f.evidence_ids) if e in ev_map]
        progress.draft, progress.review, progress.rounds = draft, None, round_no
        review = await run_agent(
            critic_ctx, critic, _critic_input(services, case_id, brief, task, draft, ev_map),
            max_turns=wf.critic_max_turns,
        )
        progress.review = review
        ctx.emit(
            "critic",
            f"{task.id} round {round_no}: coverage {review.coverage_score}/10, evidence "
            f"{review.evidence_quality}, resolved={review.resolved}",
            {"issues": review.issues},
        )
        if review.resolved:
            break


async def run_task(services, case_id: str, brief: ResearchBrief, task: ResearchTask) -> SubReport:
    store = services.store
    wf = services.settings.workflow
    store.update_task(case_id, task.id, status="running")
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="research", task_id=task.id)
    critic_ctx = AgentContext.for_role(services, case_id, role="critic", stage="research", task_id=task.id)
    critic = build_critic_agent(services.settings)

    # One sandbox (container) per research task, shared by all of its researcher rounds.
    progress = _Progress()
    error: str | None = None
    try:
        async with services.sandbox.open(
            workspace_dir=services.settings.case_dir(case_id) / "workspaces" / task.id,
            library_dir=services.library.library_dir(case_id),
            on_warning=lambda msg: ctx.emit("warning", f"{task.id}: {msg}"),
        ) as sandbox:
            if sandbox is not None:
                ctx.emit("sandbox", f"{task.id}: sandbox ready ({sandbox.backend})")
            researcher = build_researcher_agent(services, sandbox)
            await _research_rounds(services, case_id, brief, task, ctx, critic_ctx, researcher, critic, sandbox,
                                   progress)
    except Exception as exc:
        if progress.draft is None:
            raise
        # Keep what the completed rounds produced: the recorded evidence is already stored.
        error = f"{type(exc).__name__}: {exc}"[:500]
        ctx.emit("warning", f"{task.id}: {error}; keeping the round {progress.rounds} draft")

    draft, review, rounds = progress.draft, progress.review, progress.rounds
    assert draft is not None
    store.delete_findings_for_task(case_id, task.id)
    finding_ids: list[str] = []
    dropped = 0
    weak = set(review.weak_findings) if review else set()
    for i, f in enumerate(draft.findings):
        if not f.evidence_ids:
            dropped += 1
            continue
        fid = store.next_id(case_id, "F")
        store.insert_finding(
            FindingRecord(
                id=fid, case_id=case_id, task_id=task.id, statement=f.statement, kind=f.kind,
                significance=f.significance, risk_flag=f.risk_flag,
                confidence="low" if i in weak else f.confidence,
                evidence_ids=f.evidence_ids, status="draft",
                verifier_note="critic: weak evidence" if i in weak else "",
            )
        )
        finding_ids.append(fid)
    gaps = list(draft.gaps)
    if dropped:
        gaps.append(f"{dropped} draft finding(s) discarded for lacking recorded evidence")
        ctx.emit("warning", f"{task.id}: dropped {dropped} finding(s) without evidence")
    report = SubReport(
        task_id=task.id,
        answer_summary=draft.answer_summary,
        finding_ids=finding_ids,
        gaps=gaps,
        queries_tried=list(dict.fromkeys(draft.queries_tried + ctx.queries)),
        resolved=bool(review and review.resolved) and error is None,
        coverage_score=review.coverage_score if review else 0,
        evidence_quality=review.evidence_quality if review else "unreviewed",
        rounds=rounds,
        critic_issues=review.issues if review else [],
    )
    status = "done" if error is None else "partial"
    store.update_task(case_id, task.id, status=status, result=report, rounds=rounds, error=error)
    ctx.emit("task_done", f"{task.id} {status}: {len(finding_ids)} findings"
             + (f", coverage {review.coverage_score}/10" if review else ""))
    return report
