"""Uniform wrapper around ``Runner.run`` used by every stage.

Responsibilities:
* attach tool-call event hooks (live progress + audit log);
* record token usage per run and per case (``llm_runs`` / ``cases.total_tokens``);
* enforce the per-case token budget before starting new work;
* graceful degradation: when an agent hits ``max_turns`` it gets one extra,
  tool-less turn to produce its structured output from what it has gathered;
* retry once on malformed model output.
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from typing import Any

from agents import Agent, RunConfig, RunContextWrapper, RunHooks, Runner, Tool
from pydantic import BaseModel, ValidationError
from agents.exceptions import ModelBehaviorError
from agents.run_error_handlers import RunErrorHandlerInput, RunErrorHandlerResult

from .context import AgentContext

FINALIZE_MESSAGE = (
    "Your tool/turn budget is exhausted. Do not call any more tools. Using only the information "
    "already gathered, produce your final answer now in the required output format, and list "
    "what remains unresolved as gaps."
)


SALVAGE_MESSAGE = (
    "Your research budget is exhausted: do NOT search or fetch any more pages. Before answering, "
    "call record_evidence for every fact you intend to report, using verbatim quotes from sources "
    "you have already read (use find_in_source/read_source to copy exact text). Then return the "
    "final output, citing only recorded evidence ids; findings without evidence are discarded, so "
    "move unverified points to gaps."
)


class BudgetExceeded(RuntimeError):
    pass


class ToolEventHooks(RunHooks[AgentContext]):
    async def on_tool_start(self, context: RunContextWrapper[AgentContext], agent: Agent, tool: Tool) -> None:
        raw = getattr(context, "tool_arguments", "") or ""
        try:
            args = json.loads(raw) if raw else {}
            shown = ", ".join(f"{k}={str(v)[:80]!r}" for k, v in args.items())
        except (ValueError, AttributeError):
            args, shown = {}, raw[:160]
        context.context.emit("tool_call", f"{tool.name}({shown})", {"tool": tool.name, "args": args})


_HOOKS = ToolEventHooks()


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
    if total and ctx.case_id:
        store.add_tokens(ctx.case_id, total)


async def run_agent(
    ctx: AgentContext,
    agent: Agent[AgentContext],
    input: str | list,
    *,
    max_turns: int,
    enforce_budget: bool = True,
    sandbox_config: Any | None = None,
    session: Any | None = None,
    salvage_turns: int = 0,
) -> Any:
    """Run ``agent`` and return its ``final_output``."""
    settings = ctx.services.settings
    if enforce_budget and settings.workflow.max_case_tokens and ctx.case_id:
        case = ctx.services.store.get_case(ctx.case_id)
        if case and case["total_tokens"] >= settings.workflow.max_case_tokens:
            raise BudgetExceeded(
                f"case token budget reached ({case['total_tokens']} >= {settings.workflow.max_case_tokens})"
            )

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
        **({"model_provider": ctx.services.model_provider} if ctx.services.model_provider else {}),
    )

    async def force_final(history: list) -> Any:
        final_agent = agent.clone(
            model_settings=dataclasses.replace(agent.model_settings, tool_choice="none")
        )
        t1 = time.monotonic()
        result = await Runner.run(
            final_agent, history + [{"role": "user", "content": FINALIZE_MESSAGE}],
            context=ctx, max_turns=2, run_config=run_config,
        )
        _record(ctx, model_name, result.context_wrapper, t1, ok=True, error="finalize_after_max_turns")
        return result.final_output

    async def on_max_turns(data: RunErrorHandlerInput[AgentContext]) -> RunErrorHandlerResult:
        history = list(data.run_data.history)
        if salvage_turns <= 0:
            ctx.emit("warning", f"{ctx.agent_label} hit max_turns={max_turns}; forcing final answer")
            return RunErrorHandlerResult(final_output=await force_final(history), include_in_history=False)
        # Evidence salvage: no more searching/fetching, but the agent may still record evidence
        # from sources it already read before producing its final output.
        ctx.emit("warning", f"{ctx.agent_label} hit max_turns={max_turns}; "
                            f"salvage phase ({salvage_turns} turns, recording evidence only)")
        ctx.finalizing = True

        async def salvage_exhausted(inner: RunErrorHandlerInput[AgentContext]) -> RunErrorHandlerResult:
            return RunErrorHandlerResult(final_output=await force_final(list(inner.run_data.history)),
                                         include_in_history=False)

        t1 = time.monotonic()
        try:
            # A fresh clone: the outer run still holds `agent` (SandboxAgents refuse concurrent reuse).
            result = await Runner.run(
                agent.clone(), history + [{"role": "user", "content": SALVAGE_MESSAGE}], context=ctx,
                max_turns=salvage_turns, hooks=_HOOKS, run_config=run_config,
                error_handlers={"max_turns": salvage_exhausted},
            )
        finally:
            ctx.finalizing = False
        _record(ctx, model_name, result.context_wrapper, t1, ok=True, error="salvage_after_max_turns")
        return RunErrorHandlerResult(final_output=result.final_output, include_in_history=False)

    last_error: Exception | None = None
    for attempt in range(2):
        t0 = time.monotonic()
        try:
            result = await Runner.run(
                agent,
                input,
                context=ctx,
                max_turns=max_turns,
                hooks=_HOOKS,
                run_config=run_config,
                error_handlers={"max_turns": on_max_turns},
                session=session,
            )
        except ModelBehaviorError as exc:
            _record(ctx, model_name, exc.run_data.context_wrapper if exc.run_data else None, t0, False, str(exc)[:500])
            ctx.emit("warning", f"{ctx.agent_label} produced invalid output (attempt {attempt + 1}): {exc}")
            last_error = exc
            continue
        except Exception as exc:
            run_data = getattr(exc, "run_data", None)
            _record(ctx, model_name, run_data.context_wrapper if run_data else None, t0, False, str(exc)[:500])
            raise
        _record(ctx, model_name, result.context_wrapper, t0, ok=True)
        if output_model is None:
            return result.final_output
        return await _parse_with_repair(ctx, agent, result, output_model, run_config, model_name)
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
        fixer = agent.clone(model_settings=dataclasses.replace(agent.model_settings, tool_choice="none")) \
            if agent.tools else agent
        t1 = time.monotonic()
        repaired = await Runner.run(fixer, history, context=ctx, max_turns=2, run_config=run_config)
        _record(ctx, model_name, repaired.context_wrapper, t1, ok=True, error="json_repair")
        text = str(repaired.final_output or "")
        history = repaired.to_input_list()
    raise ModelBehaviorError(f"{ctx.agent_label}: could not obtain valid {model.__name__} JSON: "
                             f"{_validation_summary(error)}")
