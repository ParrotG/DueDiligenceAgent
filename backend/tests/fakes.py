"""Deterministic offline stand-ins for the LLM and the web.

``FakeModel`` recognises the agent role from its system prompt and plays a fixed, plausible
script (tool calls, then structured output). It lets the full multi-agent workflow run in tests
without network access or API keys.

Script of a case: the clarify agent profiles Acme and proposes two questions; the supervisor
spawns one research task per open question, waits, then answers the questions, records a claim
and finishes; the reviewer blocks the first finish request (one blocking comment, plus a
non-blocking question to the user) and accepts the second; the writer asks the illustrator for a
timeline and writes a report citing the references.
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
    "Its shares trade on SGX under the code AWL. Revenue was SGD 812.4 million in FY2021 and "
    "SGD 640.0 million in FY2022."
)
ABOUT_LINKS = [{"url": "https://acme.example.com/investors", "text": "Investor relations"},
               {"url": "https://acme.example.com/annual-report-2022.pdf", "text": "Annual report 2022"},
               {"url": "https://twitter.com/acme", "text": "Twitter"}]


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
    links: list[dict] = []
    if url == ABOUT_URL:
        title, text, links = "About Acme Water", ABOUT_TEXT, ABOUT_LINKS
    elif m := re.search(r"acme-(t\d+)$", url):
        tid = m.group(1).upper()
        title, text = f"Acme news {tid}", task_text(tid)
    else:
        raise FetchError(f"HTTP 404 for {url}")
    return FetchedDocument(
        url=url, final_url=url, status=200, title=title, site="", published="2021-05-01", author=None,
        text=text, method="httpx", content_type="text/html",
        fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), links=list(links),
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


def ref_numbers(text: str) -> list[int]:
    """Reference numbers listed in a digest ("[3] Title — ...")."""
    return [int(n) for n in re.findall(r"^\s*\[(\d+)\] ", text, flags=re.M)]


SCOPE = {
    "subject_name": "Acme Water Ltd", "entity_type": "listed company", "summary": "Singapore water treatment company.",
    "jurisdiction": "Singapore", "headquarters": "Singapore", "website": "https://acme.example.com",
    "industry": "Water treatment", "identifiers": [{"scheme": "SGX", "value": "AWL"}],
    "aliases": [{"name": "AWL", "kind": "ticker", "note": ""}],
    "related_entities": [{"name": "Jane Tan", "relation": "founder", "detail": ""},
                         {"name": "Acme Holdings", "relation": "parent", "detail": "62%"}],
    "history": [{"date": "1989", "event": "Founded"}], "purpose": "potential supplier",
    "key_signals": ["revenue fell in FY2022"],
    "questions": [
        {"id": "Q1", "question": "Is Acme Water involved in material litigation since 2019?", "why": "supplier risk"},
        {"id": "Q2", "question": "Who ultimately controls Acme Water?", "why": "counterparty identity"},
    ],
    "is_ambiguous": True, "candidates": [
        {"name": "Acme Water Ltd (Singapore)", "description": "water treatment", "distinguishing_facts": "SGX: AWL"},
        {"name": "Acme Water Inc (US)", "description": "bottled water", "distinguishing_facts": "Delaware"}],
    "source_ids": ["S1", "S99"],
}


class FakeModel(Model):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.review_calls = 0
        self.asked_user = False
        self.counts: dict[str, int] = defaultdict(int)
        self._n = 0
        self._last_input = None
        self.research_hook = None      # optional callable(task_id, outs) -> output list or None
        self.learn = False             # the editor nominates the reviewer's wish as a lesson
        self.cut_off = False           # the writer's draft stops mid-sentence (output limit)
        self.instructions: dict[str, str] = {}   # last system prompt per role

    # --- helpers --------------------------------------------------------
    def _call(self, name: str, args: dict) -> list:
        self._n += 1
        return [function_call(name, args, call_id=f"call_{self._n}")]

    def _final(self, obj: dict) -> list:
        self._n += 1
        return [assistant_message(json.dumps(obj), item_id=f"msg_{self._n}")]

    @staticmethod
    def _role(instructions: str) -> str:
        markers = {
            "You are the clarify agent": "clarify", "You are the supervisor": "supervisor",
            "You are a research agent": "researcher", "You are the reviewer": "reviewer",
            "revision editor": "editor", "You are the report writer": "synthesizer",
            "report illustrator": "illustrator", "case assistant of DiligenceBrief": "copilot",
            "You are the memory curator": "curator", "You are the request guardrail": "guardrail",
            "You complete a due-diligence report draft": "completer",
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
        self.instructions[role] = system_instructions or ""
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

    def _clarify(self, text, outs):
        if len(outs) == 0:
            return self._call("web_search", {"query": "Acme Water Ltd", "news": False, "recent": ""})
        if len(outs) == 1:
            return self._call("fetch_page", {"url": ABOUT_URL, "render": False})
        replied = text.count("User:") > 1
        scope = json.loads(json.dumps(SCOPE))
        if replied:
            scope["is_ambiguous"] = False
            scope["candidates"] = []
        return self._final({
            "message": "Acme Water Ltd is an SGX-listed water treatment company. I assume you assess it as a "
                       "supplier." + ("" if replied else " Which Acme do you mean?"),
            "questions_for_user": [] if replied else ["Do you mean the Singapore-listed Acme Water Ltd?"],
            "scope": scope,
        })

    def _supervisor(self, text, outs):
        self.counts["supervisor"] += 1
        tasks = re.findall(r"^(T\d+) \[(\w+)\]", text, flags=re.M)
        open_qs = re.findall(r"^(Q\d+) \[open", text, flags=re.M)
        open_reviews = re.findall(r"^(V\d+) \[", text.split("## Open review comments")[1].split("##")[0], flags=re.M) \
            if "## Open review comments" in text else []
        claims = re.findall(r"^(C\d+) ", text, flags=re.M)
        refs = [int(n) for n in re.findall(r"\[(\d+)\]", text)]
        ref = refs[0] if refs else 1
        actions: list[tuple[str, dict]] = []
        nxt = "wait"
        active = [t for t, s in tasks if s in ("pending", "running")]
        covered = set(re.findall(r"Research (Q\d+) about", text))
        uncovered = [q for q in open_qs if q not in covered]
        if uncovered:
            for q in uncovered:
                actions.append(("spawn_research", {"question": f"Research {q} about Acme Water", "guidance": "check "
                                                   "filings and news", "question_ids": [q], "claim_ids": [],
                                                   "follow_up_of": ""}))
        elif not active:
            for q in open_qs:
                actions.append(("set_answer", {"question_id": q, "status": "answered", "answer": f"Answer to {q} [{ref}].",
                                               "confidence": "medium", "missing": ""}))
            if not claims:
                actions.append(("record_claim", {"kind": "conclusion", "statement": f"Acme disclosed issues [{ref}].",
                                                 "reasoning": "disclosed in the annual report", "support": [ref, 999],
                                                 "counter": [], "status": "supported", "confidence": "medium",
                                                 "impact": "high", "question_ids": ["Q1"], "claim_id": ""}))
            for v in open_reviews:
                actions.append(("respond_review", {"review_id": v, "status": "addressed", "response": "checked"}))
            nxt = "finish"
        if len(outs) < len(actions):
            name, args = actions[len(outs)]
            return self._call(name, args)
        return self._final({"summary": f"{len(actions)} action(s)", "plan": "answer the questions", "next": nxt})

    def _researcher(self, text, outs):
        tid = re.search(r"Task (T\d+):", text).group(1)
        if self.research_hook is not None:
            out = self.research_hook(tid, outs)
            if out is not None:
                return out
        if len(outs) == 0:
            return self._call("web_search", {"query": f"Acme Water {tid}", "news": True, "recent": ""})
        if len(outs) == 1:
            return self._call("fetch_page", {"url": task_url(tid), "render": False})
        sid = re.search(r"archived as (S\d+)", outs[1], flags=re.I).group(1)
        if len(outs) == 2:  # first attempt paraphrases -> must be rejected
            return self._call("record_reference", {"source_id": sid, "quotes": ["Acme admitted wrongdoing in court in 2023"],
                                                   "assessment": "news report", "reliability": "medium",
                                                   "primary": False})
        if len(outs) == 3:
            assert "REJECTED" in outs[2]
            return self._call("record_reference", {
                "source_id": sid, "quotes": [task_quote(tid)], "note": "disclosure", "summary": "",
                "assessment": "Reuters report citing regulators; secondary but consistent with the filing.",
                "reliability": "high", "primary": False})
        n = re.search(r"reference \[(\d+)\]", outs[3]).group(1)
        return self._final({"answer": f"Acme disclosed issue {tid} [{n}].", "confidence": "medium",
                            "leads": [{"lead": "Acme Holdings", "why": "parent company"}],
                            "open_issues": [], "queries_tried": [f"Acme Water {tid}"]})

    def _reviewer(self, text, outs):
        self.review_calls += 1 if not outs else 0
        if not self.asked_user and not outs:
            self.asked_user = True
            return self._call("ask_user", {"question": "Is the parent company in scope?",
                                           "default_assumption": "yes"})
        open_v = re.findall(r"^(V\d+) \[", text.split("## Open review comments")[1].split("\n## ")[0], flags=re.M)
        earlier = "## Earlier comments" in text
        if not open_v and not earlier:
            return self._final({"progress_note": "Litigation and control are being checked.",
                                "items": [{"target": "C1", "kind": "alternative", "comment": "Could be another Acme.",
                                           "suggestion": "check the SGX code", "blocking": True}],
                                "resolved_reviews": [], "ready": False})
        return self._final({"progress_note": "The evidence supports the conclusions.", "items": [],
                            "resolved_reviews": open_v, "ready": True})

    def _synthesizer(self, text, outs):
        refs = ref_numbers(text.split("## References")[1]) if "## References" in text else []
        cites = "".join(f"[{n}]" for n in refs)
        if len(outs) == 0:
            return self._call("make_figures", {
                "requests": [{"kind": "timeline", "purpose": "sequence of events", "section_heading": "Legal",
                              "refs": refs[:1]}],
                "headings": ["Legal", "Financial condition"], "title": "Due diligence: Acme Water Ltd"})
        revised = "Revision instructions" in text
        if self.cut_off:
            return self._final({
                "storyline": "", "title": 'Due diligence: Acme Water Ltd"', "subject": "Acme Water Ltd",
                "overall_risk": "elevated", "executive_summary": f"Acme shows elevated risk {cites}.",
                "key_risks": [], "sections": [{"heading": "Legal", "icon": "gavel",
                                               "body": f"Details {cites}. Management excludes the losses from its"}],
                "timeline": [], "information_gaps": [], "excluded_notes": ""})
        return self._final({
            "storyline": "Elevated risk because of disclosed issues.",
            "title": "Due diligence: Acme Water Ltd" + (" (rev)" if revised else ""), "subject": "Acme Water Ltd",
            "overall_risk": "elevated",
            "executive_summary": f"Acme shows elevated risk {cites} and a bogus cite [999].",
            "key_risks": [{"title": "Disclosed issues", "severity": "high", "description": f"See {cites}",
                           "refs": refs + [999]},
                          {"title": "Unclear ownership", "severity": "unverified",
                           "description": "The ultimate owner could not be verified.", "refs": []}],
            "sections": [{"heading": "Legal", "icon": "gavel", "body": f"Details {cites}."},
                         {"heading": "Financial condition", "icon": "not-an-icon", "body": f"Figures {cites}."}],
            "timeline": [{"date": "2021", "event": "Disclosure", "refs": refs[:1]},
                         {"date": "2019-05", "event": "Bond issue", "refs": refs[:1]},
                         {"date": "May 2022", "event": "Lawsuit filed", "refs": refs[:1]}],
            "information_gaps": ["Private financials: not public; request audited accounts."], "excluded_notes": "",
        })

    def _completer(self, text, outs):
        assert "excludes the losses from its" in text and "## References" in text
        return self._final({"last_section_ending": "headline profit [1].",
                            "timeline": [{"date": "2021", "event": "Disclosure", "refs": [1]}],
                            "information_gaps": ["Ownership: not verified before the budget stop."],
                            "excluded_notes": ""})

    def _editor(self, text, outs):
        """Route "rewrite" when the instructions say REWRITE; otherwise edit the annotated blocks
        (or the first executive-summary paragraph)."""
        if "## Render check after your edits" in text:   # render-fix round: rebuild broken tables
            blocks = dict.fromkeys(re.findall(r"^- ([\w.]+): .*table", text, flags=re.M))
            edits = [{"block": b, "op": "replace", "text": "| Year | Revenue |\n| --- | ---: |\n| 2022 | 10 |",
                      "title": "", "severity": "", "date": "", "refs": [], "annotation_ids": []} for b in blocks]
            return self._final({"route": "edit", "reason": "render fixes", "edits": edits, "unresolved": [],
                                "summary": f"{len(edits)} table(s) fixed"})
        instructions = text.split("## Reviewer instructions")[1] if "## Reviewer instructions" in text else ""
        if self.learn and not outs and instructions.strip():
            wish = instructions.strip().splitlines()[0].strip()
            return self._call("note_lesson", {"kind": "preference", "text": f"Follow the reviewer's wish: {wish}",
                                              "why": "asked in a revision", "roles": ["synthesizer", "editor"],
                                              "applies_to": "any_case", "user_quote": wish,
                                              "example_before": "Acme shows elevated risk because of disclosed "
                                                                "issues, an unclear owner and falling revenue.",
                                              "example_after": "Elevated risk: disclosed issues [1]."})
        if "REWRITE" in instructions:
            return self._final({"route": "rewrite", "reason": "restructure requested", "edits": [],
                                "unresolved": [], "summary": ""})
        ref = (ref_numbers(text.split("## References")[1]) or [1])[0]
        notes = re.findall(r"^- (N\d+) \[[a-z_]+\] at ([\w.]+)", text, flags=re.M)
        targets = notes or [("", "exec.p1")]
        edits = []
        for nid, block in targets:
            edit = {"block": block, "op": "replace", "text": f"Edited text [{ref}].", "title": "", "severity": "",
                    "date": "", "refs": [ref] if block.startswith("risk.") else [],
                    "annotation_ids": [nid] if nid else []}
            if block.startswith("fig."):
                edit["text"] = "Edited caption."
            edits.append(edit)
        return self._final({"route": "edit", "reason": "local changes", "edits": edits,
                            "unresolved": [], "summary": f"{len(edits)} block(s) edited"})

    def _illustrator(self, text, outs):
        refs = ref_numbers(text.split("## Referenced excerpts")[1]) if "## Referenced excerpts" in text else []
        ref = refs[0] if refs else 1
        if len(outs) == 0:
            return self._call("list_figures", {})
        if len(outs) == 1:
            spec = {"events": [{"date": "2019-05", "label": "Bond issue", "refs": [ref]},
                               {"date": "2021", "label": "Disclosure", "refs": [ref]},
                               {"date": "2022-05", "label": "Lawsuit", "refs": [ref]}]}
            return self._call("make_chart", {"kind": "timeline", "title": "Key events", "spec_json": json.dumps(spec)})
        new = re.search(r"Created (G\d+)", outs[1])
        if len(outs) == 2 and new:
            return self._call("inspect_figure", {"figure_id": new.group(1), "focus": ""})
        chosen = []
        if new:
            chosen.append({"figure_id": new.group(1), "section_heading": "legal", "caption": f"Events [{ref}].",
                           "alt_text": "Timeline of events"})
        chosen.append({"figure_id": "G999", "section_heading": "Legal", "caption": "bogus", "alt_text": ""})
        return self._final({"figures": chosen, "notes": "ok"})


    def _guardrail(self, text, outs):
        """Request classifier: personal-life requests and non-investigation tasks are refused."""
        low = text.lower()
        if any(w in low for w in ("neighbour", "girlfriend", "boyfriend", "my landlord")):
            return self._final({"category": "private_individual", "decision": "refuse",
                                "reason": "This concerns a private person, not an organisation."})
        if any(w in low for w in ("poem", "homework", "recipe")):
            return self._final({"category": "off_topic", "decision": "allow",  # the code enforces the refusal
                                "reason": "DiligenceBrief investigates organisations; ask about a company."})
        return self._final({"category": "organisation_due_diligence", "decision": "allow", "reason": ""})

    def _curator(self, text, outs):
        """File every nomination: SKIP in the text -> skip; a nomination repeating an existing lesson's
        text -> update; otherwise add (global when meant for any case; explicit when the user said
        "from now on")."""
        existing = dict((t.strip(), lid) for lid, t in re.findall(r"^(L\d+) \[.*\n  (.*?)(?: \|.*)?$", text, flags=re.M))
        decisions = []
        for block in re.split(r"^- Nomination ", text, flags=re.M)[1:]:
            nid = int(re.match(r"(\d+)", block).group(1))
            body = re.search(r"Text: (.*)", block).group(1).strip()
            quote = (re.search(r'User quote: "(.*)"', block) or [None, ""])[1]
            if "SKIP" in body:
                decisions.append({"notes": [nid], "action": "skip", "reason": "not useful"})
                continue
            decisions.append({
                "notes": [nid], "action": "update" if body in existing else "add", "target": existing.get(body, ""),
                "merge_from": [], "kind": "preference" if quote else "lesson",
                "scope": "global" if "any case" in block.split("\n")[0] else "case",
                "roles": re.search(r"suggested for ([^,]+(?:, [a-z]+)*)", block).group(1).split(", "),
                "text": body, "when": "", "why": "noted by an agent", "user_quote": quote,
                "explicit": "from now on" in quote.lower(), "reason": "useful"})
        return self._final({"decisions": decisions, "summary": f"{len(decisions)} decision(s)"})


class FakeProvider(ModelProvider):
    def __init__(self) -> None:
        self.model = FakeModel()

    def get_model(self, model_name: str | None) -> Model:
        return self.model


SYNONYMS = {"income": "revenue", "sales": "revenue", "turnover": "revenue", "lawsuit": "litigation",
            "sued": "litigation", "writ": "litigation", "auditor": "audit", "auditors": "audit", "kpmg": "audit"}


class FakeEmbedder:
    """Deterministic stand-in for an embedding model: hashed bag of (normalised) words."""

    model = "fake-embedding"

    def __init__(self, dims: int = 512):
        self.dims = dims
        self.calls = 0

    async def embed(self, texts, *, case_id=None):
        import hashlib

        import numpy as np

        self.calls += 1
        out = []
        for t in texts:
            v = np.zeros(self.dims, dtype=np.float32)
            for w in re.findall(r"[a-z]+", t.lower()):
                w = SYNONYMS.get(w, w)
                if len(w) > 3:
                    v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dims] += 1.0
            out.append(v.tolist())
        return out
