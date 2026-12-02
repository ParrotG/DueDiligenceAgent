"""Research agent: investigates one question delegated by the supervisor.

It searches, follows links, reads PDFs page by page and records the relevant passages as
references [n] with a source assessment, then answers the question (:class:`ResearchReport`).
There is no separate critic: the supervisor judges the result and follows up where needed.
With a sandbox backend configured, the agent also gets shell / python / file tools in its own
container (one per task).
"""

from __future__ import annotations

from agents import Agent

from ..llm import describe_error, model_settings
from ..report.citations import cited_in
from ..schemas import CaseScope, ClaimRecord, QuestionRecord, ResearchReport, ResearchTask
from .board import scope_digest
from .context import AgentContext
from .examples import examples_for
from .prompts import RESEARCHER, build_instructions
from .runner import run_agent
from .tools import RESEARCH_TOOLS


def build_research_agent(services, sandbox=None) -> Agent[AgentContext]:
    """Research agent; a ``SandboxAgent`` with shell/python/file tools when ``sandbox`` is live."""
    settings = services.settings
    kwargs = dict(
        name="researcher",
        instructions=build_instructions(RESEARCHER, extra=examples_for("researcher", settings)),
        model=settings.llm.model_for("researcher"),
        model_settings=model_settings(settings, "researcher"),
        tools=list(RESEARCH_TOOLS),
        output_type=ResearchReport,
    )
    if sandbox is not None:
        return services.sandbox.build_agent(library_dir=sandbox.library_dir, **kwargs)
    return Agent[AgentContext](**kwargs)


def research_input(services, case_id: str, scope: CaseScope | None, task: ResearchTask) -> str:
    store = services.store
    parts = []
    if scope is not None:
        parts.append("## Subject\n" + scope_digest(scope))
    lines = [f"Task {task.id}: {task.question}"]
    if task.guidance:
        lines.append(f"Guidance from the supervisor: {task.guidance}")
    for qid in task.question_ids:
        q = store.get_item(case_id, qid)
        if isinstance(q, QuestionRecord):
            lines.append(f"Serves {q.id}: {q.question}")
    for cid in task.claim_ids:
        c = store.get_item(case_id, cid)
        if isinstance(c, ClaimRecord):
            lines.append(f"Tests {c.id} ({c.kind}): {c.statement}")
    parts.append("## Your task\n" + "\n".join(lines))
    if task.follow_up_of and (prev := store.get_task(case_id, task.follow_up_of)) and prev["result"]:
        r = prev["result"]
        parts.append(f"## Earlier task {prev['id']} (you continue it)\nQuestion: {prev['task'].question}\n"
                     f"Answer: {r.answer}\nOpen issues: {'; '.join(r.open_issues) or '-'}\n"
                     f"Queries tried: {'; '.join(r.queries_tried) or '-'}")
    searched = [r for r in store.recent_searches(case_id, 40) if not r["agent"].endswith(f":{task.id}")]
    if searched:
        parts.append("## Searches other agents already ran in this case (results are cached; do not repeat them)\n"
                     + "\n".join(f"- {r['query'].split('|')[0]} ({r['agent']})" for r in searched[:25]))
    n = len(store.reference_numbers(case_id))
    parts.append(f"The case library holds {len(store.list_sources(case_id))} archived sources and {n} references; "
                 "check them first.")
    return "\n\n".join(parts)


async def run_research(services, case_id: str, task: ResearchTask) -> ResearchReport:
    """Run one research task and persist its result (status done / partial; raises if nothing useful)."""
    store = services.store
    store.update_task(case_id, task.id, status="running")
    scope_row = store.latest_scope(case_id)
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating", task_id=task.id)
    ctx.emit("task_started", f"{task.id}: {task.question[:160]}")
    report: ResearchReport | None = None
    error: str | None = None
    try:
        async with services.sandbox.open(
            workspace_dir=services.settings.case_dir(case_id) / "workspaces" / task.id,
            library_dir=services.library.library_dir(case_id),
            on_warning=lambda msg: ctx.emit("warning", f"{task.id}: {msg}"),
        ) as sandbox:
            if sandbox is not None:
                ctx.emit("sandbox", f"{task.id}: sandbox ready ({sandbox.backend})")
            agent = build_research_agent(services, sandbox)
            report = await run_agent(
                ctx, agent, research_input(services, case_id, scope_row[1] if scope_row else None, task),
                max_turns=services.workflow_for(case_id).researcher_max_turns,
                sandbox_config=sandbox.run_config() if sandbox is not None else None,
                salvage_turns=services.workflow_for(case_id).salvage_turns,
            )
    except Exception as exc:
        if not ctx.refs:
            raise
        # Keep what was recorded: the references are already stored.
        error = describe_error(exc)[:500]
        ctx.emit("warning", f"{task.id}: {error}; keeping {len(ctx.refs)} recorded reference(s)")
        report = ResearchReport(
            answer="The research agent stopped early; see the recorded references "
                   + "".join(f"[{n}]" for n in ctx.refs) + ".",
            confidence="low", leads=[], open_issues=[f"task interrupted: {error}"], queries_tried=list(ctx.queries))
    assert report is not None
    known = store.reference_numbers(case_id)
    refs = [n for n in dict.fromkeys(ctx.refs + cited_in(report.answer)) if n in known]
    report.queries_tried = list(dict.fromkeys(report.queries_tried + ctx.queries))
    status = "done" if error is None else "partial"
    store.update_task(case_id, task.id, status=status, result=report, refs=refs, error=error)
    ctx.emit("task_done", f"{task.id} {status}: {len(refs)} reference(s), {report.confidence} confidence",
             {"task_id": task.id, "refs": refs})
    return report
