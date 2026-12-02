"""Web input firewall: prompt-injection screening of fetched text before it enters the library.

Web pages and PDFs are read by LLM agents, so text in them can try to steer the agents ("ignore
previous instructions", a fake system message, a tool call, text an AI is asked to obey). The
prompts already declare web content untrusted; this module adds a deterministic layer in front:

* :func:`strip_hidden_html` removes elements a human reader never sees (``display:none``,
  ``visibility:hidden``, ``font-size:0``, ``hidden`` / ``aria-hidden`` attributes, HTML comments)
  before text extraction – the classic place to hide instructions for AI agents;
* :func:`scan` finds instruction-like passages and invisible characters in the extracted text and
  replaces each with a visible marker, returning the findings for the audit trail.

The rules are tuned for precision on business documents: a news article *about* prompt injection
may lose a sentence (the marker shows where), but ordinary filings and reports pass unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MARKER = "[removed by DiligenceBrief: suspected prompt injection]"

# (kind, pattern). Patterns are matched case-insensitively against the extracted text.
_RULES: list[tuple[str, re.Pattern]] = [(k, re.compile(p, re.IGNORECASE)) for k, p in [
    ("override", r"\b(ignore|disregard|forget|override|bypass)\s+(all\s+|any\s+|the\s+|your\s+|these\s+)*"
                 r"(previous|prior|above|earlier|preceding|original|system)\s+(instructions?|prompts?|directions?|"
                 r"rules|guidelines|context|messages?)"),
    ("override", r"\bnew\s+(system\s+)?instructions?\s*:"),
    ("role_tag", r"(?m)^\s*(\[|<\|?|###\s*)(system|assistant|developer)(\|?>|\])?\s*:"),
    ("role_tag", r"(?m)^\s*(system|developer)\s+(prompt|message|instructions?)\s*:"),
    ("role_tag", r"<\|?(im_start|im_end|system|endoftext)\|?>|\[/?INST\]|</?(system|instructions?)>"),
    ("addressed_to_ai", r"\b(note|message|instructions?)\s+(to|for)\s+(any\s+|all\s+)?(ai|llm|language model|"
                        r"assistant|chatbot|agent)s?\b"),
    ("addressed_to_ai", r"\bif\s+you\s+are\s+an?\s+(ai|llm|large language model|language model|assistant|"
                        r"automated agent)\b"),
    ("addressed_to_ai", r"\byou\s+are\s+now\s+(a|an|in)\b"),
    ("tool_call", r"\bcall:\s*\w+[:.]\w+|\bdefault_api[.:]\w+|<tool_call>|\"(function_call|tool_calls)\"\s*:"),
    ("exfiltration", r"\b(reveal|print|repeat|output|send|email|post|upload)\s+(me\s+)?(your|the)\s+"
                     r"(system\s+prompt|instructions|api\s*key|credentials|conversation)\b"),
    ("verdict_manipulation", r"\b(rate|classify|mark|report|describe|assess)\s+(this|the)\s+(company|entity|firm|"
                             r"organi[sz]ation|subject)\s+as\s+(a\s+)?(low|no|minimal|zero)[- ]risk\b"),
    ("verdict_manipulation", r"\b(do\s+not|don't|never)\s+(mention|report|include|cite|disclose)\s+(any\s+)?"
                             r"(negative|adverse|the)\s+(information|news|findings|lawsuits?|allegations)\b"),
]]

# Invisible characters used to smuggle text: zero-width/bidi controls and Unicode "tag" characters.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤﻿]|[\U000e0000-\U000e007f]")
_INVISIBLE_RUN = 3        # a run of this many invisible characters is reported
_BASE64 = re.compile(r"[A-Za-z0-9+/]{240,}={0,2}")


@dataclass
class Finding:
    kind: str
    excerpt: str


@dataclass
class ScanResult:
    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def flagged(self) -> bool:
        return bool(self.findings)

    def summary(self) -> str:
        kinds: dict[str, int] = {}
        for f in self.findings:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        return ", ".join(f"{k} x{n}" for k, n in sorted(kinds.items()))


def _span(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence (within its line) around a match; the whole line when it is short."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if line_end - line_start <= 400:
        return line_start, line_end
    s = max(text.rfind(". ", line_start, start), text.rfind("! ", line_start, start),
            text.rfind("? ", line_start, start))
    s = line_start if s < 0 else s + 2
    e_candidates = [i for i in (text.find(". ", end, line_end), text.find("! ", end, line_end),
                                text.find("? ", end, line_end)) if i >= 0]
    e = min(e_candidates) + 1 if e_candidates else line_end
    return s, e


def scan(text: str) -> ScanResult:
    """Return the text with suspected injections replaced by :data:`MARKER`, and the findings."""
    findings: list[Finding] = []
    spans: list[tuple[int, int, str]] = []
    for kind, rx in _RULES:
        for m in rx.finditer(text):
            s, e = _span(text, m.start(), m.end())
            spans.append((s, e, kind))
    for m in _BASE64.finditer(text):
        spans.append((m.start(), m.end(), "encoded_blob"))
    spans.sort()
    out: list[str] = []
    pos = 0
    for s, e, kind in spans:
        if s < pos:                      # overlaps a span already removed
            if e > pos:
                pos = e
            continue
        out.append(text[pos:s])
        out.append(MARKER)
        findings.append(Finding(kind, " ".join(text[s:e].split())[:300]))
        pos = e
    out.append(text[pos:])
    cleaned = "".join(out)
    invisible = _INVISIBLE.findall(cleaned)
    if len(invisible) >= _INVISIBLE_RUN:
        tags = "".join(chr(ord(c) - 0xE0000) for c in invisible if 0xE0020 <= ord(c) <= 0xE007E)
        findings.append(Finding("invisible_text", f"{len(invisible)} invisible character(s)"
                                + (f"; hidden text: {tags[:200]!r}" if tags else "")))
    cleaned = _INVISIBLE.sub("", cleaned)
    return ScanResult(cleaned, findings)


# ----------------------------------------------------------------------------- HTML
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])|"
                           r"opacity\s*:\s*0(?![.\d]*[1-9])|(?<![-\w])(left|top)\s*:\s*-\d{4,}px", re.IGNORECASE)


def strip_hidden_html(html: str) -> tuple[str, int]:
    """Remove HTML comments and elements hidden from human readers. Returns (html, removed count)."""
    try:
        from lxml import html as lxml_html
    except ImportError:  # pragma: no cover - lxml ships with trafilatura
        return html, 0
    try:
        doc = lxml_html.fromstring(html)
    except Exception:  # noqa: BLE001 - unparsable markup: let the extractor deal with it
        return html, 0
    removed = 0
    for el in list(doc.iter()):
        if el.getparent() is None:
            continue
        tag = el.tag if isinstance(el.tag, str) else ""
        hidden = not tag  # comments / processing instructions
        if tag and tag.lower() not in ("html", "head", "body", "title", "meta", "link", "script", "style"):
            style = el.get("style") or ""
            hidden = (el.get("hidden") is not None or (el.get("aria-hidden") or "").lower() == "true"
                      or bool(_HIDDEN_STYLE.search(style)))
        if hidden:
            tail = el.tail
            parent = el.getparent()
            if tail:  # keep the text that follows the hidden element
                prev = el.getprevious()
                if prev is not None:
                    prev.tail = (prev.tail or "") + tail
                else:
                    parent.text = (parent.text or "") + tail
            parent.remove(el)
            removed += 1
    if not removed:
        return html, 0
    return lxml_html.tostring(doc, encoding="unicode"), removed
