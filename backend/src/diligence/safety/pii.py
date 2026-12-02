"""Personal-data redaction for what the system shows and publishes.

A due-diligence report is about an organisation. Public facts about the people who run it (names,
roles, shareholdings, court cases) are part of the investigation, but their private contact details
and identity numbers are not. Archived sources stay verbatim (they are the evidence); redaction is
applied to what leaves the library: reference excerpts and the report.

Redacted (each replaced by ``[redacted <kind>]``):
* e-mail addresses, except role mailboxes (info@, investor.relations@, press@ ...);
* phone numbers (international format, or introduced by tel / phone / mobile ...);
* national identity numbers (Singapore NRIC/FIN, US SSN, PRC resident ID, UK NI number);
* payment card numbers (Luhn-checked);
* home / residential addresses introduced as such ("resides at ...", "home address: ...").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

ROLE_MAILBOXES = {
    "info", "contact", "contactus", "enquiries", "enquiry", "inquiries", "ir", "investor", "investors",
    "investorrelations", "press", "media", "news", "pr", "communications", "support", "service", "help",
    "sales", "admin", "office", "legal", "compliance", "privacy", "dpo", "secretary", "cosec", "hello",
    "webmaster", "careers", "jobs", "hr", "feedback", "general", "mail", "corporate", "ethics",
    "whistleblowing", "whistleblower", "noreply", "no-reply",
}

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_INTL = re.compile(r"(?<![\w+])\+\d{1,3}[\s.-]?(?:\(\d{1,4}\)[\s.-]?)?\d{2,4}(?:[\s.-]?\d{2,4}){1,4}(?!\w)")
_PHONE_CUE = re.compile(r"\b(?:tel|telephone|phone|mobile|mob|cell|handphone|hp|whatsapp|fax)\b\.?\s*(?:no\.?|number)?"
                        r"\s*[:.]?\s*(\(?\d[\d\s().-]{6,18}\d)", re.IGNORECASE)
_NRIC = re.compile(r"\b[STFGM]\d{7}[A-Z]\b")
_SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_PRC_ID = re.compile(r"\b[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]\b")
_UK_NINO = re.compile(r"\b(?!BG|GB|NK|KN|TN|NT|ZZ)[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b")
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_HOME = re.compile(r"\b(?:resides|residing|lives|living|home\s+address|residential\s+address|private\s+address)"
                   r"(?:\s+(?:at|in|on|is))?\s*[:,]?\s+((?=[^.\n]{0,40}\d)[^.\n;]{6,90})", re.IGNORECASE)


@dataclass
class Redaction:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _is_role_mailbox(address: str) -> bool:
    local = address.split("@", 1)[0].lower()
    return local in ROLE_MAILBOXES or re.sub(r"[._-]", "", local) in ROLE_MAILBOXES


def redact(text: str) -> Redaction:
    """Replace personal data in ``text``; return the new text and counts per kind."""
    if not text:
        return Redaction(text or "")
    counts: dict[str, int] = {}

    def sub(rx: re.Pattern, kind: str, s: str, keep=None, group: int = 0) -> str:
        def repl(m: re.Match) -> str:
            value = m.group(group)
            if keep is not None and keep(value):
                return m.group(0)
            counts[kind] = counts.get(kind, 0) + 1
            if group:
                return m.group(0).replace(value, f"[redacted {kind}]")
            return f"[redacted {kind}]"
        return rx.sub(repl, s)

    out = sub(_EMAIL, "email", text, keep=_is_role_mailbox)
    out = sub(_HOME, "address", out, group=1)
    out = sub(_PRC_ID, "id number", out)
    out = sub(_NRIC, "id number", out)
    out = sub(_SSN, "id number", out)
    out = sub(_UK_NINO, "id number", out)
    out = sub(_CARD, "card number", out,
              keep=lambda v: not (13 <= len(re.sub(r"\D", "", v)) <= 19 and _luhn(re.sub(r"\D", "", v))))
    out = sub(_PHONE_CUE, "phone", out, group=1,
              keep=lambda v: len(re.sub(r"\D", "", v)) < 7)
    out = sub(_PHONE_INTL, "phone", out, keep=lambda v: len(re.sub(r"\D", "", v)) < 8)
    return Redaction(out, counts)


def redact_model(obj: BaseModel) -> dict[str, int]:
    """Redact every string field of a pydantic model in place (recursively); return the counts."""
    counts: dict[str, int] = {}

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            r = redact(value)
            for k, n in r.counts.items():
                counts[k] = counts.get(k, 0) + n
            return r.text
        if isinstance(value, BaseModel):
            for name in type(value).model_fields:
                setattr(value, name, walk(getattr(value, name)))
            return value
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    walk(obj)
    return counts
