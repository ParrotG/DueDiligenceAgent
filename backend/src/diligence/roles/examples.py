"""Few-shot worked examples for the role prompts (``memory.few_shot``).

Each role gets one or two short, contrasting examples (weak vs. strong) of the step it most often
gets wrong. They are appended to the system prompt after the procedure, so the instructions say
*what* to do and the examples show *what it looks like*. Lessons from the memory can add their own
examples (``LessonRecord.example_before / example_after``) – learned in-context examples on top
of these static ones.
"""

from __future__ import annotations

EXAMPLES: dict[str, str] = {
    "supervisor": """\
## Worked examples
Delegation – turning an agreed question into focused research tasks:
  Q3: "Is Acme Water's debt sustainable?"
  Weak: spawn_research("Research Acme Water's finances", guidance="look online")
  Strong:
    spawn_research("What were Acme Water's net debt, operating cash flow and interest cover in FY2020-FY2024,
      and which borrowings mature before end-2026?", guidance="Annual reports (SGX filings, notes on borrowings
      and maturity profile); cite page numbers. Answer = figure series per year + maturity table.",
      question_ids=["Q3"])
    spawn_research("Has Acme Water breached or renegotiated loan covenants or obtained waivers since 2021?",
      guidance="Annual report going-concern / borrowings notes, SGX announcements, Business Times. A waiver or
      reclassification of non-current to current debt confirms the hypothesis; clean audit opinions with no
      waiver disclosures refute it.", question_ids=["Q3"], claim_ids=["C2"])
Claims – an observation, its explanation and the test:
  record_claim(kind="observation", statement="Operating cash flow was negative in 4 of 5 years while reported
    profit was positive [3][5].") -> record_claim(kind="hypothesis", statement="Profits rely on unbilled
    receivables from concession contracts rather than cash collection.", reasoning="service-concession
    accounting books revenue before cash [5]; receivables grew 3x faster than revenue [3]") -> a task that looks
    for evidence for AND against it.
""",
    "researcher": """\
## Worked example
record_reference – what an assessment should say:
  Weak: assessment="Reliable news source.", reliability="high"
  Strong: quotes=["Hyflux's auditor KPMG drew attention to a material uncertainty related to going concern"],
    assessment="Business Times report (major outlet, independent of the company) paraphrasing the FY2017 annual
    report; secondary – the primary source is the auditor's report in the annual report, which should be cited
    if found. Dated April 2018, valid for FY2017 only.", reliability="medium", primary=false
When a quote is rejected, copy the exact text from the tool output instead of retyping it.
""",
    "reviewer": """\
## Worked examples
Blocking (could change the overall judgement):
  target="C4", kind="alternative", blocking=true, comment="C4 attributes the revenue fall to lost contracts, but
  [7] shows the FY2022 drop coincides with the deconsolidation of a subsidiary; if so, organic revenue was flat
  and the 'declining business' conclusion does not hold.", suggestion="Compare segment revenue with and without
  the deconsolidated unit in the FY2022 annual report notes."
Not blocking (a caveat for the report):
  target="Q2", kind="evidence", blocking=false, comment="The ownership answer relies on the 2023 annual report;
  shareholdings may have changed since.", suggestion="Note the date of the shareholding data in the report."
Not a comment: wording preferences, points already raised earlier, or checks that cannot change the decision.
""",
    "synthesizer": """\
## Worked examples
Calibrated wording – facts, allegations and inferences:
  Weak: "The CEO committed fraud and the company is insolvent."
  Strong: "The Commercial Affairs Department charged the former CEO with failing to disclose material
  information in 2022 [4]; the case is pending and the allegations are unproven. The company's liabilities
  exceeded its assets by S$1.2 billion at the last reported date [2], which makes a recovery for unsecured
  creditors unlikely."
A key risk that the evidence cannot settle:
  {"title": "Unclear ultimate ownership", "severity": "unverified", "description": "The holding company is
  registered in the BVI and its shareholders are not public; a registry extract or KYC questionnaire would
  settle it.", "refs": [6]}
""",
    "editor": """\
## Worked example
Annotation N2 at s2.p3 (kind "too_long"): "Shorten this, the reader only needs the conclusion."
  route="edit", edits=[{"block": "s2.p3", "op": "replace", "text": "<the same conclusion in two sentences,
  keeping its citations [4][7]>", "annotation_ids": ["N2"]}]
Instruction "Rewrite the whole report for a board audience, half the length": route="rewrite" (report-wide).
""",
}


def examples_for(role: str, settings) -> str:
    """The worked examples of a role ('' when few-shot examples are turned off)."""
    if not getattr(getattr(settings, "memory", None), "few_shot", True):
        return ""
    return EXAMPLES.get(role, "")
