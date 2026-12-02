"""Pydantic models shared by agents, storage and the workflow.

Models used as an agent ``output_type`` deliberately declare **no default
values** so that they stay compatible with strict JSON-schema structured output
on OpenAI-compatible endpoints.

Data model in one paragraph: the clarify agent and the user agree on a :class:`CaseScope`
(subject profile + the questions to answer). The supervisor works on an *investigation board*
(questions with answers, claims = observations / hypotheses / conclusions, reviewer comments,
questions to the user) and delegates research tasks. Research agents read sources and record
:class:`ReferenceRecord` entries – one per cited source, numbered 1, 2, 3 ... per case, holding
the relevant excerpts and a source assessment. Everything downstream cites references as ``[n]``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Level = Literal["high", "medium", "low"]


# --------------------------------------------------------------------------
# Clarify: subject profile + questions agreed with the user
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


class ScopeQuestion(BaseModel):
    id: str = Field(description="Q1, Q2 ...")
    question: str = Field(description="One answerable, bounded question (entity, period, what counts as an answer).")
    why: str = Field(description="Why the answer matters for the user's decision (one sentence).")


class CaseScope(BaseModel):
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
    purpose: str = Field(description="Why the user investigates (stated or agreed), e.g. 'potential supplier'.")
    key_signals: list[str] = Field(description="Notable features or early warning signs seen while scoping "
                                               "(unverified; worth investigating).")
    questions: list[ScopeQuestion] = Field(description="5-8 questions the investigation should answer.")
    is_ambiguous: bool = Field(description="True if the request could refer to several distinct entities.")
    candidates: list[Candidate]
    source_ids: list[str] = Field(description="Library source ids (S#) the profile relies on.")


class ClarifyTurn(BaseModel):
    message: str = Field(description="Reply to the user: what you understood, what you propose, what you "
                                     "need from them. Plain language, a few sentences.")
    questions_for_user: list[str] = Field(description="Clarifying questions for the user (purpose, focus, "
                                                      "which entity); [] when nothing is unclear.")
    scope: CaseScope


# --------------------------------------------------------------------------
# References (the evidence library)
# --------------------------------------------------------------------------
class Excerpt(BaseModel):
    text: str
    kind: Literal["quote", "summary"] = "quote"
    start: int | None = None          # character offsets in the archived text (quotes)
    end: int | None = None
    page: int | None = None           # PDF page, when known
    note: str = ""                    # what the excerpt shows / why it matters
    added_by: str = ""


class Assessment(BaseModel):
    """A research agent's evaluation of a source for the question it worked on."""

    text: str                         # provenance, independence, consistency, timeliness ...
    reliability: str = "medium"       # high | medium | low
    primary: bool | None = None       # first-hand information?
    by: str = ""
    task_id: str = ""


class ReferenceRecord(BaseModel):
    n: int                            # citation number within the case: [n]
    case_id: str
    source_id: str
    excerpts: list[Excerpt] = Field(default_factory=list)
    assessments: list[Assessment] = Field(default_factory=list)
    created_at: str = ""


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
    author: str = ""
    pages: int = 0                    # PDF page count (0 = not a PDF)
    links: int = 0                    # number of extracted hyperlinks
    added_by: str = ""
    flags: str = ""                   # guardrail findings ("injection: override x1, ...")


# --------------------------------------------------------------------------
# Investigation board
# --------------------------------------------------------------------------
class ResearchTask(BaseModel):
    id: str                           # T1, T2 ...
    question: str
    guidance: str = ""
    question_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    follow_up_of: str = ""


class Lead(BaseModel):
    lead: str = Field(description="A new name, event, document, keyword or direction worth investigating.")
    why: str


class ResearchReport(BaseModel):
    """Output of a research agent for one task."""

    answer: str = Field(description="Direct answer to the task question in a few sentences; cite references "
                                    "as [n]. State what the evidence shows and how strong it is.")
    confidence: Level
    leads: list[Lead] = Field(description="Promising directions outside this task (for the supervisor).")
    open_issues: list[str] = Field(description="What remains unclear or could not be found, briefly.")
    queries_tried: list[str]


