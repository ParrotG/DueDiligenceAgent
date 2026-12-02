"""Annotatable report blocks: one numbering shared by the HTML view and local edits.

The HTML report gives every annotatable element a ``data-block`` id. This module owns that
numbering for the parts that come from :class:`~diligence.schemas.FinalReport`, so that the
editor agent's :class:`~diligence.schemas.BlockEdit` list can be applied deterministically:

* ``cover.title``           report title
* ``exec.pN`` / ``sK.pN``    N-th paragraph, list item or table of the executive summary / section K
* ``risk.N``                N-th key risk in display order (by severity, stable)
* ``tl.N`` / ``gap.N``       timeline entry / information gap
* ``fig.G#``                caption of a selected figure (a figure record, not report text)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..schemas import BlockEdit, FigureRecord, FinalReport, KeyRisk, TimelineEntry, tidy_title

LIST_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_HEADING = re.compile(r"^#{2,4}\s+(.*)")
# GFM table: a header row, a delimiter row (| --- | :--: |) and body rows.
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_DELIM = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_DELIM_RUN = re.compile(r"\|(?:\s*:?-{3,}:?\s*\|)+")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "unverified": 3}
_BLOCK = re.compile(r"^(?:(cover)\.title|(exec)\.p(\d+)|s(\d+)\.p(\d+)|(risk|tl|gap)\.(\d+)|fig\.(G\d+))$")


# ----------------------------------------------------------------------------- markdown
@dataclass
class Unit:
    n: int                 # block number within the field (0 = inserted, not numbered yet)
    text: str
    marker: str = ""       # list items: "- ", "1. " ...


@dataclass
class MdBlock:
    kind: str              # "para" | "list" | "table" (one unit: the table's Markdown rows)
    heading: str = ""      # raw heading line of a paragraph block ("### Sub-heading")
    units: list[Unit] = field(default_factory=list)


def split_row(line: str) -> list[str]:
    """Cells of a Markdown table row (``\\|`` is a literal pipe)."""
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", body)]


def is_table(text: str) -> bool:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return len(lines) >= 2 and _TABLE_ROW.match(lines[0]) is not None and _TABLE_DELIM.match(lines[1]) is not None


def table_rows(text: str) -> tuple[list[str], list[list[str]]]:
    """``(header cells, body rows)`` of a Markdown table; rows are padded/cut to the header width."""
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    header = split_row(lines[0])
    rows = []
    for ln in lines[2:]:
        cells = split_row(ln)
        rows.append((cells + [""] * len(header))[:len(header)])
    return header, rows


def recover_table(text: str) -> str | None:
    """Rebuild a table whose rows were joined into one line (``| a | b | |---|---| | 1 | 2 |``),
    as earlier versions stored them. None if ``text`` is not such a table."""
    t = " ".join((text or "").split())
    m = _DELIM_RUN.search(t)
    if not t.startswith("|") or not t.endswith("|") or m is None:
        return None
    ncols = m.group(0).count("|") - 1
    tokens = [c.strip() for c in t[1:-1].split("|")]
    if ncols < 1 or (len(tokens) + 1) % (ncols + 1):
        return None
    rows = []
    for k in range(0, len(tokens) + 1, ncols + 1):
        rows.append(tokens[k:k + ncols])
        if k + ncols < len(tokens) and tokens[k + ncols]:  # rows must be separated by "| |"
            return None
    if len(rows) < 2 or not all(re.fullmatch(r":?-{3,}:?", c) for c in rows[1]):
        return None
    return "\n".join("| " + " | ".join(r) + " |" for r in rows)


def _segments(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Split the lines of one blank-line separated chunk into ("table", rows) and ("text", lines)."""
    out: list[tuple[str, list[str]]] = []
    i = 0
    while i < len(lines):
        if _TABLE_ROW.match(lines[i]) and i + 1 < len(lines) and _TABLE_DELIM.match(lines[i + 1]):
            j = i + 2
            while j < len(lines) and "|" in lines[j] and not _HEADING.match(lines[j]):
                j += 1
            out.append(("table", [ln.strip() for ln in lines[i:j]]))
            i = j
            continue
        if out and out[-1][0] == "text" and not _HEADING.match(lines[i]):
            out[-1][1].append(lines[i])
        else:
            out.append(("text", [lines[i]]))
        i += 1
    return out


