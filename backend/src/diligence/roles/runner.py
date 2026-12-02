"""Uniform wrapper around ``Runner.run`` used by every stage.

Responsibilities:
* attach tool-call event hooks (live progress + audit log);
* stream every run to the live hub as AG-UI events (official ``ag_ui_openai_agents``
  translator), wrapped in ``SUBAGENT_STARTED`` / ``SUBAGENT_FINISHED`` for the web monitor;
* count case tokens after every model response (``on_llm_end``: live usage display) and
  record usage per run (``llm_runs``);
* retry transient provider errors (runner-managed model retries, see ``llm.model_settings``)
  and resume a run interrupted by a connection error from its accumulated history;
* graceful degradation: when an agent hits ``max_turns`` it gets one extra,
  tool-less turn to produce its structured output from what it has gathered;
* retry once on malformed model output;
* context compaction (``call_model_input_filter``): long tool outputs that are no longer among the
  newest ones are cut to a stub before each model call, so long research runs do not re-send every
  page they have read (the history itself is untouched; the agent can re-read a source).
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
import uuid

import httpx
import openai
from typing import Any

from ag_ui.core import (
    EventType,
    RunAgentInput,
    SubagentErrorEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
)
from ag_ui_openai_agents import AGUITranslator

from agents import Agent, RunConfig, RunContextWrapper, RunHooks, Runner, Tool
from agents.run_config import CallModelData, ModelInputData
from pydantic import BaseModel, ValidationError
from agents.exceptions import InputGuardrailTripwireTriggered, ModelBehaviorError
from agents.run_error_handlers import RunErrorHandlerInput, RunErrorHandlerResult

from ..llm import describe_error
from .context import AgentContext

FINALIZE_MESSAGE = (
    "Your tool/turn budget is exhausted. Do not call any more tools. Using only the information "
    "already gathered, produce your final answer now in the required output format, and list "
    "what remains unresolved as gaps."
)


SALVAGE_MESSAGE = (
    "Your research budget is exhausted: do NOT search or fetch any more pages. Before answering, "
    "call record_reference for every relevant passage you have read but not yet recorded, using "
    "verbatim quotes from sources already in the library (use find_in_source/read_source/"
    "read_pdf_pages to copy exact text). Then return the final output, citing only recorded "
    "references [n]; list what remains unresolved as open issues."
)


COMPACT_NOTE = ("[older tool output compacted: {n} characters omitted to save context; rely on what you already "
                "took from it, and call the tool again only for a specific passage you still need]")


def _item_dict(item: Any) -> dict:
    return item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else {})


def compact_history(items: list, keep: int, min_chars: int, head: int = 300) -> tuple[list, int]:
    """Cut long tool outputs older than the newest ``keep`` ones. Returns (items, characters saved)."""
    if keep <= 0:
        return items, 0
    outputs = [i for i, it in enumerate(items) if _item_dict(it).get("type") == "function_call_output"]
    old = set(outputs[:-keep])
    if not old:
        return items, 0
    saved = 0
    out = []
    for i, it in enumerate(items):
        if i in old:
            d = _item_dict(it)
            text = d.get("output")
            if isinstance(text, str) and len(text) > min_chars and "[older tool output compacted" not in text:
                stub = text[:head].rstrip() + " …\n" + COMPACT_NOTE.format(n=len(text) - head)
                saved += len(text) - len(stub)
                it = {**d, "output": stub}
        out.append(it)
    return out, saved


def _compaction_filter(settings):
    keep, min_chars = settings.llm.compact_keep_outputs, settings.llm.compact_min_chars

    def apply(data: CallModelData) -> ModelInputData:
        items, saved = compact_history(list(data.model_data.input), keep, min_chars)
        ctx = data.context
        if saved and isinstance(ctx, AgentContext):
            ctx.scratch["compacted_chars"] = max(ctx.scratch.get("compacted_chars", 0), saved)
        return ModelInputData(input=items, instructions=data.model_data.instructions)

    return apply


class ToolEventHooks(RunHooks[AgentContext]):
    async def on_tool_start(self, context: RunContextWrapper[AgentContext], agent: Agent, tool: Tool) -> None:
        raw = getattr(context, "tool_arguments", "") or ""
        try:
            args = json.loads(raw) if raw else {}
            shown = ", ".join(f"{k}={str(v)[:80]!r}" for k, v in args.items())
        except (ValueError, AttributeError):
            args, shown = {}, raw[:160]
        context.context.emit("tool_call", f"{tool.name}({shown})", {"tool": tool.name, "args": args})

    async def on_llm_end(self, context: RunContextWrapper[AgentContext], agent: Agent, response: Any) -> None:
        ctx = context.context
        total = getattr(getattr(response, "usage", None), "total_tokens", 0) or 0
        if total and ctx.case_id:
            ctx.services.store.add_tokens(ctx.case_id, total)


_HOOKS = ToolEventHooks()
_TRANSLATOR = AGUITranslator()
# Lifecycle/snapshot events of the inner run: the outer workflow run owns those.
_INNER_SKIP = {EventType.RUN_STARTED, EventType.RUN_FINISHED, EventType.RUN_ERROR,
               EventType.MESSAGES_SNAPSHOT, EventType.STATE_SNAPSHOT}


async def _stream(ctx: AgentContext, subagent_id: str, agent: Agent, input: Any, **kwargs: Any):
    """``Runner.run_streamed`` + forward the translated AG-UI events to the live hub.

    A failing run re-raises its exception with the partial result attached as ``partial_result``
    (completed steps, usage) so the caller can resume it.
    """
    result = Runner.run_streamed(agent, input, context=ctx, **kwargs)
    hub = getattr(ctx.services, "live", None)
    try:
        if hub is None or not ctx.case_id:
            async for _ in result.stream_events():
                pass
            return result
        run_input = RunAgentInput(thread_id=ctx.case_id, run_id=subagent_id, messages=[], tools=[], context=[],
                                  state=None, forwarded_props=None)
        async for ev in _TRANSLATOR.to_agui(result, run_input, emit_messages_snapshot=False, emit_run_error=False):
            if ev.type in _INNER_SKIP:
                continue
            if "subagent_run_id" in type(ev).model_fields:
                ev.subagent_run_id = subagent_id
            hub.publish(ctx.case_id, ev)
        return result
    except Exception as exc:
        exc.partial_result = result  # type: ignore[attr-defined]
        raise


def is_transient(exc: BaseException) -> bool:
    """Provider/transport failures worth resuming (the model call, not the agent's logic)."""
    return isinstance(exc, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError,
                            httpx.TransportError))


