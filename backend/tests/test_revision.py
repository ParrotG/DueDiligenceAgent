"""Light revisions (block edits), transient-error resume, partial task results, live token usage."""

from __future__ import annotations

import json

import httpx
import openai
import pytest
from agents import Agent
from agents.items import ModelResponse
from agents.models.interface import Model, ModelProvider
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence.report.blocks import (apply_edits, lint_report, markdown_units, parse_markdown, render_markdown,
                                     report_listing)
from diligence.roles.context import AgentContext
from diligence.roles.runner import run_agent
from diligence.roles.tools import RESEARCH_TOOLS
from diligence.schemas import BlockEdit, FigureRecord, FinalReport, KeyRisk, ReportSection, TimelineEntry

from .fakes import stream_from_response


def _report() -> FinalReport:
    return FinalReport(
        storyline="", title="DD: Acme", subject="Acme", overall_risk="elevated",
        executive_summary="First para [1].\n\n- item one\n- item two [2]\n\nLast para.",
        key_risks=[KeyRisk(title="Low risk", severity="low", description="minor [1]", refs=[1]),
                   KeyRisk(title="High risk", severity="high", description="major", refs=[])],
        sections=[ReportSection(heading="Legal", icon="gavel", body="### Litigation\nSuit filed [2].\n\nOther.")],
        timeline=[TimelineEntry(date="2020", event="Founded", refs=[1])],
        information_gaps=["private accounts"], excluded_notes="",
    )


def _edit(block, op="replace", text="", **kw) -> BlockEdit:
    base = {"title": "", "severity": "", "date": "", "refs": [], "annotation_ids": []}
    return BlockEdit(block=block, op=op, text=text, **{**base, **kw})


def test_markdown_round_trip_keeps_numbering():
    text = _report().executive_summary + "\n\n## Sub\nUnder heading\n\n1. a\n2) b"
    units = markdown_units(text)
    assert [u.n for u in units] == [1, 2, 3, 4, 5, 6, 7]
    again = markdown_units(render_markdown(parse_markdown(text)))
    assert [(u.n, u.text) for u in again] == [(u.n, u.text) for u in units]


TABLE = "| RMB m | FY2022 | FY2023 |\n| --- | ---: | ---: |\n| Revenue | 13,293 | 24,903 [1] |\n| Stores | 8,214 | 16,248 |"


def test_tables_are_blocks_and_collapsed_tables_are_recovered():
    body = "Growth was strong [1].\n" + TABLE + "\n\nAfter."
    blocks = parse_markdown(body)
    assert [b.kind for b in blocks] == ["para", "table", "para"]
    assert [u.n for b in blocks for u in b.units] == [1, 2, 3]
    assert render_markdown(blocks) == "Growth was strong [1].\n\n" + TABLE + "\n\nAfter."
    # earlier versions joined the rows of a table into one line; the parser rebuilds the table
    collapsed = " ".join(TABLE.splitlines())
    [table] = parse_markdown(collapsed)
    assert table.kind == "table" and table.units[0].text.splitlines()[2] == "| Revenue | 13,293 | 24,903 [1] |"
    # a table edit replaces the whole block and keeps its rows on separate lines
    rep = _report()
    rep.sections[0].body = body
    res = apply_edits(rep, [_edit("s1.p2", text=TABLE.replace("8,214", "8,200"))], [], allowed_refs={1})
    assert "| Stores | 8,200 | 16,248 |" in res.report.sections[0].body.splitlines()
    assert lint_report(res.report) == []


def test_render_check_finds_raw_markdown():
    rep = _report()
    rep.sections[0].body = "Figures: | Year | Revenue | |---|---| | 2022 | 10 | per the filing [1].\n\nSee **this."
    problems = dict(lint_report(rep))
    assert "table syntax" in problems["s1.p1"] and "unbalanced" in problems["s1.p2"]


def test_html_renders_tables():
    from diligence.report.html_builder import _Renderer, block_texts

    r = _Renderer.__new__(_Renderer)
    r.map = {1: 1}
    html = str(r.markdown("Intro.\n\n" + TABLE, "s1"))
    assert '<table class="grid md" data-block="s1.p2">' in html and '<th class="num">FY2022</th>' in html
    assert "|" not in block_texts(html)["s1.p2"]


async def test_editor_fixes_render_problems(services):
    from diligence.roles.editor import fix_rendering

    rep = _report()
    rep.sections[0].body = "Revenue: | Year | Revenue | |---|---| | 2022 | 10 |\n\nOther."
    events = []
    out = await fix_rendering(services, "c-none", rep, [], emit=lambda k, m: events.append(k))
    assert out.rounds == 1 and out.remaining == [] and "render_check" in events
    assert parse_markdown(out.report.sections[0].body)[0].kind == "table"


