"""End-to-end workflow tests with the fake LLM and fake web (fully offline)."""

from __future__ import annotations

from diligence.workflow.orchestrator import Orchestrator


async def test_full_auto_run(services):
    orch = Orchestrator(services, auto=True)
    case_id = await orch.start("Due diligence on Acme Water Ltd as a potential supplier")
    outcome = await orch.advance(case_id)
    assert outcome.status == "done"
    store = services.store
    model = services.model_provider.model

    # scope: unknown source id filtered out, questions on the board
    _, scope, confirmed = store.latest_scope(case_id)
    assert confirmed and scope.source_ids == ["S1"]
    assert [q.id for q in store.list_items(case_id, "question")] == ["Q1", "Q2"]

    # the supervisor delegated one task per question; both finished with references
    tasks = store.list_tasks(case_id)
    assert [t["id"] for t in tasks] == ["T1", "T2"] and all(t["status"] == "done" for t in tasks)
    assert all(t["refs"] for t in tasks)

    # references: paraphrase rejected, verbatim quote stored with the source's wording, assessment kept
    events = store.list_events(case_id)
    assert any(e["kind"] == "reference_rejected" for e in events)
    refs = store.list_references(case_id)
    assert refs and all("  in   its" in r.excerpts[0].text for r in refs)
    assert all(r.assessments and r.assessments[0].reliability == "high" for r in refs)

    # board: answers, a claim (unknown reference dropped), the reviewer blocked the first finish request
    qs = store.list_items(case_id, "question")
    assert {q.status for q in qs} == {"answered"}
    claim = store.list_items(case_id, "claim")[0]
    assert 999 not in claim.support and claim.support
    reviews = store.list_items(case_id, "review")
    assert len(reviews) == 1 and reviews[0].blocking and reviews[0].status == "addressed"
    assert model.review_calls == 2
    assert any(e["kind"] == "progress" for e in events)                # progress notes for the user
    uq = store.list_items(case_id, "user_question")
    assert uq and uq[0].status == "open" and uq[0].default_assumption == "yes"   # non-blocking

    # report: bogus citation removed, numeric citations renumbered, APA reference list, file written
    version, report, markdown, status = store.latest_report(case_id)
    assert status == "accepted" and "[999]" not in report.executive_summary
    assert {k.severity for k in report.key_risks} == {"high", "unverified"}
    assert "## References" in markdown and "Retrieved" not in markdown.split("## References")[1][:20]
    assert "[1]" in markdown and "(2021, May 1)" in markdown
    assert (services.settings.case_dir(case_id) / "reports" / f"report_v{version}.md").exists()

    # the writer called the illustrator as a sub-agent; the figure is placed in the final report
    i_writer = model.calls.index("synthesizer")
    assert "illustrator" in model.calls[i_writer:]
    figs = store.list_figures(case_id, report_version=version, statuses=["selected"])
    assert [f.kind for f in figs] == ["timeline"] and figs[0].section == "Legal" and figs[0].refs

    # observability: token usage recorded per agent, spans stored
    usage = {r["agent"]: r for r in store.usage_summary(case_id)}
    assert {"clarify", "supervisor", "researcher", "reviewer", "synthesizer", "illustrator"} <= set(usage)
    assert store.get_case(case_id)["total_tokens"] > 0
    assert services.db.query_one("SELECT COUNT(*) n FROM spans WHERE case_id=?", (case_id,))["n"] > 0


