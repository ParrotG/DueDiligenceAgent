"""Lucide icon library (ISC licence, vendored: ``assets/lucide-*.json.gz``).

Icons are stored as Lucide "icon nodes" plus search tags; :func:`svg` rebuilds the SVG and
:func:`png` rasterises it (cairosvg) with a given colour for use in Word documents and charts.
"""

from __future__ import annotations

import gzip
import json
import logging
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import quoteattr

log = logging.getLogger(__name__)

DATA_FILE = Path(__file__).parent / "assets" / "lucide-1.84.0.json.gz"
LICENSE = "Lucide icons, ISC License (https://lucide.dev/license)"

# Icons that suit due-diligence reports (offered to the report editor in its prompt).
SUGGESTED = [
    "building", "landmark", "scale", "gavel", "banknote", "chart-line", "chart-column",
    "trending-down", "trending-up", "users", "user-round", "network", "git-fork", "globe",
    "map-pin", "factory", "briefcase", "file-text", "file-search", "shield-exclamation-point", "shield-check",
    "triangle-exclamation-point", "octagon-exclamation-point", "newspaper", "handshake", "leaf", "lock", "server",
    "calendar-clock", "search", "badge-check", "receipt", "coins", "piggy-bank",
]

_SECTION_KEYWORDS = [
    (("owner", "structure", "control", "shareholder", "group"), "network"),
    (("identity", "profile", "overview", "background", "company"), "building"),
    (("financ", "debt", "liquid", "revenue", "earning", "capital"), "chart-line"),
    (("legal", "litigation", "court", "lawsuit"), "scale"),
    (("regulat", "sanction", "compliance", "licen"), "landmark"),
    (("reputation", "media", "press", "controvers"), "newspaper"),
    (("management", "governance", "board", "executive", "leadership"), "users"),
    (("esg", "environment", "sustainab", "climate"), "leaf"),
    (("cyber", "data", "privacy", "security"), "lock"),
    (("operation", "business", "market", "product"), "factory"),
    (("history", "timeline", "chronolog"), "calendar-clock"),
    (("risk", "red flag", "concern"), "shield-exclamation-point"),
    (("conclusion", "recommend", "next step", "summary"), "badge-check"),
]


@lru_cache(maxsize=1)
def _library() -> dict[str, dict]:
    try:
        with gzip.open(DATA_FILE, "rt", encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        log.warning("Lucide icon data not found at %s", DATA_FILE)
        return {}


def names() -> list[str]:
    return sorted(_library())


def exists(name: str) -> bool:
    return bool(name) and name in _library()


def svg(name: str, color: str = "#191919", stroke_width: float = 2, size: int = 24) -> str:
    icon = _library().get(name)
    if icon is None:
        raise KeyError(f"unknown icon {name!r}")
    parts = []
    for tag, attrs in icon["n"]:
        attr = " ".join(f"{k}={quoteattr(str(v))}" for k, v in attrs.items() if k != "key")
        parts.append(f"<{tag} {attr}/>")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="{stroke_width}" stroke-linecap="round" '
        f'stroke-linejoin="round">{"".join(parts)}</svg>'
    )


@lru_cache(maxsize=512)
def png(name: str, color: str = "#191919", px: int = 96, stroke_width: float = 2) -> bytes | None:
    """Rasterise an icon to PNG bytes (None when the icon or cairo is unavailable)."""
    if not exists(name):
        return None
    try:
        import cairosvg
    except (ImportError, OSError) as exc:  # libcairo missing
        log.warning("icon rasterisation unavailable: %s", exc)
        return None
    return cairosvg.svg2png(bytestring=svg(name, color, stroke_width).encode(), output_width=px, output_height=px)


def search(query: str, limit: int = 12) -> list[tuple[str, list[str]]]:
    """Rank icons by name / tag match for a free-text query."""
    words = [w for w in query.lower().replace(",", " ").split() if w]
    if not words:
        return []
    scored = []
    for name, icon in _library().items():
        tags = icon.get("t", [])
        score = 0
        for w in words:
            if w == name or name.startswith(w + "-"):
                score += 5
            elif w in name:
                score += 3
            if w in tags:
                score += 2
            elif any(w in t for t in tags):
                score += 1
        if score:
            scored.append((score, -len(name), name, tags))
    scored.sort(reverse=True)
    return [(n, t[:8]) for _, _, n, t in scored[:limit]]


def resolve(name: str, heading: str = "") -> str:
    """Return ``name`` if it is a valid icon, else a keyword-based default for ``heading``."""
    name = (name or "").strip().lower()
    if exists(name):
        return name
    h = heading.lower()
    for keys, icon in _SECTION_KEYWORDS:
        if any(k in h for k in keys):
            return icon
    return "file-text"
