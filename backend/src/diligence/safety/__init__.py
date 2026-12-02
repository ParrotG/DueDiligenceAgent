"""Responsible-AI guardrails.

Three checkpoints around the agents (configured in ``[guardrails]``):

* **input** – :mod:`.requests`: is the request a legitimate due-diligence request? (rules + an LLM
  intent classifier running as an SDK input guardrail of the clarify agent);
* **web input** – :mod:`.injection`: hidden HTML and prompt-injection passages are removed before a
  page enters the case library;
* **output** – :mod:`.pii` and :func:`check_report`: personal data is redacted from reference
  excerpts and the report, and the report's claims must rest on references.
"""

from __future__ import annotations

from ..report.citations import cited_in
from ..schemas import FinalReport


def check_report(report: FinalReport) -> list[str]:
    """Evidence guardrail on a drafted report: findings that are not backed by references."""
    problems: list[str] = []
    for i, risk in enumerate(report.key_risks, 1):
        if risk.severity != "unverified" and not risk.refs and not cited_in(risk.description):
            problems.append(f"risk.{i} '{risk.title}' ({risk.severity}) cites no reference")
    for i, s in enumerate(report.sections, 1):
        if len(s.body) > 400 and not cited_in(s.body):
            problems.append(f"section {i} '{s.heading}' makes statements without any citation")
    if report.executive_summary and report.key_risks and not cited_in(report.executive_summary) \
            and not any(r.refs for r in report.key_risks):
        problems.append("the executive summary and the key risks cite no reference")
    return problems


def output_guardrails(services, case_id: str, report: FinalReport, emit=None) -> list[str]:
    """Redact personal data in ``report`` (in place) and check its evidence; returns the problems found."""
    g = services.settings.guardrails
    if not g.enabled:
        return []
    notes: list[str] = []
    if g.pii_redaction:
        from .pii import redact_model

        counts = redact_model(report)
        if counts:
            msg = "personal data redacted from the report: " + ", ".join(f"{k} x{n}" for k, n in counts.items())
            notes.append(msg)
            if emit:
                emit("guardrail", msg, {"guardrail": "pii", "counts": counts})
    problems = check_report(report)
    if problems and emit:
        emit("guardrail", "evidence check: " + "; ".join(problems)[:600],
             {"guardrail": "evidence", "problems": problems})
    return notes + problems
