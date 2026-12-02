"""Evidence-review scenarios replayed offline through the same orchestrator the CLI and web app use.

Adapted from PR #3 (test_case_eval.py). Each scenario prints its expected and observed behaviour:

* company name collision: the identity is clarified before any research starts;
* conflicting originals: both dated figures are cited verbatim and the disagreement is kept;
* missing original: a 404 is reported to the research agent, which finds the document under
  another URL; the case does not pause.

The model decisions are scripted (a fake LLM), so these scenarios test the workflow and the
evidence chain (archiving, verbatim quotes, reference numbers, citations), not model quality;
``diligence evaluate`` measures real runs. Run with ``uv run pytest -q -s tests/test_scenarios.py``.
"""

import re
from dataclasses import replace

from diligence.safety import check_cited_figures
from diligence.web.fetch import FetchError
from diligence.workflow.orchestrator import Orchestrator

from .fakes import ABOUT_URL, FakeModel, fake_fetch

ISSUER = "https://issuer.example/notice"
REGISTRY = "https://registry.example/notice"
MISSING = "https://issuer.example/old-notice"
DATE = "30 June 2025"
ORIGINALS = {
    ISSUER: f"At {DATE}, North Ltd held 55% of the voting rights in Acme Water Ltd.",
    REGISTRY: f"At {DATE}, North Ltd held 45% of the voting rights in Acme Water Ltd.",
}


class VotingCaseModel(FakeModel):
    """Script the agent decisions; pass the actual tool outputs through to the report writer."""

    def __init__(self, urls, fallback: str = ""):
        super().__init__()
        self.urls = urls
        self.fallback = fallback      # where a researcher looks after a failed fetch
        self.fetch_errors: list[str] = []

    def _researcher(self, text, outs):
        if not outs:
            tid = re.search(r"Task T(\d+):", text).group(1)
            url = self.urls[(int(tid) - 1) % len(self.urls)]
            return self._call("fetch_page", {"url": url, "render": False})
        if outs[-1].startswith("Fetch failed") and self.fallback:
            self.fetch_errors.append(outs[-1])
            return self._call("fetch_page", {"url": self.fallback, "render": False})
        if (source := re.search(r"archived as (S\d+)", outs[-1], re.I)) and not any("Recorded" in o for o in outs):
            quote = next((q for q in ORIGINALS.values() if q in outs[-1]), "")
            assert quote, "the researcher must receive the source text"
            return self._call("record_reference", {
                "source_id": source[1], "quotes": [quote], "summary": "", "note": "",
                "assessment": "dated voting disclosure", "reliability": "high", "primary": True,
            })
        return self._final({"answer": outs[-1], "confidence": "low", "leads": [],
                            "open_issues": [], "queries_tried": []})

    def _synthesizer(self, text, outs):
        digest = text.split("## References (cite as [n];", 1)[1]
        statements = []
        for entry in re.split(r"(?m)(?=^\[\d+\] )", digest):
            number = re.match(r"\[(\d+)\]", entry)
            quote = next((q for q in ORIGINALS.values() if q in entry), None)
            if number and quote:
                statements.append(f"{quote.rstrip('.')} [{number[1]}].")
        summary = " ".join(statements)
        if len(statements) > 1:
            summary += " The discrepancy remains unresolved."
        return self._final({"title": "Voting rights", "subject": "Acme Water Ltd", "storyline": "",
                            "overall_risk": "insufficient_information", "executive_summary": summary,
                            "sections": [], "key_risks": [], "timeline": [],
                            "information_gaps": ["The two disclosures were not reconciled with the issuer."],
                            "excluded_notes": ""})


def install_voting_case(services, urls, *, fallback: str = ""):
    services.model_provider.model = VotingCaseModel(urls, fallback)
    requests = []

    async def fetch(url, **options):
        requests.append(url)
        if url in ORIGINALS:
            return replace(await fake_fetch(ABOUT_URL), url=url, final_url=url,
                           title="Voting rights notice", text=ORIGINALS[url], links=[])
        if url == ABOUT_URL:
            return await fake_fetch(url)
        raise FetchError(f"HTTP 404 for {url}: the page does not exist", status=404)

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
    refs = services.store.list_references(cid)
    assert len(refs) == 2
    for ref in refs:   # verbatim excerpts, each cited with its own number
        url = services.store.get_source(cid, ref.source_id).final_url
        assert ref.excerpts[0].text == ORIGINALS[url]
        assert f"{ORIGINALS[url][:-1]} [{ref.n}]" in report.executive_summary
    assert "unresolved" in report.executive_summary
    assert check_cited_figures(services, cid, report) == []    # 55 % and 45 % match their own sources
    print(f"Actual: {report.executive_summary} PASS")


async def test_missing_original_is_found_elsewhere(services):
    print("\nUnavailable original | expected: the agent sees the 404, finds the document under another URL; "
          "the case does not pause")
    reads = install_voting_case(services, [MISSING], fallback=ISSUER)
    model = services.model_provider.model
    orch = Orchestrator(services)
    cid = await orch.start("Investigate Acme Water voting rights.")
    first = await orch.advance(cid)
    assert first.interrupt.kind == "confirm_scope"
    out = await orch.advance(cid, {"action": "confirm"})
    assert out.interrupt.kind == "review_report"      # no extra checkpoint on the way
    assert reads.index(MISSING) < reads.index(ISSUER)
    assert model.fetch_errors and "404" in model.fetch_errors[0]
    ref, = services.store.list_references(cid)
    assert services.store.get_source(cid, ref.source_id).final_url == ISSUER
    report = services.store.latest_report(cid)[1]
    assert f"55% of the voting rights in Acme Water Ltd [{ref.n}]" in report.executive_summary
    print(f"Actual: 404 on {MISSING} → fetched {ISSUER} → review_report; {report.executive_summary} PASS")
