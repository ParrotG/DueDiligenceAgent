"""Deterministic offline stand-ins for the LLM and the web.

``FakeModel`` recognises the agent role from its system prompt and plays a
fixed, plausible script (tool calls, then structured output). It lets the full
multi-agent workflow run in tests without network access or API keys.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone

from agents.models.interface import Model, ModelProvider
from agents.items import ModelResponse
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence.web.fetch import FetchedDocument, FetchError
from diligence.web.search import SearchHit

ABOUT_URL = "https://acme.example.com/about"
ABOUT_TEXT = (
    "Acme Water Ltd is a Singapore-listed water treatment company founded in 1989 by Jane Tan.\n\n"
    "The company builds desalination plants across Asia and the Middle East. "
    "Its shares trade on SGX under the code AWL."
)


def task_url(task_id: str) -> str:
    return f"https://www.reuters.com/acme-{task_id.lower()}"


def task_quote(task_id: str) -> str:
    return f"Acme Water disclosed issue number {task_id} in its 2021 annual report, according to regulators."


def task_text(task_id: str) -> str:
    return (
        f"Report on Acme Water ({task_id}).\n\nSome background paragraph about the water industry.\n\n"
        + task_quote(task_id).replace(" in its", "  in   its")  # whitespace differs from the quote on purpose
        + "\n\nFurther unrelated text follows here."
    )


async def fake_search(query: str, *, kind: str = "text", max_results=None, timelimit=None) -> list[SearchHit]:
    m = re.search(r"\b(T\d+)\b", query)
    hits = [SearchHit(title="About Acme Water", url=ABOUT_URL, snippet="Acme Water Ltd profile")]
    if m:
        hits.insert(0, SearchHit(title=f"Acme news {m.group(1)}", url=task_url(m.group(1)), snippet="news"))
    return hits


async def fake_fetch(url: str, *, render: bool = False, use_cache: bool = True) -> FetchedDocument:
    if url == ABOUT_URL:
        title, text = "About Acme Water", ABOUT_TEXT
    elif m := re.search(r"acme-(t\d+)$", url):
        tid = m.group(1).upper()
        title, text = f"Acme news {tid}", task_text(tid)
    else:
        raise FetchError(f"HTTP 404 for {url}")
    return FetchedDocument(
        url=url, final_url=url, status=200, title=title, site="", published="2021-05-01", author=None,
        text=text, method="httpx", content_type="text/html",
        fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def _split_input(input) -> tuple[list[str], list[str]]:
    if isinstance(input, str):
        return [input], []
    users, outputs = [], []
    for item in input:
        d = item if isinstance(item, dict) else item.model_dump()
        if d.get("type") == "function_call_output":
            outputs.append(str(d.get("output")))
        elif d.get("role") == "user":
            c = d.get("content")
            users.append(c if isinstance(c, str) else json.dumps(c))
    return users, outputs


async def stream_from_response(model, *args, **kwargs):
    """Turn ``model.get_response`` into normalised Responses stream events (for run_streamed)."""
    from agents.testing.model import ModelStep, _stream_events_for_step

    names = ("system_instructions", "input", "model_settings", "tools", "output_schema", "handoffs", "tracing")
    kwargs = {**dict(zip(names, args)), **kwargs}
    resp = await model.get_response(**kwargs)
    step = ModelStep(output=resp.output, usage=resp.usage, response_id=resp.response_id or "resp_fake")
    for event in _stream_events_for_step(step, preserve_raw_usage=False):
        yield event


class FakeModel(Model):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.critic_calls: dict[str, int] = defaultdict(int)
        self._n = 0
        self._last_input = None

    # --- helpers --------------------------------------------------------
    def _call(self, name: str, args: dict) -> list:
        self._n += 1
        return [function_call(name, args, call_id=f"call_{self._n}")]

    def _final(self, obj: dict) -> list:
        self._n += 1
        return [assistant_message(json.dumps(obj), item_id=f"msg_{self._n}")]

    @staticmethod
    def _role(instructions: str) -> str:
        markers = {  # order matters: the critic prompt also mentions "research worker"
            "learning analyst": "learner",
            "You are the critic": "critic", "intake router": "intake", "research-brief analyst": "brief",
            "research planner": "planner", "You are a research worker": "researcher", "fact-checker": "verifier",
            "revision editor": "editor", "report editor": "synthesizer", "report illustrator": "illustrator", "follow-up questions": "qa",
            "case assistant of DiligenceBrief": "copilot",
        }
        for marker, role in markers.items():
            if marker in (instructions or ""):
                return role
        return "unknown"

    # --- Model interface -------------------------------------------------
    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs,
                           tracing, previous_response_id=None, conversation_id=None, prompt=None) -> ModelResponse:
        role = self._role(system_instructions)
        self.calls.append(role)
        self._last_input = input
        users, outs = _split_input(input)
        text = "\n".join(users)
        output = getattr(self, f"_{role}")(text, outs)
        return ModelResponse(output=output, usage=Usage(requests=1, input_tokens=100, output_tokens=50,
                                                         total_tokens=150), response_id=None)

    def stream_response(self, *args, **kwargs):
        return stream_from_response(self, *args, **kwargs)

    # --- scripted roles ----------------------------------------------------
    def _copilot(self, text, outs):
        items = self._last_input if isinstance(self._last_input, list) else []
        last = items[-1] if items else {}
        last = last if isinstance(last, dict) else last.model_dump()
        if last.get("role") == "user":  # a new user turn: act on it
            if "accept" in json.dumps(last.get("content")).lower():
                return self._call("respond_to_checkpoint", {"action": "accept", "text": ""})
            return self._call("get_case_status", {})
        self._n += 1
        return [assistant_message(f"Done. Last tool said: {outs[-1][:80]}", item_id=f"msg_{self._n}")]

    def _intake(self, text, outs):
        if "weather" in text.lower():
            return self._final({"intent": "out_of_scope", "subject": "", "purpose": "", "focus_areas": [],
                                "reply": "I only do organisational due diligence."})
        return self._final({"intent": "new_investigation", "subject": "Acme Water Ltd",
                            "purpose": "potential supplier", "focus_areas": ["litigation"], "reply": ""})

    def _brief(self, text, outs):
        if len(outs) == 0:
            return self._call("web_search", {"query": "Acme Water Ltd", "news": False, "recent": ""})
        if len(outs) == 1:
            return self._call("fetch_page", {"url": ABOUT_URL, "render": False})
        revised = "Reviewer feedback" in text
        return self._final({
            "subject_name": "Acme Water Ltd" + (" (revised)" if revised else ""),
            "entity_type": "listed company", "summary": "Singapore water treatment company.",
            "jurisdiction": "Singapore", "headquarters": "Singapore", "website": "https://acme.example.com",
            "industry": "Water treatment",
            "identifiers": [{"scheme": "SGX", "value": "AWL"}],
            "aliases": [{"name": "AWL", "kind": "ticker", "note": ""}],
            "related_entities": [{"name": "Jane Tan", "relation": "founder", "detail": ""}],
            "history": [{"date": "1989", "event": "Founded"}],
            "key_features": ["Desalination plants"], "initial_red_flags": [],
            "investigation_purpose": "potential supplier", "focus_areas": ["litigation"],
            "proposed_topics": ["litigation history"], "search_terms": ["Acme Water litigation"],
            "is_ambiguous": not revised,
            "candidates": [] if revised else [
                {"name": "Acme Water Ltd (Singapore)", "description": "water treatment", "distinguishing_facts": "SGX: AWL"},
                {"name": "Acme Water Inc (US)", "description": "bottled water", "distinguishing_facts": "Delaware"},
            ],
            "clarifying_questions": [], "source_ids": ["S1", "S99"],
        })

    def _planner(self, text, outs):
        if "Additional questions" in text:
            return self._final({"objective": "extension", "out_of_scope": [], "tasks": [
                {"id": "T1", "title": "Extra question", "dimension": "adverse_media", "question": "Any extra issue?",
                 "rationale": "reviewer asked", "seed_queries": ["Acme extra"], "success_criteria": "x", "priority": "high"},
            ]})
        tasks = [
            {"id": "X", "title": "Litigation", "dimension": "legal_litigation", "question": "Is Acme in litigation?",
             "rationale": "focus", "seed_queries": ["Acme lawsuit"], "success_criteria": "cases listed", "priority": "medium"},
            {"id": "Y", "title": "Ownership", "dimension": "ownership_control", "question": "Who controls Acme?",
             "rationale": "ubo", "seed_queries": ["Acme shareholders"], "success_criteria": "owners", "priority": "high"},
            {"id": "Z", "title": "Duplicate", "dimension": "ownership_control", "question": "Who controls Acme?",
             "rationale": "dup", "seed_queries": [], "success_criteria": "", "priority": "low"},
        ]
        return self._final({"objective": "screen Acme", "tasks": tasks, "out_of_scope": ["tax"]})

    def _researcher(self, text, outs):
        tid = re.search(r"Set task_id to (T\d+)", text).group(1)
        if len(outs) == 0:
            return self._call("web_search", {"query": f"Acme Water {tid}", "news": True, "recent": ""})
        if len(outs) == 1:
            return self._call("fetch_page", {"url": task_url(tid), "render": False})
        sid = re.search(r"archived as (S\d+)", outs[1], flags=re.I).group(1)
        if len(outs) == 2:  # first attempt paraphrases -> must be rejected
            return self._call("record_evidence", {"source_id": sid, "quote": "Acme admitted wrongdoing in court in 2023", "note": "bad"})
        if len(outs) == 3:
            assert "REJECTED" in outs[2]
            return self._call("record_evidence", {"source_id": sid, "quote": task_quote(tid), "note": "disclosure"})
        eid = re.search(r"Recorded (E\d+)", outs[3]).group(1)
        return self._final({
            "task_id": tid, "answer_summary": f"Answer for {tid}.",
            "findings": [
                {"statement": f"Acme disclosed issue {tid} in 2021.", "kind": "allegation", "significance": "high",
                 "risk_flag": True, "confidence": "medium", "evidence_ids": [eid]},
                {"statement": f"Routine fact for {tid}.", "kind": "fact", "significance": "low",
                 "risk_flag": False, "confidence": "high", "evidence_ids": [eid, "E999"]},
                {"statement": "Unsupported claim.", "kind": "fact", "significance": "medium",
                 "risk_flag": False, "confidence": "high", "evidence_ids": []},
            ],
            "gaps": ["none"], "queries_tried": [f"Acme Water {tid}"],
        })

    def _critic(self, text, outs):
        tid = re.search(r"Task (T\d+)", text).group(1)
        self.critic_calls[tid] += 1
        resolved = not (tid == "T1" and self.critic_calls[tid] == 1)
        return self._final({
            "resolved": resolved, "coverage_score": 8 if resolved else 4,
            "evidence_quality": "adequate", "issues": [] if resolved else ["need more"],
            "weak_findings": [], "follow_up_instructions": "" if resolved else "dig deeper",
            "suggested_queries": [],
        })

    def _verifier(self, text, outs):
        ids = re.findall(r"^(F\d+) \(", text, flags=re.M)
        return self._final({"verdicts": [
            {"finding_id": fid, "verdict": "supported", "confidence": "high", "note": "quote matches",
             "additional_evidence_ids": ["E12345"]} for fid in ids
        ]})

    def _synthesizer(self, text, outs):
        section = text.split("## Verified findings")[1]
        ids = re.findall(r"^(F\d+) \(", section, flags=re.M)
        cites = "".join(f"[{i}]" for i in ids)
        revised = "Revision instructions" in text
        return self._final({
            "title": "Due diligence: Acme Water Ltd" + (" (rev)" if revised else ""), "subject": "Acme Water Ltd",
            "overall_risk": "elevated",
            "executive_summary": f"Acme shows elevated risk {cites} and a bogus cite [F999].",
            "key_risks": [{"title": "Disclosed issues", "severity": "high", "description": f"See {cites}",
                           "finding_ids": ids + ["F999"]}],
            "sections": [{"heading": "Legal", "icon": "gavel", "body": f"Details {cites}."},
                         {"heading": "Financial condition", "icon": "not-an-icon", "body": f"Figures {cites}."}],
            "timeline": [{"date": "2021", "event": "Disclosure", "finding_ids": ids[:1]},
                         {"date": "2019-05", "event": "Bond issue", "finding_ids": ids[:1]},
                         {"date": "May 2022", "event": "Lawsuit filed", "finding_ids": ids[:1]}],
            "information_gaps": ["private financials"], "excluded_notes": "",
            "figure_plan": [{"kind": "timeline", "purpose": "show sequence", "section_heading": "timeline",
                             "data_refs": ids[:1]}],
        })

    def _editor(self, text, outs):
        """Route "rewrite" when the instructions say REWRITE; otherwise edit the annotated blocks
        (or the first executive-summary paragraph)."""
        instructions = text.split("## Reviewer instructions")[1] if "## Reviewer instructions" in text else ""
        if "REWRITE" in instructions:
            return self._final({"route": "rewrite", "reason": "restructure requested", "edits": [],
                                "unresolved": [], "summary": ""})
        fid = (re.findall(r"^(F\d+) \(", text.split("## Verified findings")[1], flags=re.M) or [""])[0]
        notes = re.findall(r"^- (N\d+) \[[a-z_]+\] at ([\w.]+)", text, flags=re.M)
        targets = notes or [("", "exec.p1")]
        edits = []
        for nid, block in targets:
            edit = {"block": block, "op": "replace", "text": f"Edited text [{fid}].", "title": "", "severity": "",
                    "date": "", "finding_ids": [fid] if block.startswith("risk.") else [],
                    "annotation_ids": [nid] if nid else []}
            if block.startswith("fig."):
                edit["text"] = "Edited caption."
            edits.append(edit)
        return self._final({"route": "edit", "reason": "local changes", "edits": edits,
                            "unresolved": [], "summary": f"{len(edits)} block(s) edited"})

    def _illustrator(self, text, outs):
        figs = re.findall(r"^(G\d+) \[(\w+)\]", text, flags=re.M)
        if len(outs) == 0:
            return self._call("list_figures", {})
        if len(outs) == 1 and figs:
            return self._call("inspect_figure", {"figure_id": figs[0][0], "focus": ""})
        if len(outs) <= 2:
            return self._call("make_chart", {"kind": "risk_overview", "title": "Risk overview (redrawn)",
                                             "spec_json": "{}"})
        new = re.search(r"Created (G\d+)", outs[2])
        chosen = ([{"figure_id": figs[0][0], "section_heading": "TIMELINE", "caption": "Events [F1].",
                    "alt_text": "Timeline of events"}] if figs else [])
        if new:
            chosen.append({"figure_id": new.group(1), "section_heading": "legal", "caption": "Risk overview.",
                           "alt_text": "Heatmap"})
        chosen.append({"figure_id": "G999", "section_heading": "Legal", "caption": "bogus", "alt_text": ""})
        return self._final({"figures": chosen, "notes": "ok"})

    def _qa(self, text, outs):
        if not outs:
            return self._call("search_library", {"query": "Acme", "limit": 3})
        return [assistant_message("Acme is a water company [S1].")]

    def _learner(self, text, outs):
        proposals = [
            {"kind": "tactic", "scope": "researcher", "title": "Record evidence while reading",
             "content": "Record evidence as soon as a relevant passage has been read.",
             "rationale": "critic issues", "generality": "reusable"},
            {"kind": "preference", "scope": "planner", "title": "Check Acme litigation",  # names the case
             "content": "Always check Acme Water Ltd litigation first.", "rationale": "reviewer",
             "generality": "reusable"},
        ]
        if "Reviewer removed planned tasks" in text:
            proposals.insert(0, {"kind": "preference", "scope": "planner", "title": "Ownership is optional",
                                 "content": "When the purpose is supplier screening, give ownership questions low "
                                            "priority unless the reviewer asks for them.",
                                 "rationale": "the reviewer dropped the ownership task", "generality": "reusable"})
        return self._final({"proposals": proposals})


class FakeProvider(ModelProvider):
    def __init__(self) -> None:
        self.model = FakeModel()

    def get_model(self, model_name: str | None) -> Model:
        return self.model