def _publish(ctx: AgentContext, ev: Any) -> None:
    hub = getattr(ctx.services, "live", None)
    if hub is not None and ctx.case_id:
        hub.publish(ctx.case_id, ev)


def _usage_numbers(wrapper: RunContextWrapper | None) -> tuple[int, int, int, int]:
    if wrapper is None:
        return 0, 0, 0, 0
    u = wrapper.usage
    return u.requests, u.input_tokens, u.output_tokens, u.total_tokens


def _record(ctx: AgentContext, model: str, wrapper, t0: float, ok: bool, error: str | None = None) -> None:
    requests, inp, out, total = _usage_numbers(wrapper)
    store = ctx.services.store
    store.record_llm_run(
        case_id=ctx.case_id or None, agent=ctx.role, task_id=ctx.task_id, model=model,
        requests=requests, input_tokens=inp, output_tokens=out, total_tokens=total,
        duration_ms=int((time.monotonic() - t0) * 1000), ok=ok, error=error,
    )


async def run_agent(
    ctx: AgentContext,
    agent: Agent[AgentContext],
    input: str | list,
    *,
    max_turns: int,
    sandbox_config: Any | None = None,
    session: Any | None = None,
    salvage_turns: int = 0,
) -> Any:
    """Run ``agent`` and return its ``final_output``."""
    settings = ctx.services.settings
    memory = getattr(ctx.services, "memory", None)
    if memory is not None and isinstance(agent.instructions, str):
        block = memory.prompt_block(ctx.role, ctx.case_id, agent_label=ctx.agent_label)
        if block:
            agent = agent.clone(instructions=f"{agent.instructions}\n\n{block}")
    model_name = agent.model if isinstance(agent.model, str) else str(agent.model)
    output_model: type[BaseModel] | None = None
    if settings.llm.structured_output != "json_schema" and _is_model(agent.output_type):
        output_model = agent.output_type
        agent = prompt_json_agent(agent, output_model, json_mode=settings.llm.structured_output == "json_object")
    run_config = RunConfig(
        workflow_name=f"diligence.{ctx.role}",
        group_id=ctx.case_id or None,
        trace_metadata={"case_id": ctx.case_id or "", "role": ctx.role, "task_id": ctx.task_id or ""},
        sandbox=sandbox_config,
        call_model_input_filter=(_compaction_filter(settings) if settings.llm.compact_keep_outputs > 0
                                 and ctx.role not in settings.llm.compact_skip_roles else None),
        **({"model_provider": ctx.services.model_provider} if ctx.services.model_provider else {}),
    )

    async def force_final(history: list) -> Any:
        final_agent = agent.clone(  # follow-up runs never re-check the user's input (see _followup)
            model_settings=dataclasses.replace(agent.model_settings, tool_choice="none"), input_guardrails=[],
        )
        t1 = time.monotonic()
        result = await Runner.run(
            final_agent, history + [{"role": "user", "content": FINALIZE_MESSAGE}],
            context=ctx, max_turns=2, hooks=_HOOKS, run_config=run_config,
        )
        _record(ctx, model_name, result.context_wrapper, t1, ok=True, error="finalize_after_max_turns")
        return result.final_output

    async def on_max_turns(data: RunErrorHandlerInput[AgentContext]) -> RunErrorHandlerResult:
        history = list(data.run_data.history)
        if salvage_turns <= 0:
            ctx.emit("warning", f"{ctx.agent_label} hit max_turns={max_turns}; forcing final answer")
            return RunErrorHandlerResult(final_output=await force_final(history), include_in_history=False)
        # Salvage phase: no more searching/fetching, but the agent may still record references
        # from sources it already read before producing its final output.
        ctx.emit("warning", f"{ctx.agent_label} hit max_turns={max_turns}; "
                            f"salvage phase ({salvage_turns} turns, recording references only)")
        ctx.finalizing = True

        async def salvage_exhausted(inner: RunErrorHandlerInput[AgentContext]) -> RunErrorHandlerResult:
            return RunErrorHandlerResult(final_output=await force_final(list(inner.run_data.history)),
                                         include_in_history=False)

        t1 = time.monotonic()
        try:
            # A fresh clone: the outer run still holds `agent` (SandboxAgents refuse concurrent reuse).
            result = await Runner.run(
                _followup(agent), history + [{"role": "user", "content": SALVAGE_MESSAGE}], context=ctx,
                max_turns=salvage_turns, hooks=_HOOKS, run_config=run_config,
                error_handlers={"max_turns": salvage_exhausted},
            )
        finally:
            ctx.finalizing = False
        _record(ctx, model_name, result.context_wrapper, t1, ok=True, error="salvage_after_max_turns")
        return RunErrorHandlerResult(final_output=result.final_output, include_in_history=False)

    subagent_id = f"{ctx.agent_label}-{uuid.uuid4().hex[:8]}"
    _publish(ctx, SubagentStartedEvent(
        subagent_run_id=subagent_id, name=ctx.agent_label, description=ctx.stage,
        metadata={"role": ctx.role, "task_id": ctx.task_id, "stage": ctx.stage, "model": model_name},
    ))
    try:
        output = await _attempts(ctx, subagent_id, agent, input, max_turns=max_turns, run_config=run_config,
                                 on_max_turns=on_max_turns, session=session, output_model=output_model,
                                 model_name=model_name)
    except BaseException as exc:
        _publish(ctx, SubagentErrorEvent(subagent_run_id=subagent_id, message=describe_error(exc)[:500]))
        raise
    _publish(ctx, SubagentFinishedEvent(subagent_run_id=subagent_id, result=_summary(output)))
    if ctx.scratch.get("compacted_chars"):
        ctx.emit("compaction", f"{ctx.agent_label}: context compaction kept up to "
                               f"{ctx.scratch['compacted_chars']:,} characters of old tool output out of each request",
                 {"saved_chars": ctx.scratch["compacted_chars"]})
    return output