def test_apply_edits_targets_blocks_and_keeps_the_rest():
    rep = _report()
    fig = FigureRecord(id="G3", case_id="c", kind="timeline", title="T", caption="old", section="timeline")
    res = apply_edits(rep, [
        _edit("exec.p3", text="item two, corrected [2]."),
        _edit("exec.p1", op="insert_after", text="Inserted para."),
        _edit("risk.1", refs=[2, 404]),                       # risk.1 = the HIGH risk (display order)
        _edit("risk.2", op="delete"),
        _edit("s1.p1", text="Suit dismissed [2]."),
        _edit("tl.1", op="insert_after", text="Listed", date="2021"),
        _edit("gap.1", text="private accounts and tax filings"),
        _edit("fig.G3", text="new caption"),
        _edit("glance.1", text="x"),
    ], [fig], allowed_refs={1, 2})
    out = res.report
    assert res.problems == ["glance.1: not an editable block"]
    assert [u.text for u in markdown_units(out.executive_summary)] == [
        "First para [1].", "Inserted para.", "item one", "item two, corrected [2].", "Last para."]
    assert [(k.title, k.refs) for k in out.key_risks] == [("High risk", [2])]
    assert out.sections[0].body.startswith("### Litigation\nSuit dismissed [2].")
    assert [(t.date, t.event) for t in out.timeline] == [("2020", "Founded"), ("2021", "Listed")]
    assert out.information_gaps == ["private accounts and tax filings"]
    assert res.captions == {"G3": "new caption"}
    assert rep.key_risks[1].refs == []                 # the input report is not modified
    assert out.title == rep.title and out.overall_risk == rep.overall_risk


def test_listing_uses_display_order_for_risks():
    rows = dict(report_listing(_report()))
    assert rows["risk.1"].startswith("High risk") and "refs: -" in rows["risk.1"]
    assert rows["s1.p1"] == "Suit filed [2]." and rows["exec.p2"] == "item one"


# ---------------------------------------------------------------------------
# Transient provider errors: resume from the completed steps
# ---------------------------------------------------------------------------
REPORT = {"answer": "nothing", "confidence": "low", "leads": [], "open_issues": [], "queries_tried": []}


class FlakyModel(Model):
    """Tool call, then a dropped connection (once), then the final answer."""

    def __init__(self):
        self.calls = 0
        self.failed = False
        self.inputs: list = []

    async def get_response(self, **kw) -> ModelResponse:
        self.calls += 1
        self.inputs.append(kw["input"])
        has_tool_output = any(isinstance(i, dict) and i.get("type") == "function_call_output" for i in kw["input"])
        if not has_tool_output:
            out = [function_call("search_library", {"query": "x", "limit": 2}, call_id="c1")]
        else:
            if not self.failed:
                self.failed = True
                raise openai.APIConnectionError(request=httpx.Request("POST", "http://llm.invalid"))
            out = [assistant_message(json.dumps(REPORT))]
        return ModelResponse(output=out, usage=Usage(requests=1, input_tokens=60, output_tokens=40,
                                                     total_tokens=100), response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


class FlakyProvider(ModelProvider):
    def __init__(self):
        self.model = FlakyModel()

    def get_model(self, name):
        return self.model


async def test_transient_error_resumes_from_completed_steps(services):
    from diligence import schemas

    services.model_provider = FlakyProvider()
    case_id = services.store.create_case("x")
    pushed: list[int] = []
    services.store.on_tokens = lambda cid, total: pushed.append(total)
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating")
    agent = Agent[AgentContext](name="v", tools=list(RESEARCH_TOOLS), output_type=schemas.ResearchReport, model="m")
    out = await run_agent(ctx, agent, "go", max_turns=6)
    assert out == schemas.ResearchReport(**REPORT)
    model = services.model_provider.model
    assert model.calls == 3                       # tool call, failed call, resumed call
    resumed_input = model.inputs[-1]
    assert sum(1 for i in resumed_input if isinstance(i, dict) and i.get("type") == "function_call") == 1
    assert any("resuming after" in e["message"] for e in services.store.list_events(case_id))
    # tokens are counted per model response, as they happen
    assert pushed == [100, 200] and services.store.get_case(case_id)["total_tokens"] == 200


async def test_transient_error_without_resumes_fails(services):
    from diligence import schemas

    services.settings.llm.resume_attempts = 0
    services.model_provider = FlakyProvider()
    case_id = services.store.create_case("x")
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="investigating")
    agent = Agent[AgentContext](name="v", tools=list(RESEARCH_TOOLS), output_type=schemas.ResearchReport, model="m")
    with pytest.raises(openai.APIConnectionError):
        await run_agent(ctx, agent, "go", max_turns=6)


# ---------------------------------------------------------------------------
# A research agent that fails after recording references keeps them; failed tasks can be retried
# ---------------------------------------------------------------------------
async def test_partial_task_keeps_references_and_can_be_retried(services):
    from diligence.workflow.orchestrator import Orchestrator

    model = services.model_provider.model

    def crash(task_id, outs):
        if len(outs) == 4:  # the reference was recorded
            raise RuntimeError("agent crashed")
        return None

    model.research_hook = crash
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water")
    out = await orch.advance(case_id)
    assert out.status == "done"
    tasks = services.store.list_tasks(case_id)
    assert tasks and all(t["status"] == "partial" for t in tasks)
    assert all("agent crashed" in t["error"] and t["refs"] for t in tasks)
    assert "stopped early" in tasks[0]["result"].answer

    model.research_hook = None
    ids = Orchestrator(services).requeue_tasks(case_id)
    assert ids == [t["id"] for t in tasks]
    assert services.store.get_case(case_id)["status"] == "investigating"
    out = await Orchestrator(services, auto=True).advance(case_id)
    assert out.status == "done"
    assert {t["status"] for t in services.store.list_tasks(case_id)} == {"done"}
    assert services.store.latest_report(case_id)[0] == 2
    with pytest.raises(ValueError):
        Orchestrator(services).requeue_tasks(case_id)
