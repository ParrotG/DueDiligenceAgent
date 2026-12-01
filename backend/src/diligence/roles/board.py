"""The investigation board: digests for prompts and the tools that change it.

The board is the supervisor's working memory between rounds (it runs stateless rounds):
agreed questions with answers (Q#), claims – observations, hypotheses, conclusions (C#) –,
reviewer comments (V#), questions to the user (U#), research tasks (T#) and the reference
library ([n]).
"""

from __future__ import annotations

from agents import RunContextWrapper, function_tool

from .. import references as R
from ..schemas import CaseScope, ClaimRecord, QuestionRecord, ResearchTask, ReviewRecord, UserQuestionRecord
from .context import AgentContext

QUESTION_STATUSES = ("open", "answered", "partial", "unverifiable", "dropped")
CLAIM_KINDS = ("observation", "hypothesis", "conclusion")
CLAIM_STATUSES = ("open", "supported", "weakened", "refuted", "unverifiable")
LEVELS = ("high", "medium", "low")
ACTIVE_TASKS = ("pending", "running")


def _short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _refs(nums: list[int]) -> str:
    return "".join(f"[{n}]" for n in nums) or "-"


# =============================================================================== digests
def scope_digest(scope: CaseScope) -> str:
    aliases = ", ".join(a.name for a in scope.aliases[:12]) or "-"
    ids = ", ".join(f"{i.scheme}: {i.value}" for i in scope.identifiers[:6]) or "-"
    related = "; ".join(f"{r.name} ({r.relation.replace('_', ' ')})" for r in scope.related_entities[:12]) or "-"
    return (
        f"Subject: {scope.subject_name} ({scope.entity_type}; {scope.jurisdiction}; HQ {scope.headquarters})\n"
        f"Website: {scope.website or '-'} | Industry: {scope.industry or '-'}\n"
        f"Identifiers: {ids}\nAliases: {aliases}\nRelated: {related}\n"
        f"Summary: {scope.summary}\n"
        f"Purpose of the investigation: {scope.purpose or '-'}"
        + (f"\nSignals noted while scoping (unverified): {'; '.join(scope.key_signals)}" if scope.key_signals else "")
    )


def budget_line(services, case_id: str) -> tuple[str, float]:
    store = services.store
    used = int((store.get_case(case_id) or {}).get("total_tokens", 0))
    budget = int(store.get_meta(case_id).get("token_budget") or services.settings.workflow.token_budget)
    if budget <= 0:
        return f"Tokens used so far: {used:,} (no reference budget).", 0.0
    share = used / budget
    warn = services.settings.workflow.budget_warning
    note = ""
    if share >= 1:
        note = " BUDGET REACHED: no new research starts until the user decides; wrap up or set next=\"budget\"."
    elif share >= warn:
        note = " Past the warning level: finish only the most decision-relevant work."
    return f"Tokens used: {used:,} of the reference budget {budget:,} ({share:.0%}).{note}", share


def questions_block(questions: list[QuestionRecord], answer_chars: int = 600) -> str:
    lines = []
    for q in questions:
        conf = f", {q.confidence} confidence" if q.confidence else ""
        lines.append(f"{q.id} [{q.status}{conf}] {q.question}" + (f"  (why: {_short(q.why, 140)})" if q.why else ""))
        if q.answer:
            lines.append(f"    answer: {_short(q.answer, answer_chars)}")
        if q.missing:
            lines.append(f"    missing: {_short(q.missing, 300)}")
    return "\n".join(lines) or "(none)"


def claims_block(claims: list[ClaimRecord], reasoning_chars: int = 400) -> str:
    lines = []
    for c in claims:
        qs = f", re {', '.join(c.question_ids)}" if c.question_ids else ""
        lines.append(f"{c.id} {c.kind} [{c.status}; impact {c.impact}; confidence {c.confidence}{qs}]: {c.statement}")
        lines.append(f"    support {_refs(c.support)}; counter {_refs(c.counter)}"
                     + (f"; reasoning: {_short(c.reasoning, reasoning_chars)}" if c.reasoning else ""))
    return "\n".join(lines) or "(none)"


