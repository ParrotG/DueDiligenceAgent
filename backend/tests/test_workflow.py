"""End-to-end workflow tests with the fake LLM and fake web (fully offline)."""

from __future__ import annotations

import pytest

from diligence.roles.qa import ask
from diligence.workflow.orchestrator import Orchestrator, OutOfScope


async def test_out_of_scope_request_is_rejected(services):
    with pytest.raises(OutOfScope):
        await Orchestrator(services).start("What's the weather tomorrow?")


async def test_full_auto_run(services):
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water Ltd as a potential supplier")
    outcome = await orch.advance(case_id)
    assert outcome.status == "done"
    store = services.store

    # brief: invalid source id filtered out
    _, brief, confirmed, _ = store.latest_brief(case_id)
    assert confirmed and brief.source_ids == ["S1"]

    # plan normalised: duplicate dropped, ids renumbered, high priority first
    tasks = store.list_tasks(case_id)
    assert [t["id"] for t in tasks] == ["T1", "T2"] and all(t["status"] == "done" for t in tasks)
    t1 = next(t for t in tasks if t["id"] == "T1")
    assert t1["rounds"] == 2  # critic forced a second round for T1

    # evidence: paraphrase rejected, verbatim quote stored with source wording
    events = store.list_events(case_id)
    assert any(e["kind"] == "evidence_rejected" for e in events)
    ev = store.list_evidence(case_id)
    assert ev and all("  in   its" in e.quote for e in ev)  # exact source text, not the agent's

    # findings: no-evidence finding dropped; unknown evidence ids removed; verifier statuses applied
    findings = store.list_findings(case_id)
    assert len(findings) == 4
    assert all("E999" not in f.evidence_ids and "E12345" not in f.evidence_ids for f in findings)
    assert {f.status for f in findings} == {"supported"}
    assert any(f.verifier_note == "quote matches" for f in findings)       # LLM-verified key findings
    assert any("auto: quotes verified" in f.verifier_note for f in findings)  # routine findings

    # report: bogus citation removed, evidence index rendered, file written
    version, report, markdown, status = store.latest_report(case_id)
    assert status == "accepted" and "F999" not in markdown and "[F999]" not in report.executive_summary
    assert "## Evidence index" in markdown and "## Sources" in markdown
    assert (services.settings.case_dir(case_id) / "reports" / f"report_v{version}.md").exists()

    # observability: token usage recorded per agent, spans stored
    usage = {r["agent"]: r for r in store.usage_summary(case_id)}
    assert {"brief", "planner", "researcher", "critic", "verifier", "synthesizer"} <= set(usage)
    assert store.get_case(case_id)["total_tokens"] > 0
    assert services.db.query_one("SELECT COUNT(*) n FROM spans WHERE case_id=?", (case_id,))["n"] > 0

    # follow-up Q&A with persisted session memory
    answer = await ask(services, case_id, "What does Acme do?")
    assert "[S1]" in answer
    assert services.sessions_db.exists()


async def test_human_in_the_loop_flow(services):
    orch = Orchestrator(services)
    case_id = await orch.start("Due diligence on Acme Water")

    out = await orch.advance(case_id)
    assert out.interrupt and out.interrupt.kind == "confirm_brief"
    assert out.interrupt.payload["brief"]["is_ambiguous"] is True

    # select a candidate -> brief is redone with feedback
    out = await orch.advance(case_id, {"action": "revise", "feedback": "The intended subject is Acme Water Ltd (Singapore)"})
    assert out.interrupt.kind == "confirm_brief"
    assert out.interrupt.payload["brief"]["subject_name"].endswith("(revised)")

    # resuming without a response re-shows the same checkpoint
    again = await Orchestrator(services).advance(case_id)
    assert again.interrupt.id == out.interrupt.id

    out = await orch.advance(case_id, {"action": "confirm", "notes": "focus on litigation"})
    assert out.interrupt.kind == "approve_plan"
    out = await orch.advance(case_id, {"action": "approve", "drop_tasks": ["T2"]})
    assert out.interrupt.kind == "review_report"
    assert [t["id"] for t in services.store.list_tasks(case_id)] == ["T1"]

    # ask for more research -> planner extends with new task T2, report v2
    out = await orch.advance(case_id, {"action": "research", "questions": ["Any extra issue?"]})
    assert out.interrupt.kind == "review_report" and out.interrupt.payload["version"] == 2
    assert [t["id"] for t in services.store.list_tasks(case_id)] == ["T1", "T2"]

    # a local change: the editor edits the block itself, figures are carried over, no illustrator run
    figs_v2 = services.store.list_figures(case_id, report_version=2, statuses=["selected"])
    fake_model = services.model_provider.model
    calls = len(fake_model.calls)
    out = await orch.advance(case_id, {"action": "revise", "instructions": "Shorter summary"})
    assert out.interrupt.payload["version"] == 3
    v2, v3 = services.store.get_report(case_id, 2)[1], services.store.get_report(case_id, 3)[1]
    assert v3.executive_summary.startswith("Edited text") and v3.executive_summary != v2.executive_summary
    assert v3.sections == v2.sections and v3.key_risks == v2.key_risks and v3.title == v2.title
    new_calls = fake_model.calls[calls:]
    assert "editor" in new_calls and "synthesizer" not in new_calls and "illustrator" not in new_calls
    figs_v3 = services.store.list_figures(case_id, report_version=3, statuses=["selected"])
    assert [f.path for f in figs_v3] == [f.path for f in figs_v2]

    # a report-wide change: the editor routes to the synthesizer
    calls = len(fake_model.calls)
    out = await orch.advance(case_id, {"action": "revise", "instructions": "REWRITE: restructure by theme"})
    assert out.interrupt.payload["version"] == 4
    assert {"editor", "synthesizer", "illustrator"} <= set(fake_model.calls[calls:])

    out = await orch.advance(case_id, {"action": "accept"})
    assert out.status == "done"


async def test_stop_after_and_resume(services):
    orch = Orchestrator(services, auto=True, stop_after="plan")
    case_id = await orch.start("Due diligence on Acme Water")
    out = await orch.advance(case_id)
    assert out.paused and out.status == "researching"
    assert services.store.latest_report(case_id) is None
    out = await Orchestrator(services, auto=True).advance(case_id)
    assert out.status == "done"
