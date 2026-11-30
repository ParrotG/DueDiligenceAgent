"""Run four claim-evidence cases through the real graph with fixed fictional documents.

Each case checks one way a cited ownership conclusion can fail against the original:
the source supports it, discloses a different measure, belongs to an earlier period,
or does not contain the quoted excerpt at all. The checks themselves are code in
due_diligence/evidence.py; the scripted (offline) mode fixes the model's draft so the
result is reproducible, and --live lets Gemini write the draft from the same documents.
"""

import argparse
import asyncio
from getpass import getpass
from unittest.mock import patch

from google import genai
from google.adk.models.google_llm import Gemini
from google.genai import errors, types

from due_diligence.config import load_settings
from due_diligence.runtime import ResearchAssistant
from due_diligence.workflow import Task
from .test_agent_core import ScriptedGemini, assessment, brief, call, message, plan

V = "https://issuer.example/2025-half-year-report.pdf"
S = "https://issuer.example/2025-shareholding-statistics.pdf"
P = "https://issuer.example/2024-annual-report.pdf"
PERIOD = "30 June 2025"
COVER = "Example Holdings Ltd\n{title}\nSubstantial shareholders are listed on page 2."
DOCUMENTS = {
    V: {1: COVER.format(title="Half-year report 2025"),
        2: "Substantial shareholders as at 30 June 2025\n"
           "North Ltd held 55% of the voting rights attached to the issued shares of Example Holdings Ltd.\n"
           "South Pte Ltd held 12% of the voting rights."},
    S: {1: COVER.format(title="Shareholding statistics 2025"),
        2: "Shareholding statistics as at 30 June 2025\n"
           "North Ltd held 55% of the issued ordinary shares of Example Holdings Ltd.\n"
           "The company also has Class B shares carrying ten votes per share."},
    P: {1: COVER.format(title="Annual report 2024"),
        2: "Substantial shareholders as at 31 December 2024\n"
           "North Ltd held 55% of the voting rights attached to the issued shares of Example Holdings Ltd."},
}
TASK = Task(title="Voting control", rationale="Control determines the counterparty risk.",
            question=f"What percentage of Example Holdings Ltd's voting rights did North Ltd hold as at {PERIOD}?")
STATEMENT = f"As at {PERIOD}, North Ltd held 55% of the voting rights in Example Holdings Ltd [E1]."
VOTING = "North Ltd held 55% of the voting rights attached to the issued shares of Example Holdings Ltd."
CASES = (
    # title, expectation, source, quote the scripted draft cites
    ("原文明示当期表决权", "结论带上可定位的原文和页码，核验通过", V, VOTING),
    ("原文只披露普通股", "55% 普通股可引用；55% 表决权列为待复核", S,
     "North Ltd held 55% of the issued ordinary shares of Example Holdings Ltd."),
    ("引用上一报告期", "标出报告期不一致，提示补查当期披露", P, VOTING),
    ("摘录在原文中找不到", "标出摘录无法核验，并在审阅稿中显示缺口", V,
     "North Ltd controls 55% of the board and the voting rights of Example Holdings Ltd."),
)
LIVE_CASES = 3  # Case 4 simulates a fabricated quote, which a live model cannot be asked to produce.


def request(index):
    source = CASES[index][2]
    return (f"Investigate the voting rights that North Ltd holds in Example Holdings Ltd "
            f"(Singapore, fictional case) as at {PERIOD}. Use the report at {source}. "
            "Use only the provided case materials and fetch_public_document for linked originals. "
            "Answer in English.")


def scripted(index):
    """Script a draft that states 55% voting rights and cites the case's excerpt."""
    _, _, source, quote = CASES[index]
    finding = f"[E1] {source} page 2: \"{quote}\""
    model = ScriptedGemini(model="offline")
    model.add("brief", brief(reporting_period=PERIOD, sources=[source]))
    model.add("planner", plan(TASK))
    model.add("worker", call("fetch_public_document", url=source, page=2), message(finding))
    model.add("worker_evaluator", assessment(report=finding))
    model.add("evaluator", call(
        "record_claim", statement=STATEMENT, holder="North Ltd", entity="Example Holdings Ltd",
        metric="voting_rights", value="55%", as_of=PERIOD, evidence_id="E1", quote=quote,
    ), message(f"Example Holdings Ltd is a fictional Singapore company. {STATEMENT}"))
    return model


