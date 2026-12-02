"""Report writer (synthesizer): turns the investigation board and the references into a
decision-oriented report with a clear storyline. The illustrator runs as its sub-agent through
the ``make_figures`` tool; figures are placed again once the final headings exist.
"""

from __future__ import annotations

from agents import Agent, RunContextWrapper, function_tool

from .. import references as R
from ..llm import model_settings
from ..report.citations import clean_citations
from ..schemas import CaseScope, FigureRequest, FinalReport, ReportCompletion, ReportSection
from .board import claims_block, questions_block, reviews_block, scope_digest
from .context import AgentContext
from .memory_tools import note_lesson
from .illustrator import place_figures, run_illustration
from .examples import examples_for
from .prompts import SYNTHESIZER, build_instructions
from .runner import run_agent
from .tools import ask_library, find_in_source, read_pdf_pages, read_reference, read_source, search_references


@function_tool
async def make_figures(ctx: RunContextWrapper[AgentContext], requests: list[FigureRequest], headings: list[str],
                       title: str) -> str:
    """Have the illustrator produce the report's figures (call once, before returning the report).

    Args:
        requests: 0-5 figure requests (kind, purpose incl. the data to show, section heading, references).
        headings: The section headings your report will have, in order.
        title: The report title.
    """
    c = ctx.context
    if c.scratch.get("figures_done"):
        return "Figures were already produced for this version:\n" + c.scratch["figures_done"]
    scope: CaseScope | None = c.scratch.get("scope")
    stub = FinalReport(
        storyline="", title=title, subject=scope.subject_name if scope else "", overall_risk="insufficient_information",
        executive_summary="", key_risks=[], timeline=[], information_gaps=[], excluded_notes="",
        sections=[ReportSection(heading=h.strip(), icon="", body="") for h in headings if h.strip()],
    )
    c.emit("stage", f"illustrator: {len(requests)} figure request(s)")
    result = await run_illustration(c.services, c.case_id, c.report_version, stub, scope, requests=list(requests))
    figs = result["figures"]
    lines = [f"- {f.id} [{f.kind}] '{f.title}' → {f.section}: {f.caption}" for f in figs]
    summary = "\n".join(lines) or "(no figure could be produced; the report is fine without)"
    c.scratch["figures_done"] = summary
    return f"{len(figs)} figure(s) selected; they are placed automatically:\n{summary}"


# After a budget stop the writer works from the evidence already gathered: a few turns to check
# passages, not another round of reading.
BUDGET_STOP_TURNS = 6
_SENTENCE_END = (".", "!", "?", ")", "]", "|", "*", '"', "'", "\u201d", "\u2019", ":", "`")

COMPLETER = """You complete a due-diligence report draft that was cut off by the output limit.
You get the evidence digest and the end of the draft. Return only the missing end:
- last_section_ending: the text that continues the last section exactly where it stops (mid-sentence if
  needed) and finishes its argument in a few sentences; '' if the section is already complete;
- timeline, information_gaps and excluded_notes for the whole report.
Cite references as [n] with the numbers from the digest only. Write in {language}. Do not repeat the draft."""


def is_cut_off(report: FinalReport) -> bool:
    """A draft that stops mid-sentence, or lacks every closing part, was cut off by the output limit."""
    last = (report.sections[-1].body if report.sections else report.executive_summary).rstrip()
    closing = report.timeline or report.information_gaps or report.excluded_notes.strip()
    return (bool(last) and not last.endswith(_SENTENCE_END)) or (bool(report.sections) and not closing)


async def complete_report(services, case_id: str, ctx: AgentContext, report: FinalReport, scope: CaseScope | None,
                          language: str) -> None:
    """Ask the writer's model for the missing end of a cut-off draft and merge it in place."""
    agent = Agent[AgentContext](
        name="report_completer", instructions=COMPLETER.format(language=language),
        model=services.settings.llm.model_for("synthesizer"), model_settings=model_settings(services.settings, "synthesizer"),
        output_type=ReportCompletion,
    )
    last = report.sections[-1] if report.sections else None
    draft = [f"Title: {report.title}", "Section headings: " + "; ".join(s.heading for s in report.sections)]
    if last is not None:
        draft.append(f"## {last.heading} (last section, its final part)\n…{last.body[-3000:]}")
    text = (synth_input(services, case_id, scope, "", None).rsplit("Write the report.", 1)[0]
            + "## The draft (cut off)\n" + "\n\n".join(draft) + "\n\nReturn the missing end.")
    done: ReportCompletion = await run_agent(ctx, agent, text, max_turns=2)
    if last is not None and done.last_section_ending.strip():
        ending = done.last_section_ending.strip()
        glue = "" if last.body.endswith((" ", "\n")) else ("\n\n" if last.body.rstrip().endswith(_SENTENCE_END) else " ")
        last.body = last.body + glue + ending
    report.timeline = report.timeline or done.timeline
    report.information_gaps = report.information_gaps or done.information_gaps
    report.excluded_notes = report.excluded_notes or done.excluded_notes


