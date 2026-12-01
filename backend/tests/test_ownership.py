"""PR #1 checks on the new backend."""
from unittest import TestCase

from diligence.report.ownership import Claim, Evidence, check_claim, dates, locate, normalize

URL = "https://issuer.example/filing"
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


async def test_report_flags_converting_shareholding_into_votes(services):
    from dataclasses import replace
    from diligence.references import record_reference
    from diligence.report.ownership import update_ownership_gaps
    from diligence.schemas import FinalReport, OwnershipDisclosure
    from .fakes import ABOUT_URL, fake_fetch

    cid = services.store.create_case("Verify voting rights", title="Voting rights")
    quote = "North Ltd held 22.08% of the ordinary shares in Example Holdings Ltd as at 30 June 2025."
    doc = replace(await fake_fetch(ABOUT_URL), text=quote)
    source, _ = services.library.add(cid, doc)
    ref = record_reference(services, cid, source.id, quotes=[quote]).ref
    statement = f"North Ltd held 22.08% of the voting rights [{ref.n}]."
    disclosure = OwnershipDisclosure(statement=statement, reference=ref.n, holder="North Ltd",
                                     entity="Example Holdings Ltd", metric="voting_rights", value="22.08%",
                                     as_of="30 June 2025", quote=quote)
    report = FinalReport(storyline="", title="Control", subject="Example Holdings Ltd",
                         overall_risk="insufficient_information", executive_summary=statement, key_risks=[],
                         sections=[], timeline=[], information_gaps=[], excluded_notes="",
                         ownership_disclosures=[disclosure])
    update_ownership_gaps(services, cid, report)
    assert any("shareholding only" in note for note in report.information_gaps)
    disclosure.quote = "North Ltd held all of the votes."
    update_ownership_gaps(services, cid, report)
    assert any("cannot be found" in note for note in report.information_gaps)
    assert not any("shareholding only" in note for note in report.information_gaps)