def parse_markdown(text: str) -> list[MdBlock]:
    """Split the report Markdown subset into numbered units (paragraphs, list items, tables)."""
    blocks: list[MdBlock] = []
    n = 0
    for raw in re.split(r"\n\s*\n", (text or "").strip()):
        for kind, lines in _segments([ln for ln in raw.splitlines() if ln.strip()]):
            if kind == "table":
                n += 1
                blocks.append(MdBlock("table", units=[Unit(n, "\n".join(lines))]))
                continue
            if all(LIST_ITEM.match(ln) for ln in lines):
                units = []
                for ln in lines:
                    n += 1
                    m = LIST_ITEM.match(ln)
                    units.append(Unit(n, ln[m.end():], ln[:m.end()].strip() + " "))
                blocks.append(MdBlock("list", units=units))
                continue
            heading = ""
            if _HEADING.match(lines[0]):
                heading, lines = lines[0].strip(), lines[1:]
            units = []
            if lines:
                n += 1
                joined = " ".join(ln.strip() for ln in lines)
                if (table := recover_table(joined)) is not None:
                    if heading:
                        blocks.append(MdBlock("para", heading, []))
                    blocks.append(MdBlock("table", units=[Unit(n, table)]))
                    continue
                units.append(Unit(n, joined))
            blocks.append(MdBlock("para", heading, units))
    return blocks


def heading_text(raw: str) -> str:
    m = _HEADING.match(raw)
    return m.group(1).strip() if m else raw.strip()


def render_markdown(blocks: list[MdBlock]) -> str:
    out: list[str] = []
    for b in blocks:
        if b.kind == "list":
            if b.units:
                out.append("\n".join(u.marker + " ".join(u.text.split()) for u in b.units))
            continue
        if b.kind == "table":
            out += [u.text.strip() for u in b.units if u.text.strip()]
            continue
        lines = ([b.heading] if b.heading else []) + [u.text.strip() for u in b.units if u.text.strip()]
        if lines:
            out.append("\n".join(lines))
    return "\n\n".join(out)


def markdown_units(text: str) -> list[Unit]:
    return [u for b in parse_markdown(text) for u in b.units]


# ----------------------------------------------------------------------------- listing
def risk_order(report: FinalReport) -> list[int]:
    """Indexes into ``report.key_risks`` in display order (``risk.1`` = first)."""
    return sorted(range(len(report.key_risks)), key=lambda i: SEVERITY_ORDER.get(report.key_risks[i].severity, 3))


def report_listing(report: FinalReport, figures: list[FigureRecord] | None = None) -> list[tuple[str, str]]:
    """``(block id, text)`` for every annotatable block, in reading order."""
    rows: list[tuple[str, str]] = [("cover.title", report.title)]
    rows += [(f"exec.p{u.n}", u.text) for u in markdown_units(report.executive_summary)]
    for idx_no, i in enumerate(risk_order(report), 1):
        k = report.key_risks[i]
        rows.append((f"risk.{idx_no}", f"{k.title} | severity {k.severity} | {k.description} | "
                                        f"refs: {''.join(f'[{n}]' for n in k.refs) or '-'}"))
    for si, s in enumerate(report.sections, 1):
        rows.append((f"s{si}", f"## {s.heading}"))
        rows += [(f"s{si}.p{u.n}", u.text) for u in markdown_units(s.body)]
    for n, t in enumerate(report.timeline, 1):
        rows.append((f"tl.{n}", f"{t.date} | {t.event} | refs: {''.join(f'[{x}]' for x in t.refs) or '-'}"))
    rows += [(f"gap.{n}", g) for n, g in enumerate(report.information_gaps, 1)]
    for f in figures or []:
        rows.append((f"fig.{f.id}", f"[{f.kind}, in '{f.section}'] {f.title}: {f.caption}"))
    return rows


def block_text(report: FinalReport, block: str, figures: list[FigureRecord] | None = None) -> str:
    return dict(report_listing(report, figures)).get(block, "")