QuestionStatus = Literal["open", "answered", "partial", "unverifiable", "dropped"]
ClaimKind = Literal["observation", "hypothesis", "conclusion"]
ClaimStatus = Literal["open", "supported", "weakened", "refuted", "unverifiable"]


class QuestionRecord(BaseModel):
    id: str                           # Q#
    question: str
    why: str = ""
    origin: str = "clarify"           # clarify | user | supervisor | reviewer
    status: QuestionStatus = "open"
    answer: str = ""                  # cites [n]
    confidence: str = ""
    missing: str = ""                 # unverifiable: what is missing and how it could be obtained
    updated_by: str = ""


class ClaimRecord(BaseModel):
    id: str                           # C#
    kind: ClaimKind
    statement: str
    reasoning: str = ""               # how the evidence leads to the statement
    support: list[int] = Field(default_factory=list)   # reference numbers
    counter: list[int] = Field(default_factory=list)
    status: ClaimStatus = "open"
    confidence: str = "medium"
    impact: str = "medium"            # decision impact: high | medium | low
    question_ids: list[str] = Field(default_factory=list)
    created_by: str = ""


class ReviewRecord(BaseModel):
    id: str                           # V#
    round: int = 0
    target: str = ""                  # C# / Q# / '' (the investigation as a whole)
    kind: str = "reasoning"           # reasoning | alternative | missing | evidence
    comment: str = ""
    suggestion: str = ""
    blocking: bool = False
    status: Literal["open", "addressed", "dismissed"] = "open"
    response: str = ""


class UserQuestionRecord(BaseModel):
    """A non-blocking question to the user: work continues on the default assumption."""

    id: str                           # U#
    question: str
    default_assumption: str = ""
    answer: str = ""
    status: Literal["open", "answered", "withdrawn"] = "open"
    asked_by: str = ""
    seen: bool = False                # the supervisor has received the answer
    created_at: str = ""
    answered_at: str = ""


class SupervisorTurn(BaseModel):
    summary: str = Field(description="What you did and decided this round (1-3 sentences, shown to the user).")
    plan: str = Field(description="Your current investigation plan and priorities, carried to your next round.")
    next: Literal["wait", "review", "finish"] = Field(
        description="wait = let running research finish; review = ask the reviewer now; finish = ready to "
                    "write the report.")


class ReviewItem(BaseModel):
    target: str = Field(description="C# / Q# the comment is about, or '' for the investigation as a whole.")
    kind: Literal["reasoning", "alternative", "missing", "evidence"]
    comment: str
    suggestion: str = Field(description="Concrete check, search or reframing that would settle the point.")
    blocking: bool = Field(description="True only if this could change the overall judgement.")


class ReviewerTurn(BaseModel):
    progress_note: str = Field(description="Plain-language progress update for the user (2-5 sentences): what "
                                           "is known so far, what is being checked, what comes next.")
    items: list[ReviewItem]
    resolved_reviews: list[str] = Field(description="V# of earlier comments that are now adequately addressed.")
    ready: bool = Field(description="True if the investigation is sufficient to write the report.")


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
Severity = Literal["high", "medium", "low", "unverified"]


class KeyRisk(BaseModel):
    title: str
    severity: Severity = Field(description="Impact if true; 'unverified' when a potentially material concern "
                                           "could not be confirmed or ruled out.")
    description: str = Field(description="What the risk is and why it matters, citing references as [n]. For "
                                          "unverified: what is missing and how it could be checked.")
    refs: list[int] = Field(description="Reference numbers supporting the risk.")


class ReportSection(BaseModel):
    heading: str
    icon: str = Field(description="Lucide icon name for the section heading (e.g. 'scale', 'landmark'), or ''.")
    body: str = Field(description="Markdown paragraphs; cite references as [n].")