async def run_case(index, model):
    async def fixture(url, settings, *, page=1, offset=0, raw=False):
        pages = DOCUMENTS.get(url)
        if pages is None:
            return {"status": "http_error", "url": url, "http_status": 404}
        if page not in pages:
            return {"status": "invalid_target_or_document", "url": url}
        return {"status": "retrieved", "url": url, "content_type": "application/pdf",
                "page": page, "total_pages": len(pages), "text": pages[page],
                "offset": 0, "next_offset": None}

    settings = load_settings()
    settings.workflow.max_topics = 1
    settings.workflow.max_follow_up_rounds = 0
    with patch("due_diligence.runtime.fetch_document", side_effect=fixture), patch(
        "due_diligence.runtime.source_response", return_value=None
    ):
        assistant = ResearchAssistant(model, settings=settings)
        try:
            turn = await assistant.ask(request(index))
            status = await assistant.ask("/status")
        finally:
            await assistant.close()

    record = turn.record
    metric = {claim.id: claim.metric for claim in record.claims}
    checks = record.claim_checks
    voting = [check for check in checks if metric[check.claim_id] == "voting_rights"]
    gaps = turn.answer.partition("Evidence gaps to review before approval:")[2]
    gaps = gaps.partition("\n\nYou can approve")[0].strip()

    for claim, check in zip(record.claims, checks):
        print(f"原文摘录  {check.evidence_id} {check.locator or '未定位'}\n  {check.excerpt or '（找不到对应原文）'}")
        print(f"草稿结论  [{claim.metric}] {claim.statement}")
        print(f"核验结果  {check.status}")
        for line in filter(None, [check.supported, *check.issues]):
            print(f"  · {line}")
    if not checks:
        print("草稿未登记关键结论。")
    print(f"审阅稿缺口\n{gaps or '无'}")
    print("/status\n" + "\n".join(line for line in status.answer.splitlines() if "Claim" in line or line.startswith("- C")))

    if record.status != "awaiting_review":
        return False
    if index == 0:
        return any(c.status == "verified" and "page 2" in c.locator for c in voting) and V in turn.answer
    if index == 1:
        return (not any(c.status == "verified" for c in voting) and "voting-rights" in gaps
                and "shareholding is supported by E" in gaps)
    if index == 2:
        return not any(c.status == "verified" for c in voting) and "Period mismatch" in gaps
    return (any(c.status == "unverifiable" for c in checks) and "cannot be found" in gaps
            and "unverifiable" in status.answer)


async def evaluate(live):
    client = None
    if live:
        client = genai.Client(api_key=getpass("Gemini API key (hidden): "), vertexai=False,
                              http_options=types.HttpOptions(timeout=45000))
    cases = CASES[:LIVE_CASES] if live else CASES
    passed = 0
    try:
        for index, (title, expected, _, _) in enumerate(cases):
            print(f"\n{index + 1}. {title}\n预期  {expected}", flush=True)
            model = Gemini(model=load_settings().gemini.model, client=client) if live else scripted(index)
            try:
                ok = await run_case(index, model)
            except errors.APIError as error:
                print(f"Gemini API: {error.code} {error.status}.")
                if error.code in (400, 401, 403, 404, 429):
                    print("API 请求受阻，停止本轮在线评测。")
                    return 2
                ok = False
            print("PASS" if ok else "FAIL")
            passed += ok
    finally:
        if client:
            await client.aio.aclose()
            client.close()
    if live:
        print("\n案例 4 模拟草稿捏造摘录，仅在离线回放中运行。")
    print(f"\n{'Gemini' if live else '离线'}结论核验评测  {passed}/{len(cases)} PASS")
    return int(passed != len(cases))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Let Gemini write the drafts from the same documents.")
    raise SystemExit(asyncio.run(evaluate(parser.parse_args().live)))
