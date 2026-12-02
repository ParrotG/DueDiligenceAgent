"""Case assistant (right-hand panel): an Agents SDK agent served over AG-UI.

Uses the official ``ag_ui_openai_agents`` integration end to end:

* ``AGUITranslator.to_openai`` / ``to_agui`` convert the AG-UI request and the agent's stream;
* tools that change the case (answering a checkpoint, controlling the run) are declared with
  ``needs_approval=True``: the SDK pauses before running them, the integration ends the AG-UI
  run with a ``tool_approval`` interrupt, and ``resume_tool_calls`` executes the call once the
  user approves it in the panel (server-signed, single use);
* read-only tools let it answer questions from the case's own data (board, references, report).

The page's selection (a reference, a report block, an annotation) arrives as AG-UI ``context``
and is appended to the instructions.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ag_ui.core import EventType, RunAgentInput
from ag_ui.encoder import EventEncoder
from ag_ui_openai_agents import AGUITranslator, ApprovalSigner, resume_tool_calls
from agents import Agent, RunConfig, RunContextWrapper, Runner, function_tool
from agents.result import RunResultStreaming
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..llm import model_settings
from ..report.html_builder import block_texts
from ..schemas import AnnotationRecord
from ..storage.store import CaseStatus as S
from .runs import WAITING, Busy
from .state import case_state

log = logging.getLogger(__name__)
router = APIRouter()
_TRANSLATOR = AGUITranslator()

COPILOT = """\
You are the case assistant of DiligenceBrief, a multi-agent due-diligence system. You help one
human reviewer understand and steer the investigation of case {case_id} ("{title}").