async def test_human_in_the_loop_flow(services):
    orch = Orchestrator(services)
    case_id = await orch.start("Due diligence on Acme Water")
    store = services.store

    out = await orch.advance(case_id)
    assert out.interrupt and out.interrupt.kind == "confirm_scope"
    payload = out.interrupt.payload
    assert payload["scope"]["is_ambiguous"] is True and payload["conversation"][-1]["role"] == "assistant"

    # reply to the clarify agent -> a new scope proposal
    out = await orch.advance(case_id, {"action": "reply", "text": "The Singapore-listed one."})
    assert out.interrupt.kind == "confirm_scope"
    assert out.interrupt.payload["scope"]["is_ambiguous"] is False
    assert [m["role"] for m in out.interrupt.payload["conversation"]] == ["user", "assistant", "user", "assistant"]

    # resuming without a response re-shows the same checkpoint
    again = await Orchestrator(services).advance(case_id)
    assert again.interrupt.id == out.interrupt.id

    # confirm with an edited selection: drop Q2, add a question of the user's own
    out = await orch.advance(case_id, {"action": "confirm", "questions": [
        {"question": "Is Acme Water involved in material litigation since 2019?", "why": "supplier risk"},
        {"question": "Has Acme Water lost major contracts?", "why": ""}]})
    assert out.interrupt.kind == "review_report"
    qs = store.list_items(case_id, "question")
    assert [(q.id, q.origin) for q in qs] == [("Q1", "clarify"), ("Q2", "user")]

    # ask for more research -> the supervisor gets a new question, report v2
    model = services.model_provider.model
    out = await orch.advance(case_id, {"action": "research", "questions": ["Any extra issue?"]})
    assert out.interrupt.kind == "review_report" and out.interrupt.payload["version"] == 2
    assert [t["id"] for t in store.list_tasks(case_id)] == ["T1", "T2", "T3"]
    assert store.list_items(case_id, "question")[-1].origin == "user"

    # a local change: the editor edits the block itself, figures are carried over, no writer run
    figs_v2 = store.list_figures(case_id, report_version=2, statuses=["selected"])
    calls = len(model.calls)
    out = await orch.advance(case_id, {"action": "revise", "instructions": "Shorter summary"})
    assert out.interrupt.payload["version"] == 3
    v2, v3 = store.get_report(case_id, 2)[1], store.get_report(case_id, 3)[1]
    assert v3.executive_summary.startswith("Edited text") and v3.executive_summary != v2.executive_summary
    assert v3.sections == v2.sections and v3.key_risks == v2.key_risks and v3.title == v2.title
    new_calls = model.calls[calls:]
    assert "editor" in new_calls and "synthesizer" not in new_calls and "illustrator" not in new_calls
    figs_v3 = store.list_figures(case_id, report_version=3, statuses=["selected"])
    assert figs_v2 and [f.path for f in figs_v3] == [f.path for f in figs_v2]

    # a report-wide change: the editor routes to the writer (which calls the illustrator)
    calls = len(model.calls)
    out = await orch.advance(case_id, {"action": "revise", "instructions": "REWRITE: restructure by theme"})
    assert out.interrupt.payload["version"] == 4
    assert {"editor", "synthesizer", "illustrator"} <= set(model.calls[calls:])

    out = await orch.advance(case_id, {"action": "accept"})
    assert out.status == "done"


async def test_legacy_budget_status_resumes_the_investigation(services):
    orch = Orchestrator(services, stop_after="scope")
    case_id = await orch.start("Due diligence on Acme Water")
    await orch.advance(case_id)
    out = await orch.advance(case_id, {"action": "confirm"})
    assert out.paused
    services.store.set_status(case_id, "await_budget_decision")   # written by earlier versions
    out = await Orchestrator(services).advance(case_id)
    assert out.interrupt.kind == "review_report"


async def test_stop_after_and_resume(services):
    orch = Orchestrator(services, auto=True, stop_after="scope")
    case_id = await orch.start("Due diligence on Acme Water")
    out = await orch.advance(case_id)
    assert out.paused and out.status == "investigating"
    assert services.store.latest_report(case_id) is None
    out = await Orchestrator(services, auto=True).advance(case_id)
    assert out.status == "done"


async def test_zero_sources_after_research_pauses_even_in_auto_and_resumes_plan(services):
    from .test_case_eval import ISSUER, install_voting_case
    from .fakes import SCOPE
    from diligence.web.fetch import FetchError

    install_voting_case(services, [ISSUER])
    model = services.model_provider.model

    # Scoping identifies the subject without fetching any document.
    model._clarify = lambda text, outs: model._final({
        "message": "The subject is Acme Water Ltd.", "scope": SCOPE, "questions_for_user": []})
    fetch_original = services.fetcher.fetch

    async def unavailable(url, **options):
        raise FetchError("HTTP 404", status=404)

    services.fetcher.fetch = unavailable
    orch = Orchestrator(services, auto=True)
    cid = await orch.start("Investigate Acme Water's voting rights.")
    out = await orch.advance(cid)
    assert out.status == "awaiting_source" and out.interrupt.kind == "supply_source"
    store = services.store
    assert not store.latest_report(cid) and not store.list_sources(cid)
    assert "synthesizer" not in model.calls
    scope_version = store.latest_scope(cid)[0]
    tasks = [t["id"] for t in store.list_tasks(cid)]
    assert tasks
    services.fetcher.fetch = fetch_original
    resumed = await Orchestrator(services, auto=True).advance(cid, {"action": "supply", "url": ISSUER})
    assert resumed.status == "done" and store.latest_scope(cid)[0] == scope_version
    assert [t["id"] for t in store.list_tasks(cid)] == tasks
    assert "55%" in store.latest_report(cid)[1].executive_summary
    assert store.list_references(cid)[0].source_id == store.list_sources(cid)[0].id
