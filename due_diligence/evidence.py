"""Record the evidence an investigation actually read and check report claims against it.

The Research Evaluator cites evidence IDs (E1, E2, ...) next to ownership and
voting-control conclusions and registers each conclusion with ``record_claim``.
Everything in this module is deterministic code: it confirms that a cited
excerpt was read in this investigation and can be located, and that its figure,
company, holder, reporting period and metric match the claim. Interpretive
questions, such as whether a stake amounts to control, are passed to the human
reviewer together with the excerpt instead of being decided here.
"""

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

Metric = Literal["voting_rights", "shareholding", "control", "other"]
METRICS = ("voting_rights", "shareholding", "control", "other")


class Evidence(BaseModel):
    """One retrieved slice of a source, as the agents saw it."""

    id: str
    url: str
    kind: Literal["original", "url_context_summary"] = "original"
    page: int | None = None
    offset: int = 0
    text: str

    def locator(self, paragraph: int | None = None) -> str:
        """Describe where in the original the slice (and optionally a paragraph) sits."""
        parts = [f"page {self.page}" if self.page else f"text offset {self.offset}" if self.offset else "",
                 f"paragraph {paragraph}" if paragraph else ""]
        return ", ".join(part for part in parts if part)


class Claim(BaseModel):
    """A key conclusion in the draft, tied to the excerpt that is meant to support it."""

    id: str
    statement: str
    holder: str
    entity: str
    metric: Metric
    value: str
    as_of: str
    evidence_id: str
    quote: str


class ClaimCheck(BaseModel):
    """The result of checking one claim against the evidence ledger."""

    claim_id: str
    status: Literal["verified", "needs_review", "unverifiable"]
    statement: str
    evidence_id: str
    locator: str = ""
    excerpt: str = ""
    supported: str = ""
    issues: list[str] = []


# ---------------------------------------------------------------------------
# Evidence ledger
# ---------------------------------------------------------------------------

def add_evidence(ledger: list[Evidence], url: str, text: str, *, kind="original",
                 page: int | None = None, offset: int = 0) -> Evidence:
    """Register a retrieved slice once and return its stable evidence ID."""
    for item in ledger:
        if (item.url, item.kind, item.page, item.offset) == (url, kind, page, offset):
            if kind == "original" or item.text == text:
                return item
    item = Evidence(id=f"E{len(ledger) + 1}", url=url, kind=kind, page=page, offset=offset, text=text)
    ledger.append(item)
    return item


def evidence_register(ledger: list[Evidence], excerpt_chars: int) -> list[dict]:
    """Give the evaluator each evidence ID with a bounded excerpt to quote from."""
    return [{
        "evidence_id": item.id, "url": item.url, "kind": item.kind, "page": item.page,
        "offset": item.offset, "excerpt": item.text[:excerpt_chars],
    } for item in ledger]


def register_text(ledger: list[Evidence], ids: set[str]) -> str:
    """List the cited evidence so the reviewer can return to each original."""
    lines = [f"- {item.id} {item.url}" + (f" ({item.locator()})" if item.locator() else "")
             + (" [URL Context summary, not original text]" if item.kind != "original" else "")
             for item in ledger if item.id in ids]
    return "Evidence cited:\n" + "\n".join(lines) if lines else ""


# ---------------------------------------------------------------------------
# Text normalisation and extraction helpers
# ---------------------------------------------------------------------------

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                         "–": "-", "—": "-", " ": " "})


