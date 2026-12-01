"""Offline scenario replay through the same orchestrator used by the CLI and web app."""

import re
from dataclasses import replace

from diligence.web.fetch import FetchError
from diligence.workflow.orchestrator import Orchestrator

from .fakes import ABOUT_URL, FakeModel, fake_fetch

ISSUER = "https://issuer.example/notice"
REGISTRY = "https://registry.example/notice"
DATE = "30 June 2025"
ORIGINALS = {
    ISSUER: f"At {DATE}, North Ltd held 55% of the voting rights in Acme Water Ltd.",
    REGISTRY: f"At {DATE}, North Ltd held 45% of the voting rights in Acme Water Ltd.",
}


class VotingCaseModel(FakeModel):
    """Script the agent decisions; pass actual tool outputs through to the report writer."""

    def __init__(self, urls):
        super().__init__()
        self.urls = urls

    def _researcher(self, text, outs):
        if not outs:
            tid = re.search(r"Task T(\d+):", text).group(1)
            url = self.urls[(int(tid) - 1) % len(self.urls)]
            return self._call("fetch_page", {"url": url, "render": False})
        if len(outs) == 1 and (source := re.search(r"archived as (S\d+)", outs[0], re.I)):
            quote = next((q for q in ORIGINALS.values() if q in outs[0]), "")
            assert quote, "the researcher must receive the source text"
            return self._call("record_reference", {
                "source_id": source[1], "quotes": [quote], "summary": "", "note": "",
                "assessment": "dated voting disclosure", "reliability": "high", "primary": True,
            })
        return self._final({"answer": outs[-1], "confidence": "low", "leads": [],
                            "open_issues": [], "queries_tried": []})

    def _synthesizer(self, text, outs):
        digest = text.split("## References (cite as [n];", 1)[1]
        disclosures = []
        for entry in re.split(r"(?m)(?=^\[\d+\] )", digest):
            number = re.match(r"\[(\d+)\]", entry)
            quote = next((q for q in ORIGINALS.values() if q in entry), None)
            if number and quote:
                n = int(number[1])
                disclosures.append({"statement": f"{quote.rstrip('.')} [{n}].", "reference": n,
                                    "holder": "North Ltd", "entity": "Acme Water Ltd",
                                    "metric": "voting_rights", "value": re.search(r"\d+%", quote)[0],
                                    "as_of": DATE, "quote": quote})
        summary = " ".join(d["statement"] for d in disclosures)
        if len({d["value"] for d in disclosures}) > 1:
            summary += " The discrepancy remains unresolved."
        return self._final({"title": "Voting rights", "subject": "Acme Water Ltd", "storyline": "",
                            "overall_risk": "insufficient_information", "executive_summary": summary,
                            "sections": [], "key_risks": [], "timeline": [], "information_gaps": [],
                            "excluded_notes": "", "ownership_disclosures": disclosures})


def install_voting_case(services, urls, *, scope_404=False):
    services.model_provider.model = VotingCaseModel(urls)
    requests = []

    async def fetch(url, **options):
        requests.append(url)
        if url in ORIGINALS:
            return replace(await fake_fetch(ABOUT_URL), url=url, final_url=url,
                           title="Voting rights notice", text=ORIGINALS[url], links=[])
        if url == ABOUT_URL and not scope_404:
            return await fake_fetch(url)
        raise FetchError(f"HTTP 404 for {url}", status=404)

    services.fetcher.fetch = fetch
    return requests


async def test_ambiguous_company(services):
    print("\nCompany name collision | expected: clarify identity before investigating")
    orch = Orchestrator(services)
    cid = await orch.start("Investigate Acme Water. There are two unrelated companies with this name.")
    first = await orch.advance(cid)
    assert first.interrupt.kind == "confirm_scope"
    assert first.interrupt.payload["scope"]["is_ambiguous"]
    assert len(first.interrupt.payload["scope"]["candidates"]) >= 2
    assert not services.store.list_tasks(cid) and not services.store.latest_report(cid)
    clarified = await orch.advance(cid, {"action": "reply", "text": "Use the Singapore-listed company."})
    assert not clarified.interrupt.payload["scope"]["is_ambiguous"]
    assert clarified.interrupt.payload["scope"]["jurisdiction"] == "Singapore"
    print("Actual: scope confirmation, two candidates, zero tasks; Singapore selected. PASS")


async def test_conflicting_originals(services):
    print("\nConflicting originals | expected: cite both voting figures and retain the disagreement")
    reads = install_voting_case(services, [ISSUER, REGISTRY])
    orch = Orchestrator(services)
    cid = await orch.start("Compare the issuer and registry voting-rights disclosures for Acme Water.")
    await orch.advance(cid)
    out = await orch.advance(cid, {"action": "confirm"})
    assert out.interrupt.kind == "review_report"
    report = services.store.latest_report(cid)[1]
    assert {ISSUER, REGISTRY} <= set(reads)
    for ref in services.store.list_references(cid):
        url = services.store.get_source(cid, ref.source_id).final_url
        assert ref.excerpts[0].text == ORIGINALS[url]
        assert f"{ORIGINALS[url][:-1]} [{ref.n}]" in report.executive_summary
    assert len(services.store.list_references(cid)) == 2
    assert "unresolved" in report.executive_summary
    assert not report.information_gaps
    print(f"Actual: {report.executive_summary} PASS")


async def test_missing_original_and_replacement(services):
    print("\nUnavailable original | expected: wait, reject a second 404, resume the same case and cite the replacement")
    reads = install_voting_case(services, [ISSUER], scope_404=True)
    request = f"Investigate Acme Water voting rights using its official original at {ABOUT_URL}."
    orch = Orchestrator(services)
    cid = await orch.start(request)
    first = await orch.advance(cid)
    assert first.status == "awaiting_source" and not services.store.list_tasks(cid)
    assert not services.store.list_sources(cid) and not services.store.latest_report(cid)
    again = await Orchestrator(services).advance(cid)
    assert again.interrupt.id == first.interrupt.id
    failed = await orch.advance(cid, {"action": "supply", "url": "https://issuer.example/still-missing"})
    assert failed.status == "awaiting_source" and not services.store.latest_report(cid)
    scope = await orch.advance(cid, {"action": "supply", "url": ISSUER})
    assert scope.interrupt.kind == "confirm_scope"
    out = await orch.advance(cid, {"action": "confirm"})
    assert out.case_id == cid and out.interrupt.kind == "review_report"
    assert services.store.get_case(cid)["request"] == request
    report = services.store.latest_report(cid)[1]
    ref, = services.store.list_references(cid)
    assert services.store.get_source(cid, ref.source_id).final_url == ISSUER
    assert ISSUER in reads and f"55% of the voting rights in Acme Water Ltd [{ref.n}]" in report.executive_summary
    print(f"Actual: 404 → awaiting_source → 404 → awaiting_source → review_report; {report.executive_summary} PASS")