def _followup(agent: Agent) -> Agent:
    """A fresh clone for a follow-up run of the same task (resume, retry, salvage, JSON repair).

    Input guardrails check the *user's* input once, on the first run. A follow-up run's input is the
    agent's own history plus system messages such as "your turn budget is exhausted", which a request
    classifier would misread as an attempt to override the system."""
    return agent.clone(input_guardrails=[])


def _summary(output: Any) -> str:
    if isinstance(output, BaseModel):
        text = output.model_dump_json()
    else:
        text = str(output or "")
    return text[:400] + ("…" if len(text) > 400 else "")


async def _attempts(ctx, subagent_id, agent, input, *, max_turns, run_config, on_max_turns, session,
                    output_model, model_name) -> Any:
    last_error: Exception | None = None
    resumes = ctx.services.settings.llm.resume_attempts if session is None else 0
    run_agent_obj, run_input, turns = agent, input, max_turns
    attempt = 0
    while attempt < 2:
        t0 = time.monotonic()
        try:
            result = await _stream(
                ctx, subagent_id, run_agent_obj, run_input,
                max_turns=turns,
                hooks=_HOOKS,
                run_config=run_config,
                error_handlers={"max_turns": on_max_turns},
                session=session,
            )
        except ModelBehaviorError as exc:
            run_data = getattr(exc, "run_data", None)
            _record(ctx, model_name, run_data.context_wrapper if run_data else None, t0, False, str(exc)[:500])
            ctx.emit("warning", f"{ctx.agent_label} produced invalid output (attempt {attempt + 1}): {exc}")
            last_error = exc
            attempt += 1
            run_agent_obj, run_input, turns = _followup(agent), input, max_turns
            continue
        except Exception as exc:
            partial = getattr(exc, "partial_result", None)
            run_data = getattr(exc, "run_data", None)
            wrapper = partial.context_wrapper if partial is not None else (run_data.context_wrapper if run_data else None)
            if isinstance(exc, InputGuardrailTripwireTriggered):  # a refusal, not a failure of the agent
                _record(ctx, model_name, wrapper, t0, True, "refused by the request guardrail")
                raise
            _record(ctx, model_name, wrapper, t0, False, describe_error(exc)[:500])
            if resumes > 0 and partial is not None and is_transient(exc):
                resumes -= 1
                done = len(partial.new_items)
                ctx.emit("warning", f"{ctx.agent_label}: {describe_error(exc)}; resuming after "
                                    f"{done} completed step(s)")
                # A fresh clone: sandbox agents refuse reuse while the failed run may still hold them.
                run_agent_obj = _followup(agent)
                run_input = partial.to_input_list()
                turns = max(2, turns - (partial.current_turn or 0))
                continue
            raise
        _record(ctx, model_name, result.context_wrapper, t0, ok=True)
        if output_model is None:
            return result.final_output
        return await _parse_with_repair(ctx, run_agent_obj, result, output_model, run_config, model_name)
    raise RuntimeError(f"{ctx.agent_label} failed after retry: {last_error}")