def normalize(text: str) -> str:
    """Make quotes comparable across PDF extraction, HTML and model output."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).casefold()
    text = re.sub(r"\s*\b(?:per\s?cent|percent)\b", "%", text)
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"\s+%", "%", text).strip()


def percentages(text: str) -> set[float]:
    return {float(value) for value in re.findall(r"(\d+(?:\.\d+)?)%", normalize(text))}


_MONTHS = {name: number for number, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
    ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
    ("oct", "october"), ("nov", "november"), ("dec", "december"),
), start=1) for name in names}
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_DATE_PATTERNS = (
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), ("y", "m", "d")),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH},?\s+(\d{{4}})\b"), ("d", "m", "y")),
    (re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b"), ("m", "d", "y")),
    (re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"), ("y", "m", "d")),
    (re.compile(r"\b(?:fy|financial year|fiscal year|annual report)\s*(\d{4})\b"), ("y",)),
    (re.compile(r"(\d{4})\s*(?:年度|财年|年报)"), ("y",)),
)


def dates(text: str) -> set[tuple[int, int, int]]:
    """Extract (year, month, day) dates; month and day are 0 for a whole year."""
    found = set()
    for pattern, order in _DATE_PATTERNS:
        for match in pattern.finditer(normalize(text)):
            parts = dict(zip(order, match.groups()))
            month = parts.get("m", "0")
            month = int(month) if month.isdigit() else _MONTHS[month.rstrip(".")]
            found.add((int(parts["y"]), month, int(parts.get("d", 0))))
    # A full date already covers the bare year mentioned beside it.
    return {d for d in found if d[1] or not any(o[0] == d[0] and o[1] for o in found)}


def same_period(a, b) -> bool:
    return a[0] == b[0] and (not a[1] or not b[1] or a[1:] == b[1:])


def show_dates(values) -> str:
    months = ("", "January", "February", "March", "April", "May", "June", "July",
              "August", "September", "October", "November", "December")
    return " / ".join(f"{d} {months[m]} {y}" if m else str(y) for y, m, d in sorted(values))


_LEGAL_SUFFIX = re.compile(
    r"[\s,]+(?:limited|ltd|inc|incorporated|plc|corp|corporation|co|pte|llc|bhd|berhad|sa|ag|nv)\.?$"
)


def mentions(name: str, text: str) -> bool:
    """Match a company name while ignoring a trailing legal-form suffix."""
    name = normalize(name)
    while (stripped := _LEGAL_SUFFIX.sub("", name)) != name:
        name = stripped
    for suffix in ("股份有限公司", "有限公司", "集团"):
        name = name.removesuffix(suffix)
    return bool(name) and name in normalize(text)


VOTING_WORDS = ("voting", "vote", "表决权", "投票权")
SHARE_WORDS = ("share", "equity interest", "shareholding", "普通股", "股份", "股权", "持股")
OWNERSHIP_WORDS = VOTING_WORDS + SHARE_WORDS + (
    "stake", "owns", "owned", "ownership", "holds", "held", "holding", "control", "控制", "表决", "投票",
)


_VOTING = re.compile(r"\bvot(?:e|es|ed|ing)\b|表决权|投票权")


def scope(text: str) -> set[str]:
    """Report which ownership measures an excerpt actually talks about."""
    text = normalize(text)
    found = set()
    if _VOTING.search(text):  # word boundary: "devoted" is not a voting disclosure
        found.add("voting_rights")
    if any(word in text for word in SHARE_WORDS):
        found.add("shareholding")
    return found


def paragraphs(text: str) -> list[str]:
    """Split a retrieved slice into the non-empty lines used as paragraph locators."""
    return [line for line in text.splitlines() if normalize(line)]


def locate(quote: str, item: Evidence) -> tuple[int, int] | None:
    """Return the first and last paragraph (1-based) that contain the quote, or None.

    Matching is exact after normalisation; an ellipsis may join two parts of the
    same passage. Paragraph numbers count non-empty lines of the retrieved slice.
    """
    paragraphs_ = [normalize(line) for line in paragraphs(item.text)]
    starts, position = [], 0
    for paragraph in paragraphs_:
        starts.append(position)
        position += len(paragraph) + 1
    joined = " ".join(paragraphs_)
    parts = [part.strip(" \"'") for part in re.split(r"\.\.\.|…", normalize(quote))]
    parts = [part.rstrip(".") for part in parts if part.strip(" .")]
    if not parts:
        return None
    first = last = None
    cursor = 0
    for part in parts:
        index = joined.find(part, cursor)
        if index < 0:
            return None
        first = index if first is None else first
        last = index + len(part)
        cursor = last
    def number(position):
        return max(i for i, start in enumerate(starts) if start <= position) + 1

    return number(first), number(max(first, last - 1))


# ---------------------------------------------------------------------------
# Claim checks
# ---------------------------------------------------------------------------

LABEL = {"voting_rights": "voting-rights percentage", "shareholding": "shareholding",
         "control": "control conclusion", "other": "figure"}
NOUN = {"voting_rights": "voting-rights", "shareholding": "shareholding"}


def check_claim(claim: Claim, ledger: list[Evidence], entity_names: list[str],
                reporting_period: str = "") -> ClaimCheck:
    """Check one claim; interpretive conclusions always go to the reviewer."""
    result = ClaimCheck(claim_id=claim.id, status="verified", statement=claim.statement,
                        evidence_id=claim.evidence_id)
    item = next((evidence for evidence in ledger if evidence.id == claim.evidence_id), None)
    if item is None:
        result.status = "unverifiable"
        result.issues.append(f"{claim.evidence_id or 'The cited evidence'} was not read in this "
                             "investigation, so the claim has no checkable source.")
        return result
    position = locate(claim.quote, item)
    if position is None:
        result.status = "unverifiable"
        result.locator = item.locator()
        where = ", ".join(filter(None, [item.url, item.locator()]))
        result.issues.append(f"The quoted excerpt cannot be found in {item.id} ({where}). "
                             "Locate the passage or remove the claim.")
        return result

    lines = paragraphs(item.text)
    first, last = position
    result.locator = item.locator(first)
    result.excerpt = " ".join(lines[first - 1:last])
    issues = result.issues
    if item.kind != "original":
        issues.append(f"{item.id} is a URL Context summary, not original text; confirm against the original.")

    claimed = percentages(claim.value)
    quoted = percentages(claim.quote)
    value_ok = claimed <= quoted if claimed else normalize(claim.value) in normalize(claim.quote)
    if not value_ok:
        issues.append(f"The excerpt does not state {claim.value}.")
    names = [name for name in [claim.entity, *entity_names] if name.strip()]
    if names and not any(mentions(name, item.text) for name in names):
        issues.append(f"{item.id} does not name {claim.entity or names[0]}; confirm the company.")
    if claim.holder.strip() and not mentions(claim.holder, result.excerpt):
        issues.append(f"The excerpt does not name the holder {claim.holder}.")

    # Use the nearest date at or before the excerpt, such as a table heading.
    context = next((dates(line) for line in reversed(lines[:last]) if dates(line)), set())
    claim_dates, case_dates = dates(claim.as_of), dates(reporting_period)
    if not context:
        issues.append(f"{item.id} gives no date for this figure; confirm the reporting period.")
    elif claim_dates and not any(same_period(a, b) for a in context for b in claim_dates):
        issues.append(f"Period mismatch: {item.id} reports this figure as at {show_dates(context)}, "
                      f"but the draft states it for {claim.as_of}. Check the current-period disclosure.")
    elif case_dates and not any(same_period(a, b) for a in context for b in case_dates):
        issues.append(f"Period mismatch: {item.id} reports this figure as at {show_dates(context)}, "
                      f"but the case reporting period is {reporting_period}. Check the current-period disclosure.")
    if not claim_dates:
        issues.append("The claim does not state a checkable as-of date.")

    measured = scope(claim.quote)
    if value_ok and measured:
        label = "voting-rights figure" if "voting_rights" in measured else "shareholding"
        result.supported = f"The {claim.value} {label} is supported by {item.id} ({result.locator})."
    if claim.metric in ("voting_rights", "shareholding") and claim.metric not in measured:
        disclosed = " and ".join(LABEL[m] for m in sorted(measured)) + " only" if measured else "no ownership measure"
        issues.append(
            f"The {LABEL[claim.metric]} needs review: {item.id} discloses {disclosed}. "
            f"Find the {NOUN[claim.metric]} disclosure for the same reporting period."
        )
    elif claim.metric == "control":
        issues.append("Control is an interpretive conclusion. Confirm that the excerpt supports it.")
    if issues:
        result.status = "needs_review"
    return result


def check_claims(claims: list[Claim], ledger: list[Evidence], entity_names: list[str],
                 reporting_period: str = "") -> list[ClaimCheck]:
    return [check_claim(claim, ledger, entity_names, reporting_period) for claim in claims]


def claim_gap(check: ClaimCheck) -> str:
    """Write one review line: what is supported, and what is still missing."""
    status = check.status.replace("_", " ")
    text = " ".join(filter(None, [check.supported, *check.issues]))
    return f'Claim {check.claim_id} "{check.statement}" [{status}] {text}'.rstrip()


def review_gaps(draft: str, claims: list[Claim], checks: list[ClaimCheck],
                ledger: list[Evidence], request_text: str) -> list[str]:
    """Collect claim-level gaps for the reviewer before the draft can be approved."""
    gaps = [claim_gap(check) for check in checks if check.status != "verified"]
    known = {item.id for item in ledger}
    for sentence in re.split(r"(?<=[.!?。！？])\s+|\n+", draft):
        cited = set(re.findall(r"\[(E\d+)\]", sentence))
        if cited - known:
            gaps.append(f"The draft cites {', '.join(sorted(cited - known))}, which was not read in "
                        f'this investigation: "{sentence.strip()}"')
        elif not cited and percentages(sentence) and any(
            word in normalize(sentence) for word in OWNERSHIP_WORDS
        ):
            gaps.append(f'Ownership figure without an evidence ID: "{sentence.strip()}"')
    if re.search(r"\bvot(?:e|es|ed|ing)\b|表决|投票", normalize(request_text)) and not any(
        claim.metric == "voting_rights" for claim in claims
    ):
        gap = "No cited evidence verifies the voting-rights percentage."
        shares = [check for check, claim in zip(checks, claims)
                  if claim.metric == "shareholding" and check.status == "verified"]
        if shares:
            gap += f" {shares[0].supported} Find the voting-rights disclosure for the same reporting period."
        gaps.append(gap)
    return gaps