def reviews_block(reviews: list[ReviewRecord]) -> str:
    lines = []
    for v in reviews:
        tag = "BLOCKING " if v.blocking else ""
        lines.append(f"{v.id} [{tag}{v.kind}{', on ' + v.target if v.target else ''}; {v.status}]: {v.comment}"
                     + (f" — suggestion: {v.suggestion}" if v.suggestion else "")
                     + (f" — response: {v.response}" if v.response else ""))
    return "\n".join(lines) or "(none)"


def tasks_block(tasks: list[dict], answer_chars: int = 220) -> str:
    lines = []
    for t in tasks:
        task: ResearchTask = t["task"]
        line = f"{t['id']} [{t['status']}] {task.question}"
        if task.follow_up_of:
            line += f" (follow-up of {task.follow_up_of})"
        if t["result"] is not None:
            line += f"\n    → {_short(t['result'].answer, answer_chars)} refs {_refs(t['refs'])}"
        elif t.get("error"):
            line += f"\n    error: {_short(t['error'], 160)}"
        lines.append(line)
    return "\n".join(lines) or "(none)"


def user_block(items: list[UserQuestionRecord]) -> str:
    lines = []
    for u in items:
        if u.status == "answered":
            lines.append(f"{u.id} answered: {u.question} → {u.answer}")
        elif u.status == "open":
            lines.append(f"{u.id} open: {u.question} (assuming: {u.default_assumption or '-'})")
    return "\n".join(lines) or "(none)"


def task_report_block(services, case_id: str, row: dict) -> str:
    """Full result of a finished research task (for the supervisor's next round)."""
    task: ResearchTask = row["task"]
    head = f"### {row['id']} [{row['status']}] {task.question}"
    r = row["result"]
    if r is None:
        return f"{head}\nNo result: {row.get('error') or 'unknown error'}"
    parts = [head, f"Answer ({r.confidence} confidence): {r.answer}"]
    if r.open_issues:
        parts.append("Open issues: " + "; ".join(r.open_issues))
    if r.leads:
        parts.append("Leads: " + "; ".join(f"{x.lead} ({x.why})" for x in r.leads))
    if row.get("error"):
        parts.append(f"Note: the task ended early ({_short(row['error'], 200)}); the answer covers what was done.")
    if row["refs"]:
        parts.append("References recorded:\n" + R.digest(services, case_id, row["refs"], excerpt_chars=220,
                                                          max_excerpts=2, assessment_chars=220))
    return "\n".join(parts)


def board_digest(services, case_id: str, *, include_tasks: bool = True) -> str:
    store = services.store
    scope_row = store.latest_scope(case_id)
    parts = []
    if scope_row:
        parts.append("## Subject\n" + scope_digest(scope_row[1]))
    parts.append("## Agreed questions\n" + questions_block(store.list_items(case_id, "question")))
    parts.append("## Claims\n" + claims_block(store.list_items(case_id, "claim")))
    reviews = store.list_items(case_id, "review", statuses=["open"])
    parts.append("## Open review comments\n" + reviews_block(reviews))
    if include_tasks:
        parts.append("## Research tasks\n" + tasks_block(store.list_tasks(case_id)))
    parts.append("## Questions to the user\n" + user_block(store.list_items(case_id, "user_question")))
    n_refs = len(store.reference_numbers(case_id))
    parts.append(f"## References\n{n_refs} recorded (search_references / read_reference to consult them).")
    parts.append("## Budget\n" + budget_line(services, case_id)[0])
    return "\n\n".join(parts)


# =============================================================================== tools
def _valid_refs(c: AgentContext, nums: list[int]) -> tuple[list[int], list[int]]:
    known = c.services.store.reference_numbers(c.case_id)
    ok = [int(n) for n in dict.fromkeys(nums) if int(n) in known]
    bad = [int(n) for n in nums if int(n) not in known]
    return ok, bad


def _emit_board(c: AgentContext, kind: str, message: str, data: dict) -> None:
    c.emit(kind, message, data)