# ---------------------------------------------------------------------------
# Prompt-based structured output (for providers without json_schema support)
# ---------------------------------------------------------------------------
JSON_REPAIR_ATTEMPTS = 2
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _is_model(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, BaseModel)


def json_output_instructions(model: type[BaseModel]) -> str:
    schema = json.dumps(model.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
    return (
        "\n\n## Output format\n"
        "When you have finished (after any tool calls), reply with ONLY one JSON object that "
        "validates against the JSON Schema below. No prose, no Markdown fences. Include every "
        "property; use \"\" or [] when a value is unknown.\n"
        f"JSON Schema: {schema}"
    )


def prompt_json_agent(agent: Agent, model: type[BaseModel], *, json_mode: bool) -> Agent:
    """Clone ``agent`` so that it returns JSON text described in its instructions instead of
    relying on the provider's ``response_format=json_schema``."""
    settings = agent.model_settings
    if json_mode and not agent.tools:  # JSON mode can interfere with tool calling on some providers
        extra = dict(settings.extra_args or {})
        extra["response_format"] = {"type": "json_object"}
        settings = dataclasses.replace(settings, extra_args=extra)
    instructions = agent.instructions if isinstance(agent.instructions, str) else ""
    return agent.clone(
        output_type=None,
        instructions=instructions + json_output_instructions(model),
        model_settings=settings,
    )


def extract_json(text: str) -> str:
    """Strip Markdown fences / surrounding prose and return the outermost JSON object."""
    text = _FENCE.sub("", (text or "").strip())
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if start >= 0 and end > start else text


def _validation_summary(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        errs = exc.errors()[:8]
        return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errs)
    return str(exc)[:500]


async def _parse_with_repair(ctx, agent, result, model: type[BaseModel], run_config, model_name: str) -> BaseModel:
    text = str(result.final_output or "")
    history = result.to_input_list()
    error: Exception | None = None
    for attempt in range(JSON_REPAIR_ATTEMPTS + 1):
        try:
            return model.model_validate_json(extract_json(text))
        except (ValidationError, ValueError) as exc:
            error = exc
        if attempt == JSON_REPAIR_ATTEMPTS:
            break
        summary = _validation_summary(error)
        ctx.emit("warning", f"{ctx.agent_label} returned invalid JSON (repair {attempt + 1}): {summary[:200]}")
        history = history + [{
            "role": "user",
            "content": f"Your last reply was not valid JSON for the required schema: {summary}. "
                       "Reply again with ONLY the corrected JSON object.",
        }]
        fixer = agent.clone(model_settings=dataclasses.replace(agent.model_settings, tool_choice="none"),
                            input_guardrails=[]) if agent.tools else _followup(agent)
        t1 = time.monotonic()
        repaired = await Runner.run(fixer, history, context=ctx, max_turns=2, hooks=_HOOKS, run_config=run_config)
        _record(ctx, model_name, repaired.context_wrapper, t1, ok=True, error="json_repair")
        text = str(repaired.final_output or "")
        history = repaired.to_input_list()
    raise ModelBehaviorError(f"{ctx.agent_label}: could not obtain valid {model.__name__} JSON: "
                             f"{_validation_summary(error)}")
