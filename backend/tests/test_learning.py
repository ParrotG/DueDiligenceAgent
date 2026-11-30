"""Learn stage: lesson proposals (A), few-shot exemplars (B), retrospective + source reputation (C)."""

from __future__ import annotations

import httpx
import pytest

from diligence.api.app import create_app
from diligence.learning.exemplars import anonymise, case_names
from diligence.learning.gate import learn_from_case
from diligence.learning.inject import learned_context, with_learnings
from diligence.learning.repo import LearningRepo
from diligence.learning.reputation import DomainStat, domain_stats
from diligence.roles.context import AgentContext
from diligence.roles.planner import build_planner_agent
from diligence.schemas import ResearchBrief
from diligence.workflow.orchestrator import Orchestrator


async def _reviewed_case(services) -> str:
    """A case where the reviewer drops a planned task, then accepts the report (learning runs on accept)."""
    orch = Orchestrator(services)
    case_id = await orch.start("Due diligence on Acme Water as a potential supplier")
    out = await orch.advance(case_id)
    out = await orch.advance(case_id, {"action": "revise", "feedback": "The subject is Acme Water Ltd (Singapore)"})
    out = await orch.advance(case_id, {"action": "confirm", "notes": ""})
    assert out.interrupt.kind == "approve_plan"
    out = await orch.advance(case_id, {"action": "approve", "drop_tasks": ["T1"]})
    assert out.interrupt.kind == "review_report"
    out = await orch.advance(case_id, {"action": "accept"})
    assert out.status == "done"
    return case_id


async def test_accept_proposes_screened_lessons_and_harvests_the_plan(services):
    case_id = await _reviewed_case(services)
    repo = LearningRepo(services.db)
    lessons = repo.list(kind="preference") + repo.list(kind="tactic")
    assert {(l.scope, l.status) for l in lessons} == {("planner", "proposed"), ("researcher", "proposed")}
    assert not any("Acme" in l.content for l in lessons)          # names of the case are screened out

    [exemplar] = repo.list(kind="exemplar")
    assert exemplar.status == "approved" and exemplar.scope == "planner" and exemplar.source_case_id == case_id
    assert "Acme Water" not in exemplar.content and "Ownership" not in exemplar.content  # anonymised, T1 dropped

    events = [e for e in services.store.list_events(case_id) if e["kind"] == "learning"]
    assert events and "2 lesson(s) proposed, 1 screened out" in events[-1]["message"]

    again = await learn_from_case(services, case_id)                # idempotent: duplicates are screened
    assert again.proposed == [] and again.exemplar is None


async def test_only_approved_lessons_reach_the_prompt(services):
    case_id = await _reviewed_case(services)
    repo = LearningRepo(services.db)
    [planner_lesson] = repo.list(kind="preference")
    [researcher_tactic] = repo.list(kind="tactic")

    text, ids = learned_context(services, case_id, "planner")
    assert planner_lesson.content not in text and "Worked examples" in text and "industrial pumps" in text  # seed
    repo.decide(planner_lesson.id, "approved", content="When screening suppliers, keep ownership questions short.")

    text, ids = learned_context(services, case_id, "planner")
    assert "keep ownership questions short" in text and planner_lesson.id in ids
    assert researcher_tactic.content not in learned_context(services, case_id, "researcher")[0]

    ctx = AgentContext.for_role(services, case_id, role="planner", stage="planning")
    agent = with_learnings(ctx, build_planner_agent(services.settings))
    assert "keep ownership questions short" in agent.instructions
    assert repo.get(planner_lesson.id).uses == 1
    assert any(e["kind"] == "learning_applied" for e in services.store.list_events(case_id))

    repo.decide(planner_lesson.id, "disabled")
    assert "keep ownership questions short" not in learned_context(services, case_id, "planner")[0]


async def test_intake_gets_seed_examples_and_learning_can_be_switched_off(services):
    text, _ = learned_context(services, "", "intake")
    assert "out_of_scope" in text and "Example 4" in text
    services.settings.learning.enabled = False
    ctx = AgentContext.for_role(services, "", role="planner", stage="planning")
    agent = build_planner_agent(services.settings)
    assert with_learnings(ctx, agent) is agent


def test_anonymise_hides_subject_short_form_aliases_and_people():
    brief = ResearchBrief.model_validate({
        "subject_name": "Acme Water Ltd", "entity_type": "", "summary": "", "jurisdiction": "", "headquarters": "",
        "website": "", "industry": "", "identifiers": [{"scheme": "SGX", "value": "AWL"}],
        "aliases": [], "related_entities": [{"name": "Jane Tan", "relation": "founder", "detail": ""}],
        "history": [], "key_features": [], "initial_red_flags": [], "investigation_purpose": "", "focus_areas": [],
        "proposed_topics": [], "search_terms": [], "is_ambiguous": False, "candidates": [],
        "clarifying_questions": [], "source_ids": []})
    out = anonymise("Did Acme Water (AWL) or Jane Tan settle? Acme Water Ltd says no. Not AWLX.", case_names(brief))
    assert out == "Did <SUBJECT> (<ID>) or <RELATED> settle? <SUBJECT> says no. Not AWLX."


async def test_source_reputation_counts_evidence_per_domain(services):
    await _reviewed_case(services)
    stats = domain_stats(services.db)
    assert stats["reuters.com"].fetched >= 1 and stats["reuters.com"].cited >= 1
    assert DomainStat("x", supported=3, refuted=1).score == pytest.approx(4 / 6)   # Beta(1,1) posterior mean


async def test_learning_api(services):
    case_id = await _reviewed_case(services)
    app = create_app(services)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            proposed = (await client.get("/api/learnings", params={"status": "proposed"})).json()
            assert len(proposed) == 2
            r = await client.post(f"/api/learnings/{proposed[0]['id']}", json={"action": "approve"})
            assert r.json()["status"] == "approved"
            r = await client.post(f"/api/cases/{case_id}/learn")
            assert r.status_code == 200 and r.json()["proposed"] == []
            assert (await client.post("/api/learnings/999", json={"action": "reject"})).status_code == 404


async def test_learn_eval_compares_planner_with_learning_off_and_on(services):
    from diligence.learning.evaluate import compare_case, prepare_case, save_results

    case_id = await _reviewed_case(services)
    repo = LearningRepo(services.db)
    [lesson] = repo.list(kind="preference")
    repo.decide(lesson.id, "approved")

    row = await compare_case(services, case_id, want=["legal_litigation"], avoid=["ownership_control"])
    assert row.off.learned_ids == [] and lesson.id in row.on.learned_ids
    assert row.off.dimensions == ["ownership_control", "legal_litigation"]       # the fake planner's plan
    assert (row.off.want_covered, row.off.avoid_present, row.off.tokens) == (1, 1, 150)
    assert services.settings.learning.enabled is True                           # restored afterwards
    assert services.store.latest_plan(case_id)[0] == 1                           # evaluation saves no plan
    assert save_results(services, [row]).endswith(".json")

    fresh = await prepare_case(services, "Due diligence on Acme Water as a potential supplier")
    assert services.store.latest_brief(fresh) is not None and services.store.latest_plan(fresh) is None


def test_litellm_streams_ask_for_token_usage(settings):
    from diligence.llm import model_settings

    assert model_settings(settings, "planner").include_usage is None             # OpenAI-compatible default
    settings.llm.api = "litellm"
    assert model_settings(settings, "planner").include_usage is True