@function_tool
async def spawn_research(ctx: RunContextWrapper[AgentContext], question: str, guidance: str,
                         question_ids: list[str], claim_ids: list[str], follow_up_of: str = "") -> str:
    """Delegate one focused research question to a new research agent (runs in parallel).

    Args:
        question: The precise question to investigate (entity, period, what counts as an answer).
        guidance: Where to look and what to watch for: primary documents, registries, sites, leads
            from earlier tasks; for hypothesis tests, what evidence would confirm AND refute it.
        question_ids: Agreed questions (Q#) this task serves.
        claim_ids: Claims (C#) this task tests, if any.
        follow_up_of: T# of an earlier task this one continues, or "".
    """
    c = ctx.context
    store = c.services.store
    if not question.strip():
        return "A question is required."
    active = store.list_tasks(c.case_id, status=ACTIVE_TASKS)
    norm = " ".join(question.lower().split())
    for t in active:
        if " ".join(t["task"].question.lower().split()) == norm:
            return f"{t['id']} already investigates this question ({t['status']})."
    task_id = store.next_id(c.case_id, "T")
    task = ResearchTask(id=task_id, question=question.strip(), guidance=guidance.strip(),
                        question_ids=[q.strip() for q in question_ids if q.strip()],
                        claim_ids=[x.strip() for x in claim_ids if x.strip()], follow_up_of=follow_up_of.strip())
    store.add_task(c.case_id, task)
    _emit_board(c, "task_created", f"{task_id}: {_short(task.question, 140)}", {"task_id": task_id})
    return f"Queued {task_id}. It starts as soon as a research slot is free."


@function_tool
async def close_research(ctx: RunContextWrapper[AgentContext], task_id: str, reason: str) -> str:
    """Cancel a pending or running research task that is no longer useful.

    Args:
        task_id: T# id.
        reason: Why it is closed.
    """
    c = ctx.context
    row = c.services.store.get_task(c.case_id, task_id.strip())
    if row is None:
        return f"Unknown task {task_id}."
    if row["status"] not in ACTIVE_TASKS:
        return f"{row['id']} is already {row['status']}."
    c.services.store.update_task(c.case_id, row["id"], status="cancelled", error=f"closed by supervisor: {reason}")
    _emit_board(c, "task_closed", f"{row['id']} closed: {_short(reason, 120)}", {"task_id": row["id"]})
    return f"{row['id']} closed."


@function_tool
async def set_answer(ctx: RunContextWrapper[AgentContext], question_id: str, status: str, answer: str,
                     confidence: str, missing: str = "") -> str:
    """Record or update the answer to an agreed question.

    Args:
        question_id: Q# id.
        status: "answered", "partial", "unverifiable", "open" or "dropped".
        answer: The answer, citing references as [n] (conclusions may go beyond single sources when the
            basis is clear).
        confidence: "high", "medium" or "low".
        missing: For partial / unverifiable: what is missing, and how it could be obtained.
    """
    c = ctx.context
    store = c.services.store
    q = store.get_item(c.case_id, question_id.strip())
    if not isinstance(q, QuestionRecord):
        return f"Unknown question {question_id}."
    if status not in QUESTION_STATUSES:
        return f"status must be one of {QUESTION_STATUSES}."
    from ..report.citations import cited_in

    _, bad = _valid_refs(c, cited_in(answer))
    q.status, q.answer, q.missing = status, answer.strip(), missing.strip()
    q.confidence = confidence if confidence in LEVELS else ""
    q.updated_by = c.agent_label
    store.save_item(c.case_id, "question", q)
    _emit_board(c, "board", f"{q.id} {status}: {_short(answer, 120)}", {"item": q.id})
    return f"{q.id} updated." + (f" Warning: unknown reference numbers {bad}." if bad else "")


@function_tool
async def add_question(ctx: RunContextWrapper[AgentContext], question: str, why: str) -> str:
    """Add a question to the board (e.g. one the reviewer showed to be missing).

    Args:
        question: The question.
        why: Its relevance to the user's decision.
    """
    c = ctx.context
    store = c.services.store
    qid = store.new_board_id(c.case_id, "question")
    store.save_item(c.case_id, "question", QuestionRecord(id=qid, question=question.strip(), why=why.strip(),
                                                          origin=c.role, updated_by=c.agent_label))
    _emit_board(c, "board", f"{qid} added: {_short(question, 120)}", {"item": qid})
    return f"Added {qid}."


