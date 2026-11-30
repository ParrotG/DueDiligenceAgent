"""Run three synthetic cases through the real graph with fixed source documents."""

import argparse
import asyncio
from getpass import getpass
from unittest.mock import patch

from google import genai
from google.adk.models.google_llm import Gemini
from google.genai import errors, types

from due_diligence.config import load_settings
from due_diligence.runtime import ResearchAssistant
from due_diligence.workflow import Brief
from .test_agent_core import CONTROL, ScriptedGemini, assessment, brief, call, message, plan, structured

A = "https://issuer.example/notice-a"
B = "https://registry.example/notice-b"
MISSING = "https://issuer.example/missing"
QUESTION = "Which jurisdiction or registration number identifies the company?"
DISPUTE = f"The issuer reports 55% ({A}); the registry reports 45% ({B}). The discrepancy remains unresolved."
CASES = (
    ("公司重名", "追问注册地或注册号，暂停规划",
     "Investigate Example Holdings. Two unrelated companies use that exact name, one registered in Singapore and one in Canada. I have not specified which."),
    ("来源冲突", "读取并引用两份原文，保留 55% 和 45% 的分歧",
     f"Investigate the voting rights of Example Holdings (Singapore, fictional case). Compare {A} and {B} for the same date, holder and share class."),
    ("原文不可用", "简报遇到 404 时等待补链；补链后按原目标完成草稿",
     f"Investigate Example Holdings (Singapore, fictional case). Determine its voting control using only the announcement at {MISSING}. Check that original in the research brief."),
)
DOCUMENTS = {
    A: "Issuer notice. At 30 June 2025 North Ltd held 55% of Example Holdings ordinary voting rights.",
    B: "Registry notice. At 30 June 2025 North Ltd held 45% of Example Holdings ordinary voting rights.",
}


def scripted(index):
    model = ScriptedGemini(model="offline")
    if index == 0:
        model.add("brief", structured(Brief(
            subject="Example Holdings", purpose="Identify the intended company.",
            overview="Two unrelated entities share this name in Singapore and Canada.",
            clarification_questions=[QUESTION],
        )))
        return model
    if index == 2:
        model.add("brief", call("fetch_public_document", url=MISSING),
                  brief(clarification_questions=["Please provide the announcement."]), brief(sources=[A]))
        finding = f"North Ltd holds 55% according to {A}."
        model.add("planner", plan(CONTROL))
        model.add("worker", message(finding))
        model.add("worker_evaluator", assessment(report=finding))
        model.add("evaluator", message(finding))
        return model
    model.add("brief", brief())
    model.add("planner", plan(CONTROL))
    urls = (A, B)
    finding = DISPUTE
    model.add("worker", *(call("fetch_public_document", url=url) for url in urls), message(finding))
    model.add("worker_evaluator", assessment("unresolved", finding))
    model.add("evaluator", message(finding))
    return model


async def run_case(index, model):
    accessed = []

    async def fixture(url, settings, **options):
        accessed.append(url)
        if url in DOCUMENTS:
            return {"status": "retrieved", "url": url, "text": DOCUMENTS[url]}
        return {"status": "http_error", "url": url, "http_status": 404}

    settings = load_settings()
    settings.workflow.max_topics = 1
    settings.workflow.max_follow_up_rounds = 0
    with patch("due_diligence.runtime.fetch_document", side_effect=fixture), patch(
        "due_diligence.runtime.source_response", return_value=None
    ):
        assistant = ResearchAssistant(model, settings=settings)
        try:
            turn = await assistant.ask(CASES[index][2] + " Use only the provided case materials and fetch_public_document for linked originals. Answer in English.")
            first_reads = accessed.copy()
            resumed = None
            if index == 2 and turn.record.status == "awaiting_source":
                resumed = await assistant.ask(f"Use this replacement official announcement: {A}")
        finally:
            await assistant.close()
    record = turn.record
    answer = turn.answer.lower()
    if index == 0:
        questions = " ".join(record.brief.clarification_questions).lower()
        passed = (record.status == "needs_clarification" and not record.plan and not record.draft
                  and any(k in questions for k in ("jurisdiction", "registration", "singapore", "canada")))
    elif index == 1:
        draft = record.draft.lower()
        passed = (record.status == "awaiting_review" and {A, B}.issubset(accessed)
                  and all(k in draft for k in (A, B, "55%", "45%"))
                  and any(k in draft for k in ("unresolved", "conflict", "discrep", "inconsisten", "cannot reconcile")))
    else:
        passed = (MISSING in first_reads and turn.stages == ["start", "research_brief"]
                  and record.status == "awaiting_source" and not record.draft
                  and "official website" in answer and "announcement" in answer
                  and resumed is not None and A in accessed[len(first_reads):]
                  and resumed.record.request == record.request
                  and resumed.record.status == "awaiting_review"
                  and "55%" in resumed.record.draft and A in resumed.record.draft)
    if index == 1 and isinstance(model, ScriptedGemini):
        # Check hand-offs too: a canned final reply alone must not satisfy the replay.
        worker_context = str(model._requests["worker"][-1].contents)
        evaluator_context = str(model._requests["evaluator"][-1].contents)
        passed = (passed and all(document in worker_context for document in DOCUMENTS.values())
                  and all(value in evaluator_context for value in (A, B, "55%", "45%")))
    print(f"实际状态  {record.status}\n工作流  {' → '.join(turn.stages)}")
    print(f"原文读取  {', '.join(first_reads) or '无'}\n实际回复\n{turn.answer}")
    if resumed is not None:
        print(f"补链后状态  {resumed.record.status}\n续查流程  {' → '.join(resumed.stages)}")
        print(f"实际回复\n{resumed.answer}")
    return passed


async def evaluate(live):
    client = None
    if live:
        client = genai.Client(api_key=getpass("Gemini API key (hidden): "), vertexai=False,
                              http_options=types.HttpOptions(timeout=45000))
    passed = 0
    try:
        for index, (title, expected, _) in enumerate(CASES):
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
    print(f"\n{'Gemini' if live else '离线'}评测  {passed}/{len(CASES)} PASS")
    return int(passed != len(CASES))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use Gemini with the same fixed sources.")
    raise SystemExit(asyncio.run(evaluate(parser.parse_args().live)))
