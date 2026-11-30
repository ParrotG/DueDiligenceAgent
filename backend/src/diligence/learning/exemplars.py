"""B – Few-shot exemplars: seed examples plus reviewer-approved plans from earlier cases.

* harvest: when a human approves a research plan, the approved tasks (minus dropped ones) are
  stored as an ``exemplar`` with the names of the subject replaced by placeholders, so facts of
  one organisation cannot leak into the report on another.
* retrieve: the most similar exemplar (word overlap of entity type, industry, jurisdiction,
  purpose and focus areas) is shown to the planner together with the seed example.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..schemas import ResearchBrief
from .repo import Learning, LearningRepo
from .seeds import SEEDS

TASK_FIELDS = ("title", "dimension", "priority", "question")


# ----------------------------------------------------------------------------- anonymisation
LEGAL_SUFFIX = re.compile(r"[,\s]+(ltd|limited|inc|corp|corporation|plc|ag|gmbh|s\.?a|n\.?v|llc|co|holdings?)\.?$",
                          re.IGNORECASE)


def short_forms(name: str) -> set[str]:
    """'Acme Water Ltd (Singapore)' -> itself, 'Acme Water Ltd', 'Acme Water'."""
    bare = re.sub(r"\s*\([^)]*\)\s*$", "", name)
    return {name, bare, LEGAL_SUFFIX.sub("", bare)}


def case_names(brief: ResearchBrief) -> dict[str, str]:
    """Names to hide -> placeholder (subject and short forms, aliases, identifiers, related entities)."""
    names = {form: "<SUBJECT>" for form in short_forms(brief.subject_name)}
    names |= {a.name: "<SUBJECT>" for a in brief.aliases}
    names |= {i.value: "<ID>" for i in brief.identifiers}
    names |= {r.name: "<RELATED>" for r in brief.related_entities}
    return {n.strip(): p for n, p in names.items() if len(n.strip()) >= 3}


def name_pattern(name: str) -> re.Pattern:
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)  # whole words only


def anonymise(text: str, names: dict[str, str]) -> str:
    for name in sorted(names, key=len, reverse=True):  # longest first: "Acme Water Ltd" before "Acme Water"
        text = name_pattern(name).sub(names[name], text)
    return text


def profile(brief: ResearchBrief) -> dict[str, Any]:
    return {"entity_type": brief.entity_type, "industry": brief.industry, "jurisdiction": brief.jurisdiction,
            "purpose": brief.investigation_purpose, "focus_areas": brief.focus_areas}


# ----------------------------------------------------------------------------- harvest
def harvest_plan(store, repo: LearningRepo, case_id: str) -> int | None:
    """Store the human-approved plan of ``case_id`` as a planner exemplar (once per case)."""
    approval = next((e for e in reversed(store.list_events(case_id, limit=5000))
                     if e["kind"] == "human" and e["stage"] == "planning" and " approved " in e["message"]), None)
    plan_row, brief_row = store.latest_plan(case_id), store.latest_brief(case_id)
    if approval is None or approval["message"].endswith("(auto)") or not plan_row or not plan_row[2]:
        return None
    if repo.list(kind="exemplar", case_id=case_id):
        return None
    dropped = set((json.loads(approval["data"]) if approval["data"] else {}).get("dropped") or [])
    brief, names = brief_row[1], case_names(brief_row[1])
    tasks = [{k: anonymise(str(getattr(t, k)), names) for k in TASK_FIELDS}
             for t in plan_row[1].tasks if t.id not in dropped]
    if not tasks:
        return None
    case_profile = {k: [anonymise(x, names) for x in v] if isinstance(v, list) else anonymise(v, names)
                    for k, v in profile(brief).items()}
    return repo.add(kind="exemplar", scope="planner", title=_profile_text(case_profile),
                    content=json.dumps({"input": case_profile, "output": tasks}, ensure_ascii=False),
                    rationale="research plan approved by the reviewer", status="approved", source_case_id=case_id)


# ----------------------------------------------------------------------------- retrieve + render
def examples_for(store, repo: LearningRepo, case_id: str, role: str, k: int) -> tuple[str, list[int]]:
    """Few-shot block for ``role``: seeds first, then the ``k`` most similar harvested exemplars."""
    pairs: list[tuple[Any, Any]] = list(SEEDS.get(role, []))
    used: list[int] = []
    brief_row = store.latest_brief(case_id) if case_id else None
    if k > 0 and brief_row:
        query = _words(_profile_text(profile(brief_row[1])))
        ranked = sorted(repo.active(role, "exemplar"), key=lambda e: _similarity(query, e), reverse=True)
        for item in ranked[:k]:
            data = json.loads(item.content)
            pairs.append((data["input"], data["output"]))
            used.append(item.id)
    if not pairs:
        return "", []
    lines = ["## Worked examples (few-shot)",
             "Seed examples and plans approved by reviewers in earlier cases; names are placeholders. "
             "Follow their granularity and style, not their content."]
    for n, (inp, out) in enumerate(pairs, 1):
        lines += [f"### Example {n}", "Input: " + _compact(inp), "Output: " + _compact(out)]
    return "\n".join(lines), used


def _profile_text(p: dict[str, Any]) -> str:
    return " | ".join(str(v if not isinstance(v, list) else ", ".join(v)) for v in p.values() if v)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", text.lower()))


def _similarity(query: set[str], item: Learning) -> float:
    words = _words(item.title)
    return len(query & words) / (len(query | words) or 1)  # Jaccard overlap


def _compact(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