class TimelineEntry(BaseModel):
    date: str
    event: str
    refs: list[int]


class FinalReport(BaseModel):
    storyline: str = Field(description="Internal outline written first: the core judgement, the 3-5 supporting "
                                       "arguments and what the reader must take away. Not printed.")
    title: str
    subject: str
    overall_risk: Literal["high", "elevated", "moderate", "low", "insufficient_information"]
    executive_summary: str
    key_risks: list[KeyRisk]
    sections: list[ReportSection]
    timeline: list[TimelineEntry]
    information_gaps: list[str] = Field(description="Only material questions that could not be verified: what "
                                                    "is missing, why, and how it could be obtained.")
    excluded_notes: str = Field(description="Low-relevance material intentionally left out, briefly.")

    @field_validator("title")
    @classmethod
    def _tidy_title(cls, v: str) -> str:
        return tidy_title(v)


class ReportCompletion(BaseModel):
    """The missing end of a report draft that was cut off (output limit)."""

    last_section_ending: str = Field(description="Text that completes the last section exactly where it stops: "
                                                 "continue mid-sentence if needed, finish its argument briefly. "
                                                 "'' if the section is complete.")
    timeline: list[TimelineEntry]
    information_gaps: list[str] = Field(description="Material questions that could not be verified: what is "
                                                    "missing, why, and how it could be obtained.")
    excluded_notes: str = Field(description="Low-relevance material intentionally left out, briefly.")


def tidy_title(text: str) -> str:
    """Collapse whitespace and drop a stray unbalanced double quote at either end (a common model slip)."""
    text = " ".join(text.split())
    for opening, closing in (('"', '"'), ("\u201c", "\u201d")):
        balanced = (text.count(opening) % 2 == 0) if opening == closing else text.count(opening) == text.count(closing)
        if not balanced:
            text = text.strip(opening + closing).strip()
    return text


