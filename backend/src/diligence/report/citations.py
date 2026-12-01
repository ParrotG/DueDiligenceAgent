"""Numeric citations ``[n]`` in report text.

Agents cite references by their case number (``[3]``, ``[3][7]``, ``[3, 7]``, ``[3-5]``). The
published report renumbers them by first appearance (``[1]``, ``[2]`` ...) and prints an
APA-style reference list in that order; the case number stays available to the web UI as
``data-ref`` so a click opens the reference with its excerpts.
"""

from __future__ import annotations

import re
from typing import Iterable

from ..schemas import FigureRecord, FinalReport

# A lone bracketed year ("[2024] SGHC 84", a law-report citation) is not a reference citation.
CITE = re.compile(r"\[(?!(?:1[89]|2[01])\d\d\])(\d{1,4}(?:\s*[,;–-]\s*\d{1,4})*)\](?!\()")
MAX_RANGE = 20


def parse_group(body: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"\s*[,;]\s*", body.strip()):
        if not part:
            continue
        if m := re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)", part):
            a, b = int(m.group(1)), int(m.group(2))
            out.extend(range(a, b + 1) if 0 < b - a <= MAX_RANGE else [a, b])
        elif part.isdigit():
            out.append(int(part))
    return out


def cited_in(text: str) -> list[int]:
    out: list[int] = []
    for m in CITE.finditer(text or ""):
        out.extend(parse_group(m.group(1)))
    return list(dict.fromkeys(out))


def report_citations(report: FinalReport, figures: Iterable[FigureRecord] = ()) -> list[int]:
    """Reference numbers in reading order of the published report (first appearance)."""
    from .blocks import risk_order

    order: list[int] = []

    def add(nums: Iterable[int]) -> None:
        for n in nums:
            if n not in order:
                order.append(n)

    figures = list(figures)

    def figs(section: str) -> None:
        for f in figures:
            if f.section.strip().lower() == section.strip().lower():
                add(cited_in(f.caption))
                add(f.refs)

    add(cited_in(report.executive_summary))
    figs("executive_summary")
    for i in risk_order(report):
        k = report.key_risks[i]
        add(cited_in(k.description))
        add(k.refs)
    figs("key_risks")
    for s in report.sections:
        add(cited_in(s.body))
        figs(s.heading)
    for t in report.timeline:
        add(cited_in(t.event))
        add(t.refs)
    figs("timeline")
    for g in report.information_gaps:
        add(cited_in(g))
    figs("appendix")
    for f in figures:  # figures placed under unknown headings
        add(cited_in(f.caption))
        add(f.refs)
    return order


def renumber(text: str, mapping: dict[int, int]) -> str:
    """Rewrite ``[n]`` groups with display numbers (unknown numbers are dropped)."""
    def repl(m: re.Match) -> str:
        nums = [mapping[n] for n in parse_group(m.group(1)) if n in mapping]
        nums = list(dict.fromkeys(nums))
        return "[" + ", ".join(str(n) for n in sorted(nums)) + "]" if nums else ""

    return CITE.sub(repl, text or "")


def clean_citations(report: FinalReport, allowed: set[int]) -> int:
    """Remove citations of unknown reference numbers (in place). Returns the number removed."""
    removed = 0

    def fix(text: str) -> str:
        nonlocal removed

        def repl(m: re.Match) -> str:
            nonlocal removed
            nums = parse_group(m.group(1))
            keep = [n for n in nums if n in allowed]
            removed += len(nums) - len(keep)
            return "[" + ", ".join(str(n) for n in dict.fromkeys(keep)) + "]" if keep else ""

        return CITE.sub(repl, text)

    report.executive_summary = fix(report.executive_summary)
    for s in report.sections:
        s.body = fix(s.body)
    for k in report.key_risks:
        k.description = fix(k.description)
        before = len(k.refs)
        k.refs = [n for n in dict.fromkeys(k.refs) if n in allowed]
        removed += before - len(k.refs)
    for t in report.timeline:
        t.event = fix(t.event)
        t.refs = [n for n in dict.fromkeys(t.refs) if n in allowed]
    report.information_gaps = [fix(g) for g in report.information_gaps]
    return removed
