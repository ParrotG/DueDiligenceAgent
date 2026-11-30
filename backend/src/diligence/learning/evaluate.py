"""Before/after evaluation of the Learn stage (agent evaluation, reproducible).

For each request the brief is produced once; the planner then runs twice on that same brief,
first with learning switched off, then on. Only the injected lessons / examples differ, so any
change in the plan is the effect of what was learned. Each plan is scored against the reviewer's
stated preference: dimensions that must be covered (``want``) and dimensions to leave out
(``avoid``). Planner token use shows what the extra context costs.

Plans are not saved, so evaluation does not change the cases (it does count as lesson ``uses``).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from ..roles.planner import run_planner
from ..workflow.orchestrator import Orchestrator

# Default suite: the supplier-screening preference used in the demo ("can they deliver and get paid?").
SUPPLIER_WANT = ["financial_health", "legal_litigation", "regulatory_sanctions"]
SUPPLIER_AVOID = ["esg_reputation", "business_operations"]
SUPPLIER_SUITE = [
    {"request": "Due diligence on Sembcorp Industries as a potential supplier"},
    {"request": "Due diligence on Keppel Ltd as a potential supplier"},
    {"request": "Due diligence on Veolia Environnement as a potential water-treatment supplier"},
]


@dataclass
class PlanScore:
    dimensions: list[str]
    tasks: int
    want_covered: int          # how many wanted dimensions have at least one task
    avoid_present: int         # tasks in dimensions the reviewer asked to leave out
    tokens: int                # planner tokens for this run
    learned_ids: list[int] = field(default_factory=list)


@dataclass
class EvalRow:
    case_id: str
    subject: str
    want: list[str]
    avoid: list[str]
    off: PlanScore
    on: PlanScore


async def prepare_case(services, request: str) -> str:
    """Create a case and run it up to a confirmed brief (no human checkpoints)."""
    orch = Orchestrator(services, auto=True, stop_after="brief")
    case_id = await orch.start(request)
    await orch.advance(case_id)
    return case_id


async def compare_case(services, case_id: str, want: list[str], avoid: list[str]) -> EvalRow:
    brief = services.store.latest_brief(case_id)[1]
    cfg = services.settings.learning
    enabled = cfg.enabled
    try:
        cfg.enabled = False
        off = await _scored_plan(services, case_id, brief, want, avoid)
        cfg.enabled = True
        on = await _scored_plan(services, case_id, brief, want, avoid)
    finally:
        cfg.enabled = enabled
    return EvalRow(case_id, brief.subject_name, want, avoid, off, on)


async def _scored_plan(services, case_id, brief, want, avoid) -> PlanScore:
    db = services.db
    last_run = _max_id(db, "llm_runs", case_id)
    last_event = _max_id(db, "events", case_id)
    plan = await run_planner(services, case_id, brief)
    dims = [t.dimension for t in plan.tasks]
    tokens = db.query_one("SELECT COALESCE(SUM(total_tokens), 0) AS n FROM llm_runs "
                          "WHERE case_id=? AND agent='planner' AND id>?", (case_id, last_run))["n"]
    applied = db.query("SELECT data FROM events WHERE case_id=? AND kind='learning_applied' AND agent='planner' "
                       "AND id>?", (case_id, last_event))
    learned = sorted({i for row in applied for i in json.loads(row["data"])["ids"]})
    return PlanScore(dimensions=dims, tasks=len(dims), want_covered=len(set(want) & set(dims)),
                     avoid_present=sum(d in avoid for d in dims), tokens=int(tokens), learned_ids=learned)


def _max_id(db, table: str, case_id: str) -> int:
    return db.query_one(f"SELECT COALESCE(MAX(id), 0) AS n FROM {table} WHERE case_id=?", (case_id,))["n"]


def save_results(services, rows: list[EvalRow]) -> str:
    from ..storage.store import utcnow

    path = services.settings.data_dir / "evals" / f"learn_eval_{utcnow().replace(':', '')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(r) for r in rows], indent=1), "utf-8")
    return str(path)