# --------------------------------------------------------------------------
# Light revision (editor)
# --------------------------------------------------------------------------
class BlockEdit(BaseModel):
    """One local change addressed to an annotatable report block."""

    block: str = Field(description="Block id from the report listing: cover.title, exec.pN, sK.pN, risk.N, "
                                   "tl.N, gap.N or fig.G#.")
    op: Literal["replace", "delete", "insert_after"]
    text: str = Field(description="New Markdown text for replace / insert_after: the paragraph, list item or "
                                  "table (header row, delimiter row, one row per line), the risk description, "
                                  "timeline event, gap or figure caption. '' for delete, or to keep a risk / "
                                  "timeline text unchanged.")
    title: str = Field(description="risk.N only: new risk title; '' = keep. Required when inserting a risk.")
    severity: Literal["", "high", "medium", "low", "unverified"] = Field(description="risk.N only; '' = keep.")
    date: str = Field(description="tl.N only: event date; '' = keep.")
    refs: list[int] = Field(description="risk.N / tl.N only: the complete list of supporting reference numbers "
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
# Figures
# --------------------------------------------------------------------------
FigureKind = Literal["timeline", "metric_chart", "ownership_structure", "evidence_screenshot", "reference_image"]


class FigureRequest(BaseModel):
    kind: FigureKind
    purpose: str = Field(description="What the reader should learn from the figure, including the data to show.")
    section_heading: str = Field(description="Report section heading where it belongs.")
    refs: list[int] = Field(description="Reference numbers holding the data.")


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


class FigureRecord(BaseModel):
    id: str
    case_id: str
    kind: str
    title: str
    caption: str = ""
    alt_text: str = ""
    spec: dict = Field(default_factory=dict)
    refs: list[int] = Field(default_factory=list)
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


# --------------------------------------------------------------------------
# Reviewer annotations on the report
# --------------------------------------------------------------------------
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


# --------------------------------------------------------------------------
# Memory: lessons and preferences learned across runs (see diligence.memory)
# --------------------------------------------------------------------------
MEMORY_ROLES = ("clarify", "supervisor", "researcher", "reviewer", "synthesizer", "editor", "illustrator",
                "copilot")
LessonKind = Literal["preference", "lesson"]
LessonScope = Literal["case", "global"]


class LessonEvidence(BaseModel):
    case_id: str = ""
    by: str = ""                      # agent label that noted it, "user" or "curator"
    note: str = ""                    # why / what happened
    quote: str = ""                   # the user's own words, when the lesson comes from them
    at: str = ""


class LessonProposal(BaseModel):
    """A change that waits for the user's approval (inferred changes to global memory)."""

    action: Literal["promote", "update", "retire"]
    text: str = ""
    when: str = ""
    roles: list[str] = Field(default_factory=list)
    kind: str = ""
    reason: str = ""
    created_at: str = ""


class LessonRecord(BaseModel):
    """One learned preference or lesson (L#), injected into the prompts of its roles.

    ``scope="case"`` applies only to ``case_id``; ``scope="global"`` to every investigation.
    """

    id: str
    kind: LessonKind = "lesson"
    scope: LessonScope = "case"
    case_id: str | None = None
    roles: list[str] = Field(default_factory=list)
    text: str
    when: str = ""                    # applicability condition ("" = always)
    why: str = ""
    # A worked example (few-shot): the text before and after the change the lesson asks for.
    example_before: str = ""
    example_after: str = ""
    origin: Literal["user", "inferred"] = "inferred"
    status: Literal["proposed", "active", "rejected", "retired"] = "active"
    evidence: list[LessonEvidence] = Field(default_factory=list)
    proposal: LessonProposal | None = None
    uses: int = 0
    last_used: str = ""
    created_at: str = ""
    updated_at: str = ""


class LessonNote(BaseModel):
    """A nomination: something a working agent (or the case assistant) thinks should be learned."""

    id: int = 0
    case_id: str = ""
    by: str = ""                      # agent label (researcher:T3, editor, copilot ...)
    kind: LessonKind = "lesson"
    text: str
    why: str = ""
    roles: list[str] = Field(default_factory=list)
    applies_to: Literal["this_case", "any_case"] = "this_case"
    user_quote: str = ""
    user_context: str = ""            # the user's message the case assistant was answering (for verification)
    example_before: str = ""          # optional worked example: text before the change ...
    example_after: str = ""           # ... and after it (e.g. the user's rewrite of a paragraph)
    status: Literal["pending", "done", "failed"] = "pending"
    outcome: str = ""                 # what the curator did with it
    lesson_id: str = ""
    created_at: str = ""


class CuratorDecision(BaseModel):
    notes: list[int] = Field(description="Ids of the nominations this decision handles.")
    action: Literal["add", "update", "merge", "retire", "skip"] = Field(
        description="add a new lesson; update an existing one (target); merge others (merge_from) into "
                    "target; retire target; skip = do not learn this.")
    target: str = Field(default="", description="L# of the existing lesson for update / merge / retire.")
    merge_from: list[str] = Field(default_factory=list, description="merge: L# ids folded into target.")
    kind: LessonKind = "lesson"
    scope: LessonScope = Field(default="case", description="case = only this investigation; global = any "
                                                           "investigation (passes the swap-the-subject test).")
    roles: list[str] = Field(default_factory=list, description=f"Roles that should follow it: {', '.join(MEMORY_ROLES)}.")
    text: str = Field(default="", description="One imperative sentence for the agents (English).")
    when: str = Field(default="", description="When it applies ('' = always).")
    why: str = Field(default="", description="Short rationale the user can read.")
    user_quote: str = Field(default="", description="The user's own words, verbatim, when the user asked for it.")
    explicit: bool = Field(default=False, description="True only when the user explicitly asked for this to apply "
                                                       "in general / from now on.")
    reason: str = Field(default="", description="Why you decided this (shown in the activity log).")


class CuratorTurn(BaseModel):
    decisions: list[CuratorDecision]
    summary: str = ""