What you can do
* Answer questions from the case's own data with the read tools: case status, the investigation
  board (agreed questions Q# with answers, the supervisor's claims C#, reviewer comments V#),
  references [n] with their excerpts and assessments, archived sources (S#), report blocks and
  reviewer annotations (N#). Cite references as [n]. Never invent facts; say when the case data
  does not cover a question and suggest additional research instead.
* Turn the reviewer's wishes into actions: answer the open checkpoint (confirm the scope or reply
  to the clarify agent, accept / revise the report, redo figures,
  add research) with respond_to_checkpoint, answer a question the agents asked the user with
  answer_agent_question, add annotations to report blocks with add_annotation, and pause /
  resume / cancel / wrap up the background run with control_run. respond_to_checkpoint and control_run
  require the reviewer's approval in the panel; state clearly what you are about to submit.
* Report revisions work best as annotations (one per issue, anchored to the block); then
  submit "revise" with the annotation ids.
* Memory: when the reviewer asks the agents to remember something, or states a preference that
  should hold beyond this request ("always ...", "from now on ...", "in every report ..."), pass it
  on with remember (the memory curator files it; the reviewer can see and edit it under Memory).

Style: concise, factual, plain English, no speculation. The reviewer stays in charge: never
answer a checkpoint the reviewer did not ask you to answer.
"""


@dataclass
class CopilotContext:
    services: Any
    runs: Any
    case_id: str
    user_text: str = ""            # the reviewer's latest message (verifies quotes passed to the memory)
    notes: int = 0


def _ctx(w: RunContextWrapper[CopilotContext]) -> CopilotContext:
    return w.context


# ----------------------------------------------------------------------------- read tools
@function_tool
def get_case_status(w: RunContextWrapper[CopilotContext]) -> str:
    """Current status of the case: stage, open checkpoint, task progress, counts and token use."""
    c = _ctx(w)
    st = case_state(c.services, c.runs, c.case_id)
    keep = {k: st.get(k) for k in ("title", "status", "stage", "running", "pausing", "interrupt", "counts",
                                   "total_tokens", "report_version", "report_status",
                                   "overall_risk", "tasks", "user_questions")}
    return json.dumps(keep, ensure_ascii=False)


@function_tool
def get_board(w: RunContextWrapper[CopilotContext]) -> str:
    """The investigation board: agreed questions with answers, claims, open review comments,
    research tasks and questions to the user."""
    from ..roles.board import board_digest

    c = _ctx(w)
    return board_digest(c.services, c.case_id)[:16000]


@function_tool
def search_references(w: RunContextWrapper[CopilotContext], query: str, limit: int = 8) -> str:
    """Search the case's references [n] (excerpts and assessments).

    Args:
        query: Keywords.
        limit: Maximum number of references.
    """
    from .. import references as R

    c = _ctx(w)
    refs = R.search(c.services, c.case_id, query, limit=max(1, min(limit, 15)))
    if not refs:
        return "No matching references."
    sources = {s.id: s for s in c.services.store.list_sources(c.case_id)}
    return "\n".join(R.ref_digest(r, sources.get(r.source_id), excerpt_chars=240, max_excerpts=2) for r in refs)


@function_tool
def get_reference(w: RunContextWrapper[CopilotContext], n: int) -> str:
    """A reference [n] with all its excerpts, assessments and the APA entry.

    Args:
        n: Reference number.
    """
    from .. import references as R

    c = _ctx(w)
    ref = c.services.store.get_reference(c.case_id, int(n))
    if ref is None:
        return f"No reference [{n}]."
    return R.ref_detail(ref, c.services.store.get_source(c.case_id, ref.source_id))[:12000]


@function_tool
def search_sources(w: RunContextWrapper[CopilotContext], query: str, limit: int = 6) -> str:
    """Keyword search over the archived source texts (S#). Returns matching passages.

    Args:
        query: Keywords to look for.
        limit: Maximum number of hits.
    """
    c = _ctx(w)
    hits = c.services.library.search(c.case_id, query, limit=max(1, min(limit, 12)))
    return json.dumps(hits, ensure_ascii=False, default=str)[:12000] if hits else "No matching passages."


def _report_blocks(c: CopilotContext, version: int | None) -> tuple[int, dict[str, str]]:
    row = c.services.store.get_report(c.case_id, version) if version else c.services.store.latest_report(c.case_id)
    if row is None:
        raise KeyError("no report yet")
    v = row[0]
    path = c.services.settings.case_dir(c.case_id) / "reports" / f"report_v{v}.html"
    if not path.is_file():
        raise KeyError(f"report v{v} has not been published")
    return v, block_texts(path.read_text("utf-8"))


@function_tool
def get_report_outline(w: RunContextWrapper[CopilotContext], version: int = 0) -> str:
    """Block ids of the report (for annotations) with the first words of each block.

    Args:
        version: Report version (0 = latest).
    """
    c = _ctx(w)
    try:
        v, blocks = _report_blocks(c, version or None)
    except KeyError as exc:
        return str(exc)
    lines = [f"Report v{v} blocks:"] + [f"{k}: {t[:110]}" for k, t in blocks.items()]
    return "\n".join(lines)[:14000]


@function_tool
def get_report_block(w: RunContextWrapper[CopilotContext], block: str, version: int = 0) -> str:
    """Full text of one report block.

    Args:
        block: Block id such as "exec.p2", "s3.p1", "risk.2", "tl.4".
        version: Report version (0 = latest).
    """
    c = _ctx(w)
    try:
        v, blocks = _report_blocks(c, version or None)
    except KeyError as exc:
        return str(exc)
    return f"[v{v} {block}] {blocks[block]}" if block in blocks else f"Unknown block {block} in report v{v}."


@function_tool
def list_annotations(w: RunContextWrapper[CopilotContext], status: str = "") -> str:
    """Reviewer annotations (N#) on the report.

    Args:
        status: Optional filter: open | submitted | resolved | orphaned.
    """
    c = _ctx(w)
    notes = c.services.store.list_annotations(c.case_id, statuses=[status] if status else None)
    rows = [{"id": n.id, "version": n.report_version, "block": n.block, "kind": n.kind, "status": n.status,
             "quote": n.quote[:200], "comment": n.comment} for n in notes]
    return json.dumps(rows, ensure_ascii=False) if rows else "No annotations."


# ----------------------------------------------------------------------------- action tools
@function_tool
def add_annotation(
    w: RunContextWrapper[CopilotContext], block: str, comment: str,
    kind: Literal["factual_error", "wording", "missing", "remove", "figure", "question", "other"] = "other",
    quote: str = "",
) -> str:
    """Add a reviewer annotation to a block of the latest report version.

    Args:
        block: Block id from get_report_outline (e.g. "s2.p3").
        comment: What should change, phrased as an instruction for the report writer.
        kind: Type of the issue.
        quote: Exact text inside the block the comment refers to ("" = whole block).
    """
    c = _ctx(w)
    try:
        v, blocks = _report_blocks(c, None)
    except KeyError as exc:
        return str(exc)
    if block not in blocks:
        return f"Unknown block {block}; call get_report_outline first."
    if quote and quote not in blocks[block]:
        return "The quote does not occur in that block; copy it exactly or leave it empty."
    store = c.services.store
    rec = AnnotationRecord(id=store.next_id(c.case_id, "N"), case_id=c.case_id, report_version=v, block=block,
                           section=section_label(store, c.case_id, v, block), quote=quote, kind=kind,
                           comment=comment.strip())
    store.save_annotation(rec)
    c.services.events.emit(c.case_id, "annotation", f"{rec.id} added on {block} by the assistant",
                           agent="copilot", data={"id": rec.id})
    return f"Annotation {rec.id} added on {block} (report v{v})."


@function_tool(needs_approval=True)
async def respond_to_checkpoint(
    w: RunContextWrapper[CopilotContext],
    action: Literal["confirm", "reply", "accept", "revise", "figures", "research"],
    text: str = "",
    questions: list[str] | None = None,
    annotation_ids: list[str] | None = None,
) -> str:
    """Answer the open workflow checkpoint and continue the investigation (needs the reviewer's approval).

    Args:
        action: scope: confirm | reply; report: accept | revise | figures | research.
        text: Reply to the clarify agent (reply), notes (confirm), or feedback / revision
            instructions (revise, figures; required unless annotations are given).
        questions: scope confirm: the final list of questions (default: as proposed); report research:
            the additional research questions.
        annotation_ids: Annotations (N#) to include in a report revision (default: all open ones).
    """
    c = _ctx(w)
    store = c.services.store
    case = store.get_case(c.case_id)
    pending = store.pending_interrupt(c.case_id)
    if pending is None or case["status"] not in WAITING:
        return "There is no open checkpoint right now."
    response: dict[str, Any] = {"action": action}
    kind = pending["kind"]
    if kind == "confirm_scope":
        if action == "reply":
            response["text"] = text
        else:
            response["notes"] = text
            if questions:
                response["questions"] = [{"question": q, "why": ""} for q in questions]
    else:
        response["instructions" if action == "revise" else "feedback"] = text
        if questions:
            response["questions"] = questions
        if annotation_ids is not None:
            response["annotation_ids"] = annotation_ids
    try:
        c.runs.start(c.case_id, response)
    except (Busy, ValueError) as exc:
        return f"Could not submit: {exc}"
    store_note = f"checkpoint {kind}: {action} submitted via the assistant"
    c.services.events.emit(c.case_id, "human", store_note, agent="copilot", data=response)
    return f"Submitted '{action}' for {kind}; the workflow continues in the background."


@function_tool
def answer_agent_question(w: RunContextWrapper[CopilotContext], item_id: str, answer: str) -> str:
    """Answer a question the agents asked the user (U#, non-blocking) on the reviewer's behalf.

    Args:
        item_id: U# id (see get_case_status -> user_questions).
        answer: The reviewer's answer.
    """
    from ..schemas import UserQuestionRecord
    from ..storage.store import utcnow
    from ..workflow.investigation import Investigation

    c = _ctx(w)
    store = c.services.store
    item = store.get_item(c.case_id, item_id.strip())
    if not isinstance(item, UserQuestionRecord) or item.status != "open":
        return f"{item_id} is not an open question."
    item.answer, item.status, item.answered_at = answer.strip(), "answered", utcnow()
    store.save_item(c.case_id, "user_question", item)
    Investigation(c.services, c.case_id, emit=lambda *a, **k: None).add_news(
        f"The user answered {item.id} ({item.question}): {item.answer}")
    c.services.events.emit(c.case_id, "user_question", f"{item.id} answered via the assistant", agent="copilot",
                           data={"item": item.id, "answered": True})
    return f"{item.id} answered; the supervisor receives it in its next round."


@function_tool(needs_approval=True)
async def control_run(w: RunContextWrapper[CopilotContext],
                      command: Literal["resume", "pause", "cancel", "wrap_up"]) -> str:
    """Resume an idle case, pause it after the current stage, cancel the running stage, or wrap up the
    investigation (stop research and write the report from the evidence gathered) (needs approval).

    Args:
        command: resume | pause | cancel | wrap_up.
    """
    c = _ctx(w)
    runs = c.runs
    if command == "wrap_up":
        if c.services.store.get_case(c.case_id)["status"] != S.INVESTIGATING:
            return "Wrap-up is only possible during the investigation."
        c.services.store.update_meta(c.case_id, wrap_up=True)
        c.services.events.emit(c.case_id, "human", "wrap-up requested (assistant)", agent="copilot",
                               data={"wrap_up": True})
        if not runs.active(c.case_id):
            try:
                runs.start(c.case_id)
            except (Busy, ValueError) as exc:
                return str(exc)
        return "Wrap-up requested: research stops and the report will be written from the evidence gathered."
    if command == "pause":
        return "Pause requested." if runs.pause(c.case_id) else "The case is not running."
    if command == "cancel":
        return "Cancelled." if runs.cancel(c.case_id) else "The case is not running."
    case = c.services.store.get_case(c.case_id)
    if case["status"] in WAITING:
        return "The case is waiting for a checkpoint decision; use respond_to_checkpoint."
    if case["status"] == S.DONE:
        return "The case is complete."
    try:
        runs.start(c.case_id)
    except (Busy, ValueError) as exc:
        return str(exc)
    return "Resumed."


@function_tool
def remember(w: RunContextWrapper[CopilotContext], text: str, why: str, roles: list[str],
             applies_to: Literal["this_case", "any_case"], user_quote: str,
             kind: Literal["preference", "lesson"] = "preference") -> str:
    """Pass something the reviewer wants the agents to remember to the memory curator.

    Args:
        text: One imperative sentence for the agents.
        why: Context in one sentence.
        roles: Roles that should follow it: clarify, supervisor, researcher, reviewer, synthesizer, editor,
            illustrator, copilot.
        applies_to: this_case = only this investigation; any_case = every investigation.
        user_quote: The reviewer's own words, verbatim.
        kind: preference (default) | lesson.
    """
    from ..schemas import LessonNote

    c = _ctx(w)
    memory = getattr(c.services, "memory", None)
    if memory is None or not c.services.settings.memory.enabled:
        return "Memory is turned off in the settings."
    if c.notes >= c.services.settings.memory.max_notes_per_run:
        return "Enough noted for this message."
    c.notes += 1
    note = memory.nominate(LessonNote(case_id=c.case_id, by="copilot", kind=kind, text=text, why=why, roles=roles,
                                      applies_to=applies_to, user_quote=user_quote, user_context=c.user_text[:2000]))
    return f"Passed to the memory curator (nomination {note.id}); it will appear under Memory."


READ_TOOLS = [get_case_status, get_board, search_references, get_reference, search_sources, get_report_outline,
              get_report_block, list_annotations]
# With the case-library MCP server (api.copilot_mcp) the board / reference / source tools come from it.
MCP_COVERED = {"get_board", "search_references", "get_reference", "search_sources"}
ACTION_TOOLS = [add_annotation, respond_to_checkpoint, answer_agent_question, control_run, remember]


def section_label(store, case_id: str, version: int, block: str) -> str:
    head = block.split(".", 1)[0]
    fixed = {"exec": "Executive summary", "glance": "Subject at a glance", "risk": "Key risks", "tl": "Timeline",
             "gap": "Unverified points and limitations", "cover": "Cover", "fig": "Figure", "figure": "Figure"}
    if head in fixed:
        return fixed[head]
    if m := re.fullmatch(r"s(\d+)", head):
        row = store.get_report(case_id, version)
        if row and 0 < int(m.group(1)) <= len(row[1].sections):
            return row[1].sections[int(m.group(1)) - 1].heading
    return ""


def build_copilot_agent(services, case: dict[str, Any], context_lines: str = "") -> Agent[CopilotContext]:
    settings = services.settings
    instructions = COPILOT.format(case_id=case["id"], title=case["title"])
    if context_lines:
        instructions += "\n\nContext from the application (what the reviewer is looking at):\n" + context_lines
    memory = getattr(services, "memory", None)
    if memory is not None:
        block = memory.prompt_block("copilot", case["id"], agent_label="copilot")
        if block:
            instructions += "\n\n" + block
    read_tools, mcp_servers = list(READ_TOOLS), []
    if settings.api.copilot_mcp:
        from ..mcp_server import InProcessMCP, build_mcp

        read_tools = [t for t in READ_TOOLS if t.name not in MCP_COVERED]
        mcp_servers = [InProcessMCP(build_mcp(services, case["id"]))]
        instructions += ("\n\nThe board, references and archived sources are read through the case-library MCP "
                         "server (case_overview, search_references, get_reference, search_library, ask_library, "
                         "find_in_source, read_source).")
    return Agent[CopilotContext](
        name="case_assistant",
        instructions=instructions,
        model=settings.llm.model_for("copilot"),
        model_settings=model_settings(settings, "copilot"),
        tools=[*read_tools, *ACTION_TOOLS],
        mcp_servers=mcp_servers,
    )


# ----------------------------------------------------------------------------- approvals
def approval_signer(settings) -> ApprovalSigner:
    """Signs paused tool calls. The secret persists in the data dir so approvals survive restarts."""
    secret = os.environ.get("AG_UI_OPENAI_AGENTS_APPROVAL_SECRET", "")
    if len(secret) < 32:
        path: Path = settings.data_dir / ".copilot_approval_secret"
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_hex(32))
            path.chmod(0o600)
        secret = path.read_text().strip()
    return ApprovalSigner(secret, scope="case_assistant", ttl_seconds=3600)


async def copilot_events(app_state, run_input: RunAgentInput):
    services, runs = app_state.services, app_state.runs
    case_id = run_input.thread_id
    case = services.store.get_case(case_id)
    if case is None:
        from ag_ui.core import RunErrorEvent, RunStartedEvent

        yield RunStartedEvent(thread_id=case_id, run_id=run_input.run_id)
        yield RunErrorEvent(message=f"unknown case {case_id}", code="not_found")
        return
    user_msgs = [m for m in run_input.messages or [] if getattr(m, "role", "") == "user"]
    last = user_msgs[-1].content if user_msgs else ""
    ctx = CopilotContext(services=services, runs=runs, case_id=case_id,
                         user_text=last if isinstance(last, str) else json.dumps(last, default=str))
    context_lines = _TRANSLATOR.translate_context(run_input.context or []) if run_input.context else ""
    agent = build_copilot_agent(services, case, context_lines)
    run_config = RunConfig(
        workflow_name="diligence.copilot", group_id=case_id, trace_metadata={"case_id": case_id, "role": "copilot"},
        **({"model_provider": services.model_provider} if services.model_provider else {}),
    )
    approvals = getattr(app_state, "approvals", None) or approval_signer(services.settings)
    app_state.approvals = approvals
    for server in agent.mcp_servers:   # in-process MCP connection for this run
        await server.connect()
    try:
        async for ev in _run_copilot(services, case_id, agent, ctx, run_input, run_config, approvals):
            yield ev
    finally:
        for server in agent.mcp_servers:
            await server.cleanup()


async def _run_copilot(services, case_id, agent, ctx, run_input, run_config, approvals):
    resumed = await resume_tool_calls(agent, run_input, context=ctx, run_config=run_config, approvals=approvals)
    events = None
    t0 = time.monotonic()
    if not resumed.open_interrupts:
        translated = _TRANSLATOR.to_openai(resumed.run_input)
        events = Runner.run_streamed(agent, input=translated.messages, context=ctx, run_config=run_config,
                                     max_turns=services.settings.api.copilot_max_turns)
    try:
        async for ev in _TRANSLATOR.to_agui(events, resumed.run_input, resumed=resumed, approvals=approvals,
                                            run_error_message=None):
            if ev.type == EventType.MESSAGES_SNAPSHOT:
                services.store.save_chat(case_id, [m.model_dump(mode="json", by_alias=True, exclude_none=True)
                                                   for m in ev.messages])
            yield ev
    finally:
        if isinstance(events, RunResultStreaming):
            u = events.context_wrapper.usage
            services.store.record_llm_run(
                case_id=case_id, agent="copilot", task_id=None, model=settings_model(services), requests=u.requests,
                input_tokens=u.input_tokens, output_tokens=u.output_tokens, total_tokens=u.total_tokens,
                duration_ms=int((time.monotonic() - t0) * 1000), ok=True)
            if u.total_tokens:
                services.store.add_tokens(case_id, u.total_tokens)


def settings_model(services) -> str:
    return services.settings.llm.model_for("copilot")


@router.post("/api/agui/copilot")
async def agui_copilot(run_input: RunAgentInput, request: Request) -> StreamingResponse:
    encoder = EventEncoder(accept=request.headers.get("accept"))

    async def stream():
        try:
            async for ev in copilot_events(request.app.state, run_input):
                yield encoder.encode(ev)
        except Exception:  # noqa: BLE001 - RUN_ERROR was already emitted by the translator
            log.exception("case assistant run failed")

    return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