# ----------------------------------------------------------------------------- edits
@dataclass
class EditResult:
    report: FinalReport
    captions: dict[str, str] = field(default_factory=dict)      # figure id -> new caption
    dropped_figures: set[str] = field(default_factory=set)
    applied: list[BlockEdit] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _edit_markdown(text: str, edits: list[tuple[int, BlockEdit]], problems: list[str]) -> tuple[str, list]:
    blocks = parse_markdown(text)
    units = {u.n: (b, u) for b in blocks for u in b.units}
    done = []
    inserts: dict[int, list[str]] = {}
    for n, e in edits:
        if n not in units:
            problems.append(f"{e.block}: no such paragraph")
            continue
        block, unit = units[n]
        if e.op == "replace":
            if not e.text.strip():
                problems.append(f"{e.block}: replace without text")
                continue
            unit.text = " ".join(e.text.split()) if block.kind == "list" else e.text.strip()
        elif e.op == "delete":
            unit.text = ""
        else:
            if not e.text.strip():
                problems.append(f"{e.block}: insert without text")
                continue
            inserts.setdefault(n, []).append(e.text.strip())
        done.append(e)
    out: list[MdBlock] = []
    for b in blocks:
        if b.kind == "list":
            items = []
            for u in b.units:
                if u.text.strip():
                    items.append(u)
                items += [Unit(0, " ".join(t.split()), u.marker) for t in inserts.get(u.n, [])]
            out.append(MdBlock("list", units=items))
            continue
        out.append(MdBlock(b.kind, b.heading, [u for u in b.units if u.text.strip()]))
        for u in b.units:
            out += [MdBlock("para", units=[Unit(0, t)]) for t in inserts.get(u.n, [])]
    return render_markdown(out), done


def apply_edits(report: FinalReport, edits: list[BlockEdit], figures: list[FigureRecord] | None = None,
                allowed_refs: set[int] | None = None) -> EditResult:
    """Apply block edits to a copy of ``report``. Blocks without an edit stay byte-identical."""
    rep = report.model_copy(deep=True)
    res = EditResult(rep)
    fig_ids = {f.id for f in figures or []}
    allowed = allowed_refs

    def ids(values: list[int]) -> list[int]:
        return [int(v) for v in dict.fromkeys(values) if allowed is None or int(v) in allowed]

    md: dict[str, list[tuple[int, BlockEdit]]] = {}
    items: dict[str, dict[int, list[BlockEdit]]] = {"risk": {}, "tl": {}, "gap": {}}
    for e in edits:
        m = _BLOCK.match(e.block.strip())
        if not m:
            res.problems.append(f"{e.block}: not an editable block")
            continue
        if m.group(1):
            if e.op == "replace" and e.text.strip():
                rep.title = tidy_title(e.text)
                res.applied.append(e)
            else:
                res.problems.append(f"{e.block}: the title can only be replaced")
        elif m.group(2):
            md.setdefault("exec", []).append((int(m.group(3)), e))
        elif m.group(4):
            md.setdefault(f"s{m.group(4)}", []).append((int(m.group(5)), e))
        elif m.group(6):
            items[m.group(6)].setdefault(int(m.group(7)), []).append(e)
        else:
            fid = m.group(8)
            if fid not in fig_ids:
                res.problems.append(f"{e.block}: no such figure in this version")
            elif e.op == "delete":
                res.dropped_figures.add(fid)
                res.applied.append(e)
            elif e.op == "replace" and e.text.strip():
                res.captions[fid] = e.text.strip()
                res.applied.append(e)
            else:
                res.problems.append(f"{e.block}: figures support replace (caption) or delete")

    for key, group in md.items():
        if key == "exec":
            rep.executive_summary, done = _edit_markdown(rep.executive_summary, group, res.problems)
        else:
            si = int(key[1:]) - 1
            if not 0 <= si < len(rep.sections):
                res.problems += [f"{e.block}: no such section" for _, e in group]
                continue
            rep.sections[si].body, done = _edit_markdown(rep.sections[si].body, group, res.problems)
        res.applied += done

    # Key risks: risk.N addresses the display order.
    order = risk_order(report)
    risks: list[KeyRisk] = []
    by_index = {order[n - 1]: n for n in range(1, len(order) + 1)}
    for i, k in enumerate(rep.key_risks):
        group = items["risk"].get(by_index.get(i, -1), [])
        keep = True
        new: list[KeyRisk] = []
        for e in group:
            if e.op == "delete":
                keep = False
            elif e.op == "replace":
                k.title = " ".join(e.title.split()) or k.title
                k.severity = e.severity or k.severity
                k.description = e.text.strip() or k.description
                k.refs = ids(e.refs) or k.refs
            else:
                if not (e.title.strip() and e.text.strip()):
                    res.problems.append(f"{e.block}: a new risk needs a title and a description")
                    continue
                new.append(KeyRisk(title=" ".join(e.title.split()), severity=e.severity or "medium",
                                   description=e.text.strip(), refs=ids(e.refs)))
            res.applied.append(e)
        risks += ([k] if keep else []) + new
    res.problems += [f"{e.block}: no such risk" for n, g in items["risk"].items() if not 1 <= n <= len(order)
                     for e in g]
    rep.key_risks = risks

    timeline: list[TimelineEntry] = []
    for n, t in enumerate(rep.timeline, 1):
        keep, new = True, []
        for e in items["tl"].get(n, []):
            if e.op == "delete":
                keep = False
            elif e.op == "replace":
                t.event = e.text.strip() or t.event
                t.date = e.date.strip() or t.date
                t.refs = ids(e.refs) or t.refs
            else:
                if not e.text.strip():
                    res.problems.append(f"{e.block}: a new timeline entry needs text")
                    continue
                new.append(TimelineEntry(date=e.date.strip(), event=e.text.strip(), refs=ids(e.refs)))
            res.applied.append(e)
        timeline += ([t] if keep else []) + new
    res.problems += [f"{e.block}: no such timeline entry" for n, g in items["tl"].items()
                     if not 1 <= n <= len(rep.timeline) for e in g]
    rep.timeline = timeline

    gaps: list[str] = []
    for n, g in enumerate(rep.information_gaps, 1):
        keep, new = True, []
        for e in items["gap"].get(n, []):
            if e.op == "delete":
                keep = False
            elif e.text.strip():
                if e.op == "replace":
                    g = e.text.strip()
                else:
                    new.append(e.text.strip())
            else:
                res.problems.append(f"{e.block}: needs text")
                continue
            res.applied.append(e)
        gaps += ([g] if keep else []) + new
    res.problems += [f"{e.block}: no such gap" for n, g in items["gap"].items()
                     if not 1 <= n <= len(rep.information_gaps) for e in g]
    rep.information_gaps = gaps
    return res