SYNTH_TOOLS = [search_references, read_reference, read_source, find_in_source, ask_library, read_pdf_pages,
               make_figures, note_lesson]


def build_synthesizer_agent(settings, language: str = "English") -> Agent[AgentContext]:
    from ..report.icons import SUGGESTED

    return Agent[AgentContext](
        name="report_writer",
        instructions=build_instructions(SYNTHESIZER, extra=examples_for("synthesizer", settings), language=language,
                                        icons=", ".join(SUGGESTED)),
        model=settings.llm.model_for("synthesizer"),
        model_settings=model_settings(settings, "synthesizer"),
        tools=list(SYNTH_TOOLS),
        output_type=FinalReport,
    )


def synth_input(services, case_id: str, scope: CaseScope | None, instructions: str,
                previous: FinalReport | None) -> str:
    store = services.store
    parts = []
    if scope is not None:
        parts.append("## Subject and purpose\n" + scope_digest(scope))
    parts.append("## Agreed questions and answers\n" + questions_block(store.list_items(case_id, "question"),
                                                                      answer_chars=1500))
    claims = store.list_items(case_id, "claim")
    live = [c for c in claims if c.status != "refuted"]
    parts.append("## Claims (conclusions, tested hypotheses, observations)\n" + claims_block(live, reasoning_chars=900))
    refuted = [c for c in claims if c.status == "refuted"]
    if refuted:
        parts.append("## Refuted hypotheses (do not present them as findings; mention only if the reader would "
                     "otherwise assume them)\n" + claims_block(refuted, reasoning_chars=300))
    caveats = store.list_items(case_id, "review", statuses=["open"])
    if caveats:
        parts.append("## Reviewer caveats still open (state them as limitations where material)\n"
                     + reviews_block(caveats))
    refs = store.list_references(case_id)
    kw = dict(excerpt_chars=320, max_excerpts=3, assessment_chars=260) if len(refs) <= 60 else \
        dict(excerpt_chars=200, max_excerpts=1, assessment_chars=160)
    parts.append(f"## References (cite as [n]; {len(refs)} in total)\n" + R.digest(services, case_id, **kw))
    stopped = store.get_meta(case_id).get("stopped_by")
    if stopped and previous is None:
        who = "the user asked to wrap up" if stopped == "user" else "the case's token budget was used up"
        parts.append(f"## Note\nThe investigation was stopped early ({who}). Report what the evidence shows and list "
                     "the questions left unverified because of the early stop in information_gaps.")
    if previous is not None:
        parts.append("## Previous report version\n" + previous.model_dump_json(indent=1))
    if instructions:
        parts.append("## Revision instructions from the reviewer (authoritative)\n" + instructions)
    parts.append("Write the report.")
    return "\n\n".join(parts)


async def run_synthesis(services, case_id: str, version: int, *, instructions: str = "",
                        previous: FinalReport | None = None, language: str = "English") -> FinalReport:
    """Write report ``version`` (figures are created for that version through make_figures)."""
    store = services.store
    scope_row = store.latest_scope(case_id)
    scope = scope_row[1] if scope_row else None
    ctx = AgentContext.for_role(services, case_id, role="synthesizer", stage="synthesizing")
    ctx.report_version = version
    ctx.scratch["scope"] = scope
    store.delete_figures(case_id, version)
    agent = build_synthesizer_agent(services.settings, language)
    max_turns = services.workflow_for(case_id).synthesizer_max_turns
    if store.get_meta(case_id).get("stopped_by") == "budget" and max_turns > BUDGET_STOP_TURNS:
        max_turns = BUDGET_STOP_TURNS
        ctx.emit("stage", f"token budget used up: the report is written from the gathered evidence "
                          f"(at most {max_turns} writer turns)")
    report: FinalReport = await run_agent(
        ctx, agent, synth_input(services, case_id, scope, instructions, previous), max_turns=max_turns,
    )
    if is_cut_off(report):
        ctx.emit("warning", "the report draft was cut off (output limit); completing its missing end")
        await complete_report(services, case_id, ctx, report, scope, language)
    removed = clean_citations(report, store.reference_numbers(case_id))
    from ..report.icons import resolve

    for s in report.sections:
        s.icon = resolve(s.icon, s.heading)
    if removed:
        ctx.emit("warning", f"removed {removed} citation(s) to unknown reference numbers")
    if store.list_figures(case_id, report_version=version, statuses=["selected"]):
        place_figures(services, case_id, version, report)
    else:  # the writer made no figures: standard figures with default placement
        await run_illustration(services, case_id, version, report, scope)
    return report
