"""Collect learning signals from a finished (or paused) case – deterministic, no LLM.

Two families feed the learning analyst:

* reviewer signals (A): what the human changed at the checkpoints – revision feedback,
  dropped tasks, direct edits, extra research requests;
* process signals (C): where the agents struggled – critic issues, findings the fact-checker
  could not support, quotes rejected by the evidence check, failed tasks, max-turn hits.

Only reviewer text and the system's own verdicts are used; archived web text never enters a
signal, so instructions hidden in a web page cannot become a long-lived lesson.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

MAX_SIGNALS = 12          # per family, keeps the analyst prompt small
MAX_CHARS = 400


@dataclass
class Signal:
    origin: str           # reviewer | process
    stage: str            # briefing | planning | research | verifying | review
    text: str

    def line(self) -> str:
        return f"- [{self.stage}] {self.text[:MAX_CHARS]}"


def reviewer_signals(store, case_id: str) -> list[Signal]:
    """Human interventions recorded by the orchestrator as ``human`` events."""
    plan_row = store.latest_plan(case_id)
    titles = {t.id: f"{t.title} ({t.dimension})" for t in plan_row[1].tasks} if plan_row else {}
    out: list[Signal] = []
    for event in store.list_events(case_id, limit=5000):
        if event["kind"] != "human" or event["message"].endswith("(auto)"):
            continue
        data = json.loads(event["data"]) if event["data"] else {}
        text = (data.get("feedback") or data.get("instructions") or data.get("notes") or "").strip()
        message, stage = event["message"], event["stage"]
        if data.get("dropped"):
            dropped = ", ".join(titles.get(t, t) for t in data["dropped"])
            out.append(Signal("reviewer", stage, f"Reviewer removed planned tasks: {dropped}"))
        if "edited by reviewer" in message:
            out.append(Signal("reviewer", stage, f"Reviewer edited the output directly: {message}"))
        elif "additional research requested" in message:
            out.append(Signal("reviewer", stage, message.replace("additional research requested", "Reviewer asked "
                                                                 "for additional research")))
        elif text:
            out.append(Signal("reviewer", stage, f"{message}: {text}"))
    return out[-MAX_SIGNALS:]


def process_signals(store, case_id: str) -> list[Signal]:
    """Weak spots of the run, summarised from tasks, findings and events."""
    tasks = store.list_tasks(case_id)
    dimension = {row["id"]: row["task"].dimension for row in tasks}
    out: list[Signal] = []
    for row in tasks:
        result = row["result"]
        if result and result.critic_issues:
            out.append(Signal("process", "research",
                              f"Critic on a {dimension[row['id']]} task: " + "; ".join(result.critic_issues[:3])))
        if row["status"] in ("failed", "partial") and row.get("error"):
            out.append(Signal("process", "research", f"{dimension[row['id']]} task {row['status']}: {row['error']}"))
    for f in store.list_findings(case_id, statuses=["unsupported", "contradicted"]):
        note = f.verifier_note or "no supporting evidence"
        out.append(Signal("process", "verifying",
                          f"Fact-checker marked a {dimension.get(f.task_id, '?')} finding {f.status}: {note}"))
    rejected, max_turns = Counter(), Counter()
    for event in store.list_events(case_id, limit=5000):
        role = event["agent"].split(":")[0]
        if event["kind"] == "evidence_rejected":
            rejected[role] += 1
        elif event["kind"] == "warning" and "hit max_turns" in event["message"]:
            max_turns[role] += 1
    out += [Signal("process", "research", f"{n} quote(s) by the {role} were rejected as not found in the source")
            for role, n in rejected.items()]
    out += [Signal("process", "research", f"The {role} ran out of turns {n} time(s)") for role, n in max_turns.items()]
    return out[:MAX_SIGNALS]