# ----------------------------------------------------------------------------- render check
_RESIDUE = [
    (re.compile(r"\|\s*:?-{3,}"), "Markdown table syntax shown as text (a table must start on its own line: "
                                  "header row, delimiter row, one row per line)"),
    (re.compile(r"(?:^|\s)\|[^|\n]+\|[^|\n]+\|"), "pipe-separated cells shown as text (broken table)"),
    (re.compile(r"(?:^|\s)#{1,6}\s+\S"), "heading marker inside a paragraph (headings go on their own line)"),
    (re.compile(r"\[[^\]]+\]\((?:https?://|www\.)[^)]*\)"), "Markdown link (links are not rendered; cite [n])"),
]


def _unbalanced_bold(text: str) -> bool:
    return text.count("**") % 2 == 1


def _lint_text(block: str, text: str) -> list[tuple[str, str]]:
    out = [(block, msg) for rx, msg in _RESIDUE if rx.search(text or "")][:1]
    if _unbalanced_bold(text or ""):
        out.append((block, "unbalanced ** (bold markers shown as text)"))
    return out


def lint_markdown(text: str, prefix: str) -> list[tuple[str, str]]:
    """Problems a reader would see in the rendered blocks of one Markdown field."""
    out: list[tuple[str, str]] = []
    for b in parse_markdown(text):
        for u in b.units:
            block = f"{prefix}.p{u.n}"
            if b.kind == "table":
                header, rows = table_rows(u.text)
                widths = {len(split_row(ln)) for ln in u.text.splitlines()[2:] if ln.strip()}
                if not rows:
                    out.append((block, "table without body rows"))
                if widths and max(widths) > len(header):
                    out.append((block, f"table rows have more cells than the header ({len(header)})"))
                continue
            out += _lint_text(block, u.text)
    return out


def lint_report(report: FinalReport) -> list[tuple[str, str]]:
    """Render check of the report text: Markdown that would show up as raw syntax, broken tables,
    empty blocks. Returns ``(block id, problem)`` pairs."""
    out = lint_markdown(report.executive_summary, "exec")
    for i, s in enumerate(report.sections, 1):
        if not s.body.strip():
            out.append((f"s{i}", f"section '{s.heading}' is empty"))
        out += lint_markdown(s.body, f"s{i}")
    plain = [(f"risk.{n}", report.key_risks[i].description) for n, i in enumerate(risk_order(report), 1)]
    plain += [(f"tl.{n}", t.event) for n, t in enumerate(report.timeline, 1)]
    plain += [(f"gap.{n}", g) for n, g in enumerate(report.information_gaps, 1)]
    for block, text in plain:
        out += _lint_text(block, text)
    return out
