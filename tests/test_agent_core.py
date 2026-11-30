"""Exercise the ADK research graph with scripted models and real tool dispatch."""

import json
import os
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from google.adk import Workflow
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import PrivateAttr

from due_diligence.runtime import ResearchAssistant
from due_diligence.sources import SUCCESS, URL_RETRIEVAL, UrlReadingGemini, public_url
from due_diligence.workflow import Assessment, Brief, Feedback, ResearchPlan, Task

URL = "https://example.com/filings/annual-report.pdf"
LEAD = "A search-only lead that must stay out of case context."
CONTROL = Task(title="Control", question="Who controls the company?", rationale="Material ownership.")
LEGAL = Task(title="Disputes", question="What material disputes were disclosed?", rationale="Legal risks.")


def message(text, **metadata):
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=text)]), **metadata
    )


def structured(result):
    return message(result.model_dump_json())


def brief(**fields):
    return structured(Brief(
        subject="Example Holdings", purpose="Screen ownership risk.", overview="A listed company.",
        identifiers=["12345"], aliases=["Example Group"], brands=["Example Retail"],
        ownership_and_control=["Voting rights require verification."], **fields,
    ))


def plan(*tasks):
    return structured(ResearchPlan(objective="Assess material risks.", tasks=list(tasks)))


def assessment(decision="sufficient", report="Checked the original.", next_step=""):
    return structured(Assessment(
        decision=decision, assessment="Source quality reviewed.", report=report, next_step=next_step,
    ))


def call(tool_name, **args):
    part = types.Part.from_function_call(name=tool_name, args=args)
    part.function_call.id = f"test-{tool_name}"
    return LlmResponse(content=types.Content(role="model", parts=[part]))


def read_call(url=URL):
    return call("read_public_url", url=url, question=CONTROL.question)


def retrieval(url=URL, status=SUCCESS.value):
    return {URL_RETRIEVAL: {"url_metadata": [
        {"retrieved_url": url, "url_retrieval_status": status}
    ]}}


class ScriptedGemini(BaseLlm):
    """Supply deterministic responses after ADK has constructed each request."""

    _scripts = PrivateAttr(default_factory=lambda: defaultdict(deque))
    _requests = PrivateAttr(default_factory=lambda: defaultdict(list))

    def add(self, role, *responses):
        self._scripts[role].extend(responses)

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction
        tools = llm_request.config.tools or []
        if any(tool.google_search is not None for tool in tools):
            role = "search"
        elif any(tool.url_context is not None for tool in tools):
            role = "url"
        else:
            roles = {
                "You write the Research Brief": "brief",
                "You are the Research Planner": "planner",
                "You are a Research Worker": "worker",
                "You are the local Worker Evaluator": "worker_evaluator",
                "You are the Research Evaluator": "evaluator",
                "Classify the user's reply": "feedback",
            }
            role = next(role for marker, role in roles.items() if marker in instruction)
        self._requests[role].append(llm_request.model_copy(update={
            "contents": list(llm_request.contents)
        }))
        response = self._scripts[role].popleft()
        response.usage_metadata = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10, candidates_token_count=5, total_token_count=15
        )
        yield response


class CoreTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.model = ScriptedGemini(model="gemini-test")
        self.assistant = ResearchAssistant(self.model)
        self.addAsyncCleanup(self.assistant.close)

    def standard_run(self, *tasks):
        self.model.add("brief", brief())
        self.model.add("planner", plan(*tasks))
        self.model.add("evaluator", message("Report for review."))

    async def test_brief_waits_for_clarification_then_runs_the_graph(self):
        self.assertIsInstance(self.assistant.agent, Workflow)
        self.model.add("brief", brief(clarification_questions=["Which jurisdiction?"]), brief())
        self.model.add("planner", plan(CONTROL))
        self.model.add("url", message("Public filing.", custom_metadata=retrieval()))
        self.model.add("worker", read_call(), message("A holder has 55% of the votes."))
        self.model.add("worker_evaluator", assessment())
        self.model.add("evaluator", message("Draft conclusions."))

        first = await self.assistant.ask("Investigate Example Holdings.")
        self.assertEqual(first.stages, ["start", "research_brief"])
        self.assertIn("Which jurisdiction?", first.answer)
        self.assertEqual(first.record.status, "needs_clarification")
        self.assertNotIn("planner", self.model._requests)

        second = await self.assistant.ask("United Kingdom.")
        self.assertEqual(second.stages, [
            "start", "research_brief", "research_planner", "research_workers", "research_evaluator"
        ])
        self.assertEqual(second.record.status, "awaiting_review")
        self.assertEqual(second.record.brief.aliases, ["Example Group"])
        self.assertIn("previous_brief", str(self.model._requests["brief"][1].contents))
        self.assertIn("Example Retail", str(self.model._requests["planner"][0].contents))
        self.assertIn("Checked the original", str(self.model._requests["evaluator"][0].contents))

    async def test_empty_and_blank_plans_wait_for_scope_then_recover(self):
        self.model.add("brief", brief(), brief(), brief())
        blank = CONTROL.model_copy(update={"question": "   "})
        self.model.add("planner", plan(), plan(blank), plan(CONTROL))
        for request in ("Investigate the company.", "Investigate its owners."):
            turn = await self.assistant.ask(request)
            self.assertEqual(turn.stages, ["start", "research_brief", "research_planner"])
            self.assertEqual(turn.record.status, "needs_clarification")
            self.assertFalse(turn.record.draft)
            self.assertIn("specify a question", turn.answer)
            for command in ("/approve", "/revise Shorten it."):
                refused = await self.assistant.ask(command)
                self.assertIn("no research draft", refused.answer)
                self.assertEqual(refused.record, turn.record)

        self.model.add("url", message("Public filing.", custom_metadata=retrieval()))
        self.model.add("worker", read_call(), message("Registry unavailable."))
        self.model.add("worker_evaluator", assessment("unresolved"))
        self.model.add("evaluator", message("Ownership remains unclear."))
        recovered = await self.assistant.ask(CONTROL.question)
        self.assertEqual(recovered.record.status, "awaiting_review")
        self.assertEqual(recovered.record.request, "Investigate the company.")

    async def test_gaps_are_shown_before_approval_and_after_revision(self):
        self.standard_run(CONTROL)
        self.model.add("url", message("Public filing.", custom_metadata=retrieval()))
        self.model.add("worker", read_call(), message("Only the subsidiary was identified."))
        self.model.add("worker_evaluator", structured(Assessment(
            decision="follow_up", assessment="Parent registry filing missing.",
            report="Control remains uncertain.", next_step=CONTROL.question,
        )))
        self.model.add("evaluator", message("Revised draft."))
        for request in ("Investigate control.", "/revise Shorten the draft."):
            turn = await self.assistant.ask(request)
            self.assertEqual(turn.record.status, "awaiting_review")
            self.assertNotIn("No public source returned readable evidence", turn.answer)
            self.assertIn(CONTROL.question + " [partial]", turn.answer)
            self.assertIn("Parent registry filing missing.", turn.answer)
            self.assertIn("No new follow-up question", turn.answer)
            self.assertLess(turn.answer.index("[partial]"), turn.answer.index("You can approve"))
        approved = await self.assistant.ask("/approve")
        self.assertEqual(approved.record.status, "approved")

    async def test_each_worker_has_an_independent_evaluation_loop_and_report(self):
        self.standard_run(CONTROL)
        first = "股东名册摘要显示 North Ltd 持股 55%，未披露表决权比例。"
        follow_up = "读取发行人最新公告，核对普通表决权比例和生效日期。"
        filing = "发行人公告：截至 2025-06-30，North Ltd 持有 55% 的普通表决权。"
        cross_check = "用同一日期的登记记录独立核验公告。"
        partial = "公告支持 55% 普通表决权；登记记录日期较早，仍缺同日独立印证。"
        self.model.add("url", message(filing, custom_metadata=retrieval()))
        self.model.add("worker", message(first), read_call(), message(filing),
                       message("登记记录早于公告日期。"))
        self.model.add(
            "worker_evaluator",
            assessment("follow_up", first, follow_up),
            assessment("follow_up", filing, cross_check),
            assessment("follow_up", partial, "寻找同日登记记录。"),
        )
        turn = await self.assistant.ask("Check voting control.")
        report = turn.record.worker_reports[0]
        self.assertEqual((report.status, report.passes), ("partial", 3))
        self.assertIn("follow-up limit", report.stopping_reason)
        final_input = json.loads(self.model._requests["evaluator"][0].contents[-1].parts[0].text)
        self.assertEqual(final_input["record"]["worker_reports"][0]["report"], partial)

        # Read what the graph actually delivered at each hand-off.
        worker_round_two = json.loads(self.model._requests["worker"][1].contents[-1].parts[0].text)
        evaluations = [
            json.loads(request.contents[-1].parts[0].text)
            for request in self.model._requests["worker_evaluator"]
        ]
        feedback = worker_round_two["previous_evaluation"]
        self.assertEqual(evaluations[0]["research"], first)
        self.assertEqual((feedback["report"], feedback["next_step"]), (first, follow_up))
        self.assertEqual(evaluations[1]["research"], filing)
        self.assertIn("url_context", turn.calls)
        if os.environ.get("SHOW_LEARN_DEMO") == "1":
            print("\nLearn 阶段 · 虚构案例／离线回放")
            print("调查问题　North Ltd 是否持有多数普通表决权？")
            print("第一轮　　" + evaluations[0]["research"])
            print("反馈传入第二轮　" + feedback["next_step"])
            print("第二轮　　" + evaluations[1]["research"])
            print("第三轮复核　" + report.report)
            print(f"停止条件　达到追查上限，共 {report.passes} 轮，状态 {report.status}。", flush=True)

    async def test_parallel_worker_reports_keep_their_task_and_stop_independently(self):
        self.standard_run(CONTROL, LEGAL)
        self.model.add("worker", message("Ownership finding."), message("Legal finding."))
        self.model.add("worker_evaluator", assessment(), assessment("unresolved", "Gap."))
        turn = await self.assistant.ask("Investigate the two workstreams.")
        by_question = {report.task.question: report for report in turn.record.worker_reports}
        self.assertEqual(set(by_question), {CONTROL.question, LEGAL.question})
        self.assertCountEqual([report.status for report in by_question.values()], ["complete", "unresolved"])
        self.assertEqual(len(self.model._requests["worker_evaluator"]), 2)

    async def test_status_reads_case_without_running_research(self):
        empty = await self.assistant.ask("/status")
        self.assertIn("Case status: new", empty.answer)
        self.assertIn("No worker reports recorded.", empty.answer)

        self.standard_run(LEGAL)
        self.model.add("url", message("Public filing.", custom_metadata=retrieval()))
        self.model.add("worker", read_call(), message("Registry unavailable."))
        self.model.add("worker_evaluator", assessment("unresolved", "Evidence gap."))
        original = await self.assistant.ask("Check disputes.")
        status = await self.assistant.ask("/status")
        self.assertEqual(status.record, original.record)
        self.assertEqual(status.calls, [])
        self.assertIn("Case status: awaiting_review", status.answer)
        self.assertIn(LEGAL.question, status.answer)
        self.assertIn("[unresolved, rounds: 1]", status.answer)
        self.assertIn("Source quality reviewed.", status.answer)

    async def test_restart_revision_and_approval_follow_report_review(self):
        self.standard_run(CONTROL)
        self.model.add("url", message("Public filing.", custom_metadata=retrieval()))
        self.model.add("worker", read_call(), message("Ownership finding."))
        self.model.add("worker_evaluator", assessment())
        self.model.add("feedback", structured(Feedback(action="revise")))
        self.model.add("evaluator", message("Revised report."))
        first = await self.assistant.ask("Screen Example Holdings.")
        second = await self.assistant.ask("Shorten the draft.")
        self.assertEqual(second.stages, ["start", "research_evaluator"])
        self.assertEqual(second.record.draft, "Revised report.")
        self.assertEqual(first.record.draft, "Report for review.")
        saved_brief = await self.assistant.ask("/brief")
        self.assertEqual(saved_brief.stages, ["start", "show_brief"])
        self.assertIn("Example Retail", saved_brief.answer)
        third = await self.assistant.ask("/approve")
        self.assertEqual(third.record.status, "approved")
        self.model.add("brief", brief(brief_only=True))
        fourth = await self.assistant.ask("/restart")
        self.assertEqual(fourth.stages, ["start", "research_brief"])
        self.assertEqual(fourth.record.status, "brief_ready")
        self.assertEqual(fourth.record.request, "Screen Example Holdings.")
        self.assertFalse(fourth.record.draft)

    async def test_all_research_stages_can_load_skills_and_read_the_web(self):
        self.model.add(
            "brief", call("list_skills"), call("load_skill", skill_name="dd-checklist"), brief(),
        )
        self.model.add(
            "planner",
            call("load_skill", skill_name="initiating-coverage"),
            call("load_skill_resource", skill_name="initiating-coverage",
                 file_path="assets/quality-checklist.md"),
            plan(CONTROL),
        )
        self.model.add("worker", call("fetch_public_document", url=URL), message("55% of votes."))
        self.model.add("worker_evaluator", read_call(), assessment())
        self.model.add("url", message("55% of votes.", custom_metadata=retrieval()))
        self.model.add("evaluator", message("The filing supports the finding."))

        with patch("due_diligence.runtime.fetch_document", new_callable=AsyncMock) as fetch:
            fetch.return_value = {"status": "retrieved", "text": "55% of votes.", "url": URL}
            turn = await self.assistant.ask("Investigate the ownership filing.")
        self.assertCountEqual(turn.calls, [
            "list_skills", "load_skill", "load_skill", "load_skill_resource",
            "fetch_public_document", "httpx_fetch", "read_public_url", "url_context",
        ])
        self.assertNotIn("Evidence gaps to review", turn.answer)
        expected = {
            "search_public_web", "read_public_url", "fetch_public_document",
            "list_skills", "load_skill", "load_skill_resource",
        }
        for role in ("brief", "planner", "worker", "worker_evaluator", "evaluator"):
            declarations = {
                decl.name for tool in self.model._requests[role][0].config.tools or []
                for decl in tool.function_declarations or []
            }
            self.assertTrue(expected.issubset(declarations), role)
            self.assertNotIn("run_skill_script", declarations, role)
        self.assertIn("deep-research", str(self.model._requests["brief"][1].contents))
        self.assertIn("Due Diligence Checklist", str(self.model._requests["brief"][2].contents))
        self.assertIn("Pre-Delivery Final Check", str(self.model._requests["planner"][2].contents))

    async def test_grounded_search_text_stays_outside_question_reports(self):
        self.model.add(
            "brief", call("search_public_web", query="Example Holdings official filings"), brief(),
        )
        self.model.add("planner", plan(CONTROL))
        self.model.add("worker", message("No original available."))
        self.model.add("worker_evaluator", assessment("unresolved"))
        self.model.add("evaluator", message("Discovery is available separately."))
        self.model.add("search", message(
            LEAD, grounding_metadata=types.GroundingMetadata(
                search_entry_point=types.SearchEntryPoint(rendered_content="<div>Search</div>")
            )
        ))
        turn = await self.assistant.ask("Find public leads.")
        self.assertCountEqual(turn.calls, ["search_public_web", "google_search"])
        self.assertEqual(turn.searches[0].text, LEAD)
        self.assertIn("No public source returned readable evidence", turn.answer)
        self.assertIn(CONTROL.question + " [unverified]", turn.answer)
        self.assertEqual(turn.record.status, "awaiting_source")
        self.assertNotIn("evaluator", self.model._requests)
        for role in ("brief", "planner", "worker", "worker_evaluator"):
            self.assertNotIn(LEAD, str([request.contents for request in self.model._requests[role]]))

    async def test_brief_404_waits_then_plans_with_replacement_for_same_case(self):
        missing = "https://example.com/withdrawn"
        request = "Investigate the voting rights of Example Holdings."
        self.model.add("brief", call("fetch_public_document", url=missing),
                       brief(clarification_questions=["Where is the filing?"]), brief(sources=[URL]))
        self.model.add("planner", plan(CONTROL))
        self.model.add("worker", message("The replacement confirms control."))
        self.model.add("worker_evaluator", assessment())
        self.model.add("evaluator", message(f"55% voting rights ({URL})."))
        unavailable = {"status": "http_error", "http_status": 404, "url": missing}
        document = {"status": "retrieved", "text": "North Ltd holds 55%.", "url": URL}
        with patch("due_diligence.runtime.fetch_document", side_effect=[unavailable, unavailable, document]):
            waiting = await self.assistant.ask(request)
            self.assertEqual(waiting.stages, ["start", "research_brief"])
            self.assertEqual(waiting.record.status, "awaiting_source")
            self.assertIsNone(waiting.record.plan)
            self.assertFalse(waiting.record.draft)
            self.assertIn("404", waiting.answer)
            self.assertIn("announcement", waiting.answer)
            retry = await self.assistant.ask(missing)
            self.assertEqual(retry.record, waiting.record)
            resumed = await self.assistant.ask(URL)
        self.assertEqual(resumed.record.request, request)
        self.assertEqual(resumed.record.status, "awaiting_review")
        self.assertEqual(resumed.record.worker_reports[0].passes, 1)
        self.assertEqual(resumed.stages, ["start", "receive_source", "research_brief",
                                        "research_planner", "research_workers", "research_evaluator"])
        for role in ("brief", "worker"):
            self.assertIn(document["text"], str(self.model._requests[role][-1].contents))
        self.assertIn(request, str(self.model._requests["planner"][0].contents))
        self.assertIn(URL, resumed.record.draft)

    async def test_company_name_waits_for_readable_original_then_resumes_plan(self):
        self.standard_run(CONTROL)
        self.model.add("worker", message("Guess only."), message("Filing confirms the parent."))
        self.model.add("worker_evaluator", assessment(), assessment())
        first = await self.assistant.ask("Example Holdings")
        self.assertEqual(first.record.status, "awaiting_source")
        self.assertIn("official website or a published announcement", first.answer)
        self.assertFalse(first.record.draft)
        self.assertNotIn("evaluator", self.model._requests)

        with patch("due_diligence.runtime.fetch_document", new_callable=AsyncMock) as fetch:
            for reply in ("/approve", "No link yet", "http://localhost/private"):
                waiting = await self.assistant.ask(reply)
                self.assertEqual(waiting.record, first.record)
                self.assertEqual(waiting.source_calls, 0)
            fetch.assert_not_awaited()
            fetch.side_effect = [
                {"status": "http_error"},
                {"status": "retrieved", "url": URL, "text": "  "},
                {"status": "retrieved", "url": URL, "text": "Public filing identifies the parent."},
            ]
            for _ in range(2):
                failed = await self.assistant.ask(URL)
                self.assertEqual(failed.record, first.record)
                self.assertIn("Could not read", failed.answer)
                self.assertEqual(failed.source_calls, 1)
            resumed = await self.assistant.ask(f"公告链接：[公告]({URL})。")
            self.assertEqual(fetch.await_args.args[0], URL)
        self.assertEqual(resumed.record.request, first.record.request)
        self.assertEqual(resumed.record.brief, first.record.brief)
        self.assertEqual(resumed.record.plan, first.record.plan)
        self.assertEqual(resumed.record.status, "awaiting_review")
        self.assertEqual(resumed.record.worker_reports[0].passes, 2)
        self.assertEqual(resumed.stages, ["start", "receive_source", "research_workers", "research_evaluator"])
        worker_input = str(self.model._requests["worker"][-1].contents)
        self.assertIn("Public filing identifies the parent.", worker_input)
        self.assertIn(URL, worker_input)
        self.assertIn("prior_worker_report", worker_input)
        approved = await self.assistant.ask("/approve")
        self.assertEqual(approved.record.status, "approved")

    async def test_final_evaluator_can_use_reserved_source_budget(self):
        limited = ResearchAssistant(self.model, max_source_calls=2)
        self.addAsyncCleanup(limited.close)
        self.model.add("brief", read_call(), brief())
        self.model.add("planner", plan(CONTROL))
        self.model.add("worker", read_call(), message("The worker could not fetch a source."))
        self.model.add("worker_evaluator", assessment("follow_up", next_step="Read an update."))
        self.model.add("evaluator", read_call(), message("Report for review."))
        self.model.add("url", message("First filing.", custom_metadata=retrieval()), message("55%.", custom_metadata=retrieval()))

        turn = await limited.ask("Investigate voting control.")
        self.assertEqual(turn.source_calls, 2)
        self.assertEqual(turn.record.worker_reports[0].status, "partial")
        worker_inputs = str(self.model._requests["worker"][1].contents)
        self.assertIn("source_call_limit", worker_inputs)

    async def test_url_context_does_not_release_content_without_requested_url_success(self):
        self.standard_run(CONTROL)
        self.model.add("worker", read_call(), message("The source is unavailable."))
        self.model.add("url", message(
            "Unverified synthetic content.", custom_metadata=retrieval("https://other.example.org/")
        ))
        self.model.add("worker_evaluator", assessment("unresolved"))
        await self.assistant.ask("Read the ownership source.")
        response = str(self.model._requests["worker"][-1].contents)
        self.assertIn("unverified", response)
        self.assertNotIn("Unverified synthetic content.", response)

    async def test_native_url_model_preserves_provider_metadata(self):
        raw = types.GenerateContentResponse(candidates=[types.Candidate(
            content=types.Content(role="model", parts=[types.Part(text="Ownership filing.")]),
            url_context_metadata=types.UrlContextMetadata(url_metadata=[types.UrlMetadata(
                retrieved_url=URL, url_retrieval_status=SUCCESS,
            )]),
        )])
        generate = AsyncMock(return_value=raw)
        client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
        with patch.object(UrlReadingGemini, "api_client", client):
            reader = UrlReadingGemini(model="gemini-test")
            request = LlmRequest(model="gemini-test", config=types.GenerateContentConfig(
                tools=[types.Tool(url_context=types.UrlContext())]
            ))
            results = [result async for result in reader.generate_content_async(request)]
        self.assertEqual(results[0].custom_metadata, retrieval())


class UrlTests(TestCase):
    def test_public_urls_reject_private_addresses_and_credentials(self):
        for url in ("file:///etc/passwd", "http://localhost/", "http://127.0.0.1/", "http://[::1]/",
                    "http://10.0.0.1/", "https://example.com.internal/",
                    "https://user:password@example.com/", "https://example.com:8080/"):
            with self.subTest(url=url):
                self.assertIsNone(public_url(url))
        self.assertEqual(public_url(f"{URL}#page=4"), URL)
