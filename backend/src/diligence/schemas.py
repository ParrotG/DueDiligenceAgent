"""Pydantic models shared by agents, storage and the workflow.

Models used as an agent ``output_type`` deliberately declare **no default
values** so that they stay compatible with strict JSON-schema structured output
on OpenAI-compatible endpoints.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["high", "medium", "low"]


# --------------------------------------------------------------------------
# Stage 1: Intake (intent classification / routing)
# --------------------------------------------------------------------------
class IntakeDecision(BaseModel):
    """Router output: what the user wants and whether we can serve it."""

    intent: Literal["new_investigation", "follow_up_question", "out_of_scope"] = Field(
        description="new_investigation: due diligence on a named organisation; "
        "follow_up_question: a question about an existing report; out_of_scope: anything else."
    )
    subject: str = Field(description="Name of the organisation to investigate as written by the user, or ''.")
    purpose: str = Field(description="Why the user wants the investigation (stated or reasonably implied), or ''.")
    focus_areas: list[str] = Field(description="Specific aspects the user asked to focus on.")
    reply: str = Field(description="Short reply to the user when intent is not new_investigation, else ''.")


# --------------------------------------------------------------------------
# Stage 2: Research brief
# --------------------------------------------------------------------------
class Identifier(BaseModel):
    scheme: str = Field(description="e.g. ticker, LEI, SEC CIK, company registration number, ISIN")
    value: str


class Alias(BaseModel):
    name: str
    kind: Literal[
        "former_name", "brand", "ticker", "abbreviation", "local_language", "codename", "other"
    ]
    note: str


class RelatedEntity(BaseModel):
    name: str
    relation: Literal[
        "parent", "subsidiary", "major_shareholder", "key_executive", "founder",
        "board_member", "affiliate", "other",
    ]
    detail: str


class Milestone(BaseModel):
    date: str = Field(description="ISO date, year-month or year; '' if unknown")
    event: str


class Candidate(BaseModel):
    """A possible match when the subject name is ambiguous."""

    name: str
    description: str
    distinguishing_facts: str


class ResearchBrief(BaseModel):
    subject_name: str = Field(description="Canonical (legal) name of the subject.")
    entity_type: str = Field(description="e.g. listed company, private company, SOE, fund")
    summary: str = Field(description="3-6 sentence overview of the subject.")
    jurisdiction: str
    headquarters: str
    website: str
    industry: str
    identifiers: list[Identifier]
    aliases: list[Alias]
    related_entities: list[RelatedEntity]
    history: list[Milestone]
    key_features: list[str] = Field(description="Salient characteristics relevant to due diligence.")
    initial_red_flags: list[str] = Field(description="Potential issues noticed during scoping (unverified).")
    investigation_purpose: str
    focus_areas: list[str]
    proposed_topics: list[str] = Field(description="Topics worth deeper research in the next stage.")
    search_terms: list[str] = Field(
        description="Expanded search keywords: aliases, local-language names, tickers, key people."
    )
    is_ambiguous: bool = Field(description="True if the request could refer to several distinct entities.")
    candidates: list[Candidate]
    clarifying_questions: list[str]
    source_ids: list[str] = Field(description="Library source ids (S#) the brief relies on.")


# --------------------------------------------------------------------------
# Stage 3: Research plan
# --------------------------------------------------------------------------
class ResearchTask(BaseModel):
    id: str = Field(description="Short id such as T1, T2 ...")
    title: str
    dimension: str
    question: str = Field(description="The precise sub-question the worker must answer.")
    rationale: str
    seed_queries: list[str]
    success_criteria: str
    priority: Level


class ResearchPlan(BaseModel):
    objective: str
    tasks: list[ResearchTask]
    out_of_scope: list[str]


# --------------------------------------------------------------------------
# Stage 4: Worker (researcher <-> critic)
# --------------------------------------------------------------------------
class DraftFinding(BaseModel):
    statement: str = Field(description="One self-contained factual statement.")
    kind: Literal["fact", "allegation", "assessment"]
    significance: Level
    risk_flag: bool = Field(description="True if this finding indicates a due-diligence risk.")
    confidence: Level
    evidence_ids: list[str] = Field(description="Evidence ids (E#) returned by record_evidence.")


class SubReportDraft(BaseModel):
    task_id: str
    answer_summary: str = Field(description="Direct answer to the task question in 2-5 sentences.")
    findings: list[DraftFinding]
    gaps: list[str] = Field(description="What could not be established.")
    queries_tried: list[str]


class CriticReview(BaseModel):
    resolved: bool = Field(description="True if the sub-question is adequately answered.")
    coverage_score: int = Field(description="0-10: how completely the question is answered.")
    evidence_quality: Literal["strong", "adequate", "weak"]
    issues: list[str]
    weak_findings: list[int] = Field(description="0-based indexes of findings with weak/irrelevant evidence.")
    follow_up_instructions: str
    suggested_queries: list[str]


class SubReport(BaseModel):
    """Persisted result of one research task."""

    task_id: str
    answer_summary: str
    finding_ids: list[str]
    gaps: list[str]
    queries_tried: list[str]
    resolved: bool
    coverage_score: int
    evidence_quality: str
    rounds: int
    critic_issues: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Stage 5a: Verification
# --------------------------------------------------------------------------
class FindingVerdict(BaseModel):
    finding_id: str
    verdict: Literal["supported", "partial", "unsupported", "contradicted"]
    confidence: Level
    note: str
    additional_evidence_ids: list[str]


class VerificationBatch(BaseModel):
    verdicts: list[FindingVerdict]


# --------------------------------------------------------------------------
# Stage 5b: Synthesis
# --------------------------------------------------------------------------
class KeyRisk(BaseModel):
    title: str
    severity: Level
    description: str = Field(description="Explanation citing findings as [F#].")
    finding_ids: list[str]


class ReportSection(BaseModel):
    heading: str
    icon: str = Field(description="Lucide icon name for the section heading (e.g. 'scale', 'landmark'), or ''.")
    body: str = Field(description="Markdown paragraphs; every factual sentence cites findings as [F#].")


FigureKind = Literal[
    "timeline", "risk_overview", "metric_chart", "ownership_structure",
    "evidence_screenshot", "reference_image", "custom",
]


class FigureRequest(BaseModel):
    """A figure the report editor would like the illustrator to produce."""

    kind: FigureKind
    purpose: str = Field(description="What the reader should learn from the figure.")
    section_heading: str = Field(description="Heading of the report section where it belongs.")
    data_refs: list[str] = Field(description="Ids the figure is based on: D# datapoints, F# findings or E# evidence.")


class TimelineEntry(BaseModel):
    date: str
    event: str
    finding_ids: list[str]


class FinalReport(BaseModel):
    title: str
    subject: str
    overall_risk: Literal["high", "elevated", "moderate", "low", "insufficient_information"]
    executive_summary: str
    key_risks: list[KeyRisk]
    sections: list[ReportSection]
    timeline: list[TimelineEntry]
    information_gaps: list[str]
    excluded_notes: str = Field(description="Low-relevance material intentionally left out, briefly.")
    figure_plan: list[FigureRequest] = Field(
        description="0-6 figures that would help the reader (only where data exists)."
    )


# --------------------------------------------------------------------------
# Stage 5b': light revision (editor)
# --------------------------------------------------------------------------
class BlockEdit(BaseModel):
    """One local change addressed to an annotatable report block."""

    block: str = Field(description="Block id from the report listing: cover.title, exec.pN, sK.pN, risk.N, "
                                   "tl.N, gap.N or fig.G#.")
    op: Literal["replace", "delete", "insert_after"]
    text: str = Field(description="New Markdown text for replace / insert_after: the paragraph or list item, "
                                  "the risk description, timeline event, gap or figure caption. '' for delete, "
                                  "or to keep a risk / timeline text unchanged.")
    title: str = Field(description="risk.N only: new risk title; '' = keep. Required when inserting a risk.")
    severity: Literal["", "high", "medium", "low"] = Field(description="risk.N only; '' = keep.")
    date: str = Field(description="tl.N only: event date; '' = keep.")
    finding_ids: list[str] = Field(description="risk.N / tl.N only: the complete list of supporting F# ids "
                                               "after the edit; [] = keep the current list.")
    annotation_ids: list[str] = Field(description="N# annotations this edit addresses.")


class UnresolvedNote(BaseModel):
    annotation_id: str
    reason: str = Field(description="Why it cannot be handled by a local edit (e.g. needs new research).")


class ReportEditPlan(BaseModel):
    route: Literal["edit", "rewrite"] = Field(
        description="edit = local block edits are enough; rewrite = the change affects the report as a "
                    "whole and needs the synthesizer.")
    reason: str = Field(description="One sentence explaining the route.")
    edits: list[BlockEdit] = Field(description="The edits (route=edit); [] for rewrite.")
    unresolved: list[UnresolvedNote]
    summary: str = Field(description="Short change log for the reviewer.")


# --------------------------------------------------------------------------
# Stage 5c: Illustration
# --------------------------------------------------------------------------
class FigurePlacement(BaseModel):
    figure_id: str = Field(description="G# id of a figure created in this case.")
    section_heading: str = Field(
        description="Report section heading to place it under, or one of: executive_summary, "
        "key_risks, timeline, appendix."
    )
    caption: str = Field(description="One-sentence caption stating what the figure shows.")
    alt_text: str = Field(description="Accessible description of the figure content for screen readers.")


class FigureSelection(BaseModel):
    figures: list[FigurePlacement] = Field(description="Figures to include, in reading order.")
    notes: str = Field(description="Short notes on review outcomes and figures left out.")


# --------------------------------------------------------------------------
# Storage-side records
# --------------------------------------------------------------------------
class SourceRecord(BaseModel):
    id: str
    case_id: str
    url: str
    final_url: str
    title: str
    site: str
    published: str | None
    fetched_at: str
    method: str
    content_hash: str
    tier: str
    path: str
    chars: int
    added_by: str = ""


class EvidenceRecord(BaseModel):
    id: str
    case_id: str
    source_id: str
    quote: str
    char_start: int | None
    char_end: int | None
    note: str = ""
    task_id: str | None = None
    created_by: str = ""


class DatapointRecord(BaseModel):
    """A quantitative fact (metric value for a period) backed by one evidence quote."""

    id: str
    case_id: str
    metric: str
    value: float
    unit: str
    period: str
    entity: str
    evidence_id: str
    note: str = ""
    task_id: str | None = None
    created_by: str = ""


class FigureRecord(BaseModel):
    id: str
    case_id: str
    kind: str
    title: str
    caption: str = ""
    alt_text: str = ""
    spec: dict = Field(default_factory=dict)
    finding_ids: list[str] = Field(default_factory=list)
    datapoint_ids: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    asset_id: str = ""
    path: str = ""                 # relative to the case directory
    width: int = 0
    height: int = 0
    status: str = "draft"          # draft | selected | rejected
    order: int = 0                 # reading order among selected figures
    section: str = ""
    review: str = ""
    report_version: int = 0
    origin: str = "generated"      # generated | sandbox | external
    created_by: str = ""


class AssetRecord(BaseModel):
    """An external or captured image with provenance and licence information."""

    id: str
    case_id: str
    kind: str                      # photo | logo | screenshot | image
    url: str
    page_url: str
    title: str
    license: str
    license_url: str = ""
    author: str = ""
    attribution: str = ""
    path: str = ""
    mime: str = ""
    width: int = 0
    height: int = 0
    sha256: str = ""
    status: str = "candidate"      # candidate | approved | rejected
    review: str = ""
    source_id: str = ""


class FindingRecord(BaseModel):
    id: str
    case_id: str
    task_id: str
    statement: str
    kind: str
    significance: str
    risk_flag: bool
    confidence: str
    evidence_ids: list[str]
    status: str
    verifier_note: str = ""


AnnotationKind = Literal["factual_error", "wording", "missing", "remove", "figure", "question", "other"]


class AnnotationRecord(BaseModel):
    """A reviewer comment anchored to a block of the report (N#).

    The anchor follows the W3C Web Annotation model: ``block`` is the ``data-block`` id of the
    report HTML (``s2.p3``, ``risk.1``, ``fig.G4`` ...) and ``quote``/``prefix``/``suffix`` form
    a TextQuoteSelector used to re-anchor the comment on later versions.
    """

    id: str
    case_id: str
    report_version: int
    block: str
    section: str = ""              # heading of the section the block belongs to
    quote: str = ""                # selected text ("" = whole block)
    prefix: str = ""
    suffix: str = ""
    kind: AnnotationKind = "other"
    comment: str
    status: Literal["open", "submitted", "resolved", "orphaned"] = "open"
    submitted_in: int | None = None    # report version whose revision request carried it
    created_at: str = ""
    updated_at: str = ""
