"""Check the evidence ledger, claim checks and their place in the review workflow."""

import json
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from due_diligence.evidence import (
    Claim, Evidence, add_evidence, check_claim, dates, locate, normalize, review_gaps,
)
from due_diligence.runtime import ResearchAssistant
from test_agent_core import CONTROL, URL, ScriptedGemini, assessment, brief, call, message, plan

TEXT = ("Example Holdings Ltd\n\nSubstantial shareholders as at 30 June 2025\n"
        "North Ltd held 55% of the issued ordinary shares\nof Example Holdings Ltd.\n"
        "North Ltd held 61.5% of the voting rights of Example Holdings Ltd.")
QUOTE = "North Ltd held 61.5% of the voting rights of Example Holdings Ltd."


def evidence(text=TEXT, **fields):
    return Evidence(id="E1", url=URL, page=3, text=text, **fields)


def claim(**fields):
    values = dict(id="C1", statement="North Ltd holds 61.5% of votes [E1].", holder="North Ltd",
                  entity="Example Holdings Ltd", metric="voting_rights", value="61.5%",
                  as_of="30 June 2025", evidence_id="E1", quote=QUOTE)
    return Claim(**{**values, **fields})


class LedgerTests(TestCase):
    def test_normalize_and_dates_cover_pdf_html_and_chinese_formats(self):
        self.assertEqual(normalize("“55 per cent”  of votes"), '"55%" of votes')
        self.assertEqual(normalize("持有５５％"), "持有55%")
        self.assertEqual(dates("as at 30 June 2025"), {(2025, 6, 30)})
        self.assertEqual(dates("June 30, 2025 and 2024-12-31"), {(2025, 6, 30), (2024, 12, 31)})
        self.assertEqual(dates("截至2025年6月30日"), {(2025, 6, 30)})
        self.assertEqual(dates("FY2024"), {(2024, 0, 0)})
        # A bare year beside a full date of the same year adds nothing.
        self.assertEqual(dates("Annual report 2024. As at 31 Dec 2024"), {(2024, 12, 31)})

    def test_locate_counts_non_empty_paragraphs_and_spans_lines(self):
        item = evidence()
        self.assertEqual(locate(QUOTE, item), (5, 5))
        self.assertEqual(locate("held 55% of the issued ordinary shares of Example Holdings", item), (3, 4))
        self.assertEqual(locate("North Ltd held 55% ... of Example Holdings Ltd", item), (3, 4))
        self.assertIsNone(locate("North Ltd held 65% of the voting rights", item))
        self.assertIsNone(locate(" ... ", item))

    def test_add_evidence_reuses_the_id_of_the_same_slice(self):
        ledger = []
        first = add_evidence(ledger, URL, "page three", page=3)
        self.assertEqual(add_evidence(ledger, URL, "page three again", page=3).id, first.id)
        self.assertEqual(add_evidence(ledger, URL, "page four", page=4).id, "E2")
        self.assertEqual(add_evidence(ledger, URL, "summary", kind="url_context_summary").id, "E3")


class ClaimCheckTests(TestCase):
    def check(self, item=None, period="", **fields):
        return check_claim(claim(**fields), [item or evidence()], ["Example Holdings"], period)

    def test_supported_voting_claim_is_verified_with_page_and_paragraph(self):
        result = self.check()
        self.assertEqual(result.status, "verified", result.issues)
        self.assertEqual(result.locator, "page 3, paragraph 5")
        self.assertIn("61.5% voting-rights figure is supported by E1", result.supported)

    def test_shareholding_excerpt_does_not_support_voting_rights(self):
        result = self.check(value="55%", quote="North Ltd held 55% of the issued ordinary shares of Example Holdings Ltd.")
        self.assertEqual(result.status, "needs_review")
        self.assertIn("55% shareholding is supported", result.supported)
        self.assertIn("voting-rights percentage needs review: E1 discloses shareholding only", result.issues[0])
        devoted = "North Ltd, devoted to retail, held 55% of the shares of Example Holdings Ltd as at 30 June 2025."
        self.assertEqual(self.check(evidence(devoted), value="55%", quote=devoted).status, "needs_review")
        inverse = self.check(metric="shareholding")
        self.assertIn("shareholding needs review: E1 discloses voting-rights percentage only", inverse.issues[0])

    def test_period_is_checked_against_the_claim_and_the_case(self):
        stale = self.check(as_of="31 December 2025")
        self.assertIn("as at 30 June 2025, but the draft states it for 31 December 2025", stale.issues[0])
        case = self.check(as_of="30 June 2025", period="FY2026")
        self.assertIn("the case reporting period is FY2026", case.issues[0])
        undated = self.check(evidence(TEXT.replace(" as at 30 June 2025", "")))
        self.assertIn("gives no date", undated.issues[0])

    def test_source_company_holder_value_and_kind_are_checked(self):
        self.assertEqual(self.check(evidence_id="E7").status, "unverifiable")
        self.assertIn("cannot be found", self.check(quote="North Ltd controls the board.").issues[0])
        other = evidence(TEXT.replace("Example Holdings Ltd", "Other Co"))
        issues = check_claim(claim(entity="Example Holdings Ltd", quote=QUOTE.replace("Example Holdings Ltd", "Other Co")),
                             [other], ["Example Holdings"]).issues
        self.assertTrue(any("does not name Example Holdings Ltd" in issue for issue in issues))
        self.assertIn("does not state 60%", self.check(value="60%").issues[0])
        self.assertIn("holder South Ltd", self.check(holder="South Ltd").issues[0])
        self.assertIn("URL Context summary", self.check(evidence(kind="url_context_summary")).issues[0])

    def test_control_is_always_left_to_the_reviewer(self):
        result = self.check(metric="control", value="61.5%")
        self.assertEqual(result.status, "needs_review")
        self.assertIn("interpretive", result.issues[-1])
        self.assertTrue(result.supported)

    def test_chinese_disclosure_can_verify_a_voting_claim(self):
        text = "截至2025年6月30日，North Ltd 持有 Example Holdings 55% 的表决权。"
        result = self.check(evidence(text), value="55%", quote=text)
        self.assertEqual(result.status, "verified", result.issues)

    def test_review_gaps_flag_uncited_and_unread_citations_and_missing_voting_evidence(self):
        ledger = [evidence()]
        share = claim(metric="shareholding", value="55%",
                      quote="North Ltd held 55% of the issued ordinary shares of Example Holdings Ltd.")
        checks = [check_claim(share, ledger, ["Example Holdings"])]
        draft = ("North Ltd holds 55% of the shares [E1]. It holds 61.5% of votes. "
                 "A third filing says 40% of shares [E9]. Revenue rose 5%.")
        gaps = review_gaps(draft, [share], checks, ledger, "Who has the voting rights?")
        self.assertEqual(len(gaps), 3, gaps)
        self.assertIn('without an evidence ID: "It holds 61.5% of votes."', gaps[0])
        self.assertIn("cites E9, which was not read", gaps[1])
        self.assertIn("No cited evidence verifies the voting-rights percentage. The 55% shareholding", gaps[2])
        self.assertEqual(review_gaps("Fine.", [], [], ledger, "Who controls it?"), [])


class WorkflowTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.model = ScriptedGemini(model="gemini-test")
        self.assistant = ResearchAssistant(self.model)
        self.addAsyncCleanup(self.assistant.close)

    async def test_claims_are_checked_against_evidence_read_after_a_replacement_source(self):
        missing = "https://example.com/withdrawn"
        statement = "North Ltd holds 61.5% of the voting rights [E1]."
        self.model.add("brief", call("fetch_public_document", url=missing),
                       brief(reporting_period="30 June 2025"), brief(reporting_period="30 June 2025"))
        self.model.add("planner", plan(CONTROL))
        self.model.add("worker", call("record_claim", statement="x", holder="", entity="", metric="other",
                                      value="", as_of="", evidence_id="E1", quote="x"),
                       message("E1 page 3 discloses 61.5% of votes."))
        self.model.add("worker_evaluator", assessment())
        self.model.add("evaluator", call(
            "record_claim", statement=statement, holder="North Ltd", entity="Example Holdings",
            metric="voting_rights", value="61.5%", as_of="30 June 2025", evidence_id="e1", quote=QUOTE,
        ), message(statement), message("Shorter draft without claims."))
        document = {"status": "retrieved", "url": URL, "page": 3, "text": TEXT}
        with patch("due_diligence.runtime.fetch_document",
                   side_effect=[{"status": "http_error", "http_status": 404, "url": missing}, document]):
            await self.assistant.ask("Check the voting rights of Example Holdings.")
            turn = await self.assistant.ask(URL)

        record = turn.record
        self.assertEqual([(e.id, e.url, e.page) for e in record.evidence], [("E1", URL, 3)])
        self.assertIn('"evidence_id": "E1"', str(self.model._requests["worker"][0].contents))
        # Only the evaluator is given record_claim; a worker's attempt is rejected by ADK.
        self.assertIn("no tool with that name", str(self.model._requests["worker"][1].contents))
        declared = {role: {d.name for tool in self.model._requests[role][0].config.tools
                           for d in tool.function_declarations or []} for role in ("worker", "evaluator")}
        self.assertNotIn("record_claim", declared["worker"])
        self.assertIn("record_claim", declared["evaluator"])
        evaluator_input = json.loads(self.model._requests["evaluator"][0].contents[-1].parts[0].text)
        self.assertEqual(evaluator_input["evidence_register"][0]["evidence_id"], "E1")
        self.assertNotIn("evidence", evaluator_input["record"])
        self.assertEqual([c.status for c in record.claim_checks], ["verified"])
        self.assertIn(f"Evidence cited:\n- E1 {URL} (page 3)", turn.answer)
        self.assertNotIn("Evidence gaps to review", turn.answer)
        status = await self.assistant.ask("/status")
        self.assertIn("Claim checks: 1 verified, 0 needs review, 0 unverifiable", status.answer)
        self.assertIn("(E1, page 3, paragraph 5)", status.answer)

        revised = await self.assistant.ask("/revise Shorten it.")
        self.assertEqual((revised.record.claims, revised.record.claim_checks), ([], []))
        self.assertIn("No cited evidence verifies the voting-rights percentage.", revised.answer)
