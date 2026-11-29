"""Follow-up Q&A over a case, with conversation memory in ``sessions.db``.

Conversation history is stored by the Agents SDK ``SQLiteSession`` (one
session per case) – deliberately decoupled from the investigation store.
"""

from __future__ import annotations

from agents import Agent, SQLiteSession

from ..llm import model_settings
from .context import AgentContext
from .prompts import QA, build_instructions
from .runner import run_agent
from .tools import QA_TOOLS


def _case_summary(services, case_id: str) -> str:
    latest = services.store.latest_report(case_id)
    if latest:
        _, report, _, _ = latest
        risks = "; ".join(f"{k.title} ({k.severity})" for k in report.key_risks)
        return (f"Report: {report.title}\nOverall risk: {report.overall_risk}\n"
                f"Executive summary: {report.executive_summary}\nKey risks: {risks}")
    brief = services.store.latest_brief(case_id)
    if brief:
        return f"Research brief summary: {brief[1].summary}"
    return "No report yet."


async def ask(services, case_id: str, question: str) -> str:
    ctx = AgentContext.for_role(services, case_id, role="qa", stage="qa")
    agent = Agent[AgentContext](
        name="case_qa",
        instructions=build_instructions(QA, extra="## Case context\n" + _case_summary(services, case_id)),
        model=services.settings.llm.model_for("synthesizer"),
        model_settings=model_settings(services.settings, "synthesizer"),
        tools=list(QA_TOOLS),
    )
    session = SQLiteSession(session_id=f"qa:{case_id}", db_path=services.sessions_db)
    return await run_agent(ctx, agent, question, max_turns=10, session=session, enforce_budget=False)
