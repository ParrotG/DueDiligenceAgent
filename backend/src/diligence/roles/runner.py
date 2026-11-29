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
import time
from typing import Any

from agents import Agent, RunConfig, RunContextWrapper, RunHooks, Runner, Tool
from agents.exceptions import ModelBehaviorError
from agents.run_error_handlers import RunErrorHandlerInput, RunErrorHandlerResult

from .context import AgentContext

FINALIZE_MESSAGE = (
    "Your tool/turn budget is exhausted. Do not call any more tools. Using only the information "
    "already gathered, produce your final answer now in the required output format, and list "
    "what remains unresolved as gaps."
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
    run_config = RunConfig(
        workflow_name=f"diligence.{ctx.role}",
        group_id=ctx.case_id or None,
        trace_metadata={"case_id": ctx.case_id or "", "role": ctx.role, "task_id": ctx.task_id or ""},
        sandbox=sandbox_config,
        **({"model_provider": ctx.services.model_provider} if ctx.services.model_provider else {}),
    )

    async def on_max_turns(data: RunErrorHandlerInput[AgentContext]) -> RunErrorHandlerResult:
        ctx.emit("warning", f"{ctx.agent_label} hit max_turns={max_turns}; forcing final answer")
        final_agent = agent.clone(
            model_settings=dataclasses.replace(agent.model_settings, tool_choice="none")
        )
        history = list(data.run_data.history) + [{"role": "user", "content": FINALIZE_MESSAGE}]
        t1 = time.monotonic()
        result = await Runner.run(final_agent, history, context=ctx, max_turns=2, run_config=run_config)
        _record(ctx, model_name, result.context_wrapper, t1, ok=True, error="finalize_after_max_turns")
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
        return result.final_output
    raise RuntimeError(f"{ctx.agent_label} failed after retry: {last_error}")
