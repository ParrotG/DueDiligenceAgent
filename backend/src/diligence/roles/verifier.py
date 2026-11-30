"""Stage 5a – Fact-checker: deterministic evidence re-check + LLM support judgement.

1. Deterministic pass (no LLM): every evidence quote of every new finding is
   re-located in its archived source. Findings left without verifiable
   evidence become ``unsupported``.
2. Triage: key findings (high significance, risk flags, allegations) go to the
   LLM verifier in small batches; it judges whether the quotes support the
   statement and may look for corroboration.
3. Routine findings with verified quotes are accepted as ``supported``
   (confidence capped at ``low`` when backed only by low-tier sources).
"""

from __future__ import annotations

import asyncio

from agents import Agent

from ..llm import model_settings
from ..schemas import FindingRecord, ResearchBrief, VerificationBatch
from ..web.source_tier import registered_domain
from .context import AgentContext
from .prompts import VERIFIER, build_instructions
from .runner import run_agent
from .tools import VERIFIER_TOOLS
from .worker import brief_digest

BATCH_SIZE = 6
STRONG_TIERS = {"official", "major_media"}


def build_verifier_agent(settings) -> Agent[AgentContext]:
    return Agent[AgentContext](
        name="fact_checker",
        instructions=build_instructions(VERIFIER),
        model=settings.llm.model_for("verifier"),
        model_settings=model_settings(settings, "verifier"),
        tools=list(VERIFIER_TOOLS),
        output_type=VerificationBatch,
    )


def _is_key(f: FindingRecord) -> bool:
    return f.significance == "high" or f.risk_flag or f.kind == "allegation"


def _batch_input(services, case_id: str, brief: ResearchBrief, batch: list[FindingRecord]) -> str:
    store = services.store
    lines = ["## Subject profile\n" + brief_digest(brief), "## Findings to verify"]
    for f in batch:
        lines.append(f"\n{f.id} ({f.kind}, significance {f.significance}, confidence {f.confidence}): {f.statement}")
        for ev in store.get_evidence(case_id, f.evidence_ids):
            src = store.get_source(case_id, ev.source_id)
            meta = (f"{ev.source_id} | {src.tier} | {src.site} | published {src.published or '?'} | {src.title[:90]}"
                    if src else ev.source_id)
            lines.append(f"  - {ev.id} [{meta}]\n    \"{ev.quote[:700]}\"")
    lines.append("\nReturn one verdict per finding id above.")
    return "\n".join(lines)


async def run_verification(services, case_id: str, brief: ResearchBrief) -> dict[str, int]:
    store, library = services.store, services.library
    findings = store.list_findings(case_id, statuses=["draft"])
    sources = {s.id: s for s in store.list_sources(case_id)}
    stats = {"checked": len(findings), "unsupported_quotes": 0, "llm_checked": 0, "auto_accepted": 0}
    key: list[FindingRecord] = []

    # 1) deterministic re-check of quotes
    for f in findings:
        valid = [
            ev.id for ev in store.get_evidence(case_id, f.evidence_ids)
            if library.locate_quote(case_id, ev.source_id, ev.quote) is not None
        ]
        if not valid:
            store.update_finding(case_id, f.id, status="unsupported", evidence_ids=[],
                                 verifier_note="evidence quotes not found in archived sources")
            stats["unsupported_quotes"] += 1
            continue
        f.evidence_ids = valid
        if _is_key(f):
            key.append(f)
            continue
        ev = store.get_evidence(case_id, valid)
        tiers = {sources[e.source_id].tier for e in ev if e.source_id in sources}
        domains = {registered_domain(sources[e.source_id].final_url) for e in ev if e.source_id in sources}
        confidence = f.confidence
        if not (tiers & STRONG_TIERS) and len(domains) < 2:
            confidence = "low"
        store.update_finding(case_id, f.id, status="supported", evidence_ids=valid, confidence=confidence,
                             verifier_note=(f.verifier_note + "; " if f.verifier_note else "")
                             + "auto: quotes verified (routine finding)")
        stats["auto_accepted"] += 1

    # 2) LLM verification of key findings, in parallel batches
    agent = build_verifier_agent(services.settings)
    sem = asyncio.Semaphore(services.settings.workflow.max_parallel_workers)
    batches = [key[i : i + BATCH_SIZE] for i in range(0, len(key), BATCH_SIZE)]

    async def verify(batch: list[FindingRecord], n: int) -> None:
        async with sem:
            ctx = AgentContext.for_role(services, case_id, role="verifier", stage="verifying", task_id=f"V{n}")
            ctx.emit("stage", f"verifying {len(batch)} key findings: {', '.join(f.id for f in batch)}")
            try:
                result: VerificationBatch = await run_agent(
                    ctx, agent, _batch_input(services, case_id, brief, batch),
                    max_turns=services.settings.workflow.verifier_max_turns, enforce_budget=False,
                    salvage_turns=services.settings.workflow.salvage_turns,
                )
            except Exception as exc:
                ctx.emit("error", f"verifier batch V{n} failed: {exc}")
                result = VerificationBatch(verdicts=[])
            verdicts = {v.finding_id: v for v in result.verdicts}
            known_ev = {e.id for e in store.list_evidence(case_id)}
            for f in batch:
                v = verdicts.get(f.id)
                if v is None:
                    store.update_finding(case_id, f.id, status="partial", evidence_ids=f.evidence_ids,
                                         verifier_note="not reviewed by verifier")
                    continue
                extra = [e for e in v.additional_evidence_ids if e in known_ev and e not in f.evidence_ids]
                store.update_finding(
                    case_id, f.id, status=v.verdict, confidence=v.confidence,
                    evidence_ids=f.evidence_ids + extra, verifier_note=v.note,
                )
            stats["llm_checked"] += len(batch)

    await asyncio.gather(*(verify(b, i + 1) for i, b in enumerate(batches)))
    return stats