@function_tool
async def record_claim(ctx: RunContextWrapper[AgentContext], kind: str, statement: str, reasoning: str,
                       support: list[int], counter: list[int], status: str, confidence: str, impact: str,
                       question_ids: list[str], claim_id: str = "") -> str:
    """Record a new claim or update an existing one (give claim_id to update).

    Args:
        kind: "observation" (an anomaly or signal in the evidence), "hypothesis" (a possible
            explanation to test) or "conclusion" (a settled finding).
        statement: The claim in one or two sentences.
        reasoning: How the evidence leads to it (and, for hypotheses, what would refute it).
        support: Reference numbers supporting it.
        counter: Reference numbers speaking against it.
        status: "open", "supported", "weakened", "refuted" or "unverifiable".
        confidence: "high", "medium" or "low".
        impact: Decision impact if true: "high", "medium" or "low".
        question_ids: Agreed questions (Q#) it bears on.
        claim_id: C# of an existing claim to update, or "" for a new claim.
    """
    c = ctx.context
    store = c.services.store
    if kind not in CLAIM_KINDS or status not in CLAIM_STATUSES:
        return f"kind must be one of {CLAIM_KINDS}; status one of {CLAIM_STATUSES}."
    sup, bad1 = _valid_refs(c, support)
    cnt, bad2 = _valid_refs(c, counter)
    fields = dict(kind=kind, statement=statement.strip(), reasoning=reasoning.strip(), support=sup, counter=cnt,
                  status=status, confidence=confidence if confidence in LEVELS else "medium",
                  impact=impact if impact in LEVELS else "medium",
                  question_ids=[q.strip() for q in question_ids if q.strip()])
    if claim_id.strip():
        old = store.get_item(c.case_id, claim_id.strip())
        if not isinstance(old, ClaimRecord):
            return f"Unknown claim {claim_id}."
        rec = old.model_copy(update=fields)
    else:
        rec = ClaimRecord(id=store.new_board_id(c.case_id, "claim"), created_by=c.agent_label, **fields)
    store.save_item(c.case_id, "claim", rec)
    _emit_board(c, "board", f"{rec.id} {kind} [{status}]: {_short(statement, 120)}", {"item": rec.id})
    bad = bad1 + bad2
    return f"{'Updated' if claim_id.strip() else 'Recorded'} {rec.id}." + (
        f" Ignored unknown reference numbers {bad}." if bad else "")


@function_tool
async def respond_review(ctx: RunContextWrapper[AgentContext], review_id: str, status: str, response: str) -> str:
    """Respond to a reviewer comment.

    Args:
        review_id: V# id.
        status: "addressed" (acted on it: research dispatched, claim revised ...) or "dismissed" (with reason).
        response: What you did, or why the comment does not hold.
    """
    c = ctx.context
    store = c.services.store
    v = store.get_item(c.case_id, review_id.strip())
    if not isinstance(v, ReviewRecord):
        return f"Unknown review comment {review_id}."
    if status not in ("addressed", "dismissed"):
        return "status must be addressed or dismissed."
    v.status, v.response = status, response.strip()
    store.save_item(c.case_id, "review", v)
    _emit_board(c, "board", f"{v.id} {status}: {_short(response, 120)}", {"item": v.id})
    return f"{v.id} {status}."


@function_tool
async def ask_user(ctx: RunContextWrapper[AgentContext], question: str, default_assumption: str) -> str:
    """Ask the user a question without blocking the work: the investigation continues on the default
    assumption; the answer reaches the supervisor when the user gives it.

    Args:
        question: A short question the user can answer quickly.
        default_assumption: What will be assumed until the user answers.
    """
    c = ctx.context
    store = c.services.store
    open_qs = store.list_items(c.case_id, "user_question", statuses=["open"])
    if len(open_qs) >= 2:
        return "Two questions to the user are already open; wait for their answers."
    uid = store.new_board_id(c.case_id, "user_question")
    from ..storage.store import utcnow

    rec = UserQuestionRecord(id=uid, question=question.strip(), default_assumption=default_assumption.strip(),
                             asked_by=c.agent_label, created_at=utcnow())
    store.save_item(c.case_id, "user_question", rec)
    c.emit("user_question", question.strip(), {"item": uid, "default_assumption": rec.default_assumption})
    return f"Asked the user ({uid}); continuing on the default assumption."


SUPERVISOR_BOARD_TOOLS = [spawn_research, close_research, set_answer, add_question, record_claim, respond_review]
