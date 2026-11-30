"""C – Source reputation learned from verified evidence across all cases (deterministic).

For every domain we count what happened to the evidence taken from it: quotes that ended up in
findings the fact-checker *supported* (reward) versus *unsupported / contradicted* ones. The score
is the posterior mean of a Beta(1, 1) prior, the belief a multi-armed bandit would keep per arm:

    score = (supported + 1) / (supported + refuted + 2)

Pages fetched repeatedly without yielding any evidence are reported as low-yield. The result is a
short hint for the brief analyst, researchers and fact-checker; it costs no tokens to compute.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlparse

GOOD, BAD = ("supported", "partial"), ("unsupported", "contradicted")


@dataclass
class DomainStat:
    domain: str
    fetched: int = 0      # archived pages
    cited: int = 0        # evidence quotes recorded from it
    supported: int = 0    # quotes behind supported / partial findings
    refuted: int = 0      # quotes behind unsupported / contradicted findings

    @property
    def score(self) -> float:
        return (self.supported + 1) / (self.supported + self.refuted + 2)


def domain_stats(db) -> dict[str, DomainStat]:
    stats: dict[str, DomainStat] = {}
    domain_of: dict[tuple[str, str], str] = {}
    for row in db.query("SELECT case_id, id, final_url FROM sources"):
        domain = (urlparse(row["final_url"]).hostname or "").removeprefix("www.")
        stats.setdefault(domain, DomainStat(domain)).fetched += 1
        domain_of[(row["case_id"], row["id"])] = domain
    evidence_domain: dict[tuple[str, str], str] = {}
    for row in db.query("SELECT case_id, id, source_id FROM evidence"):
        if domain := domain_of.get((row["case_id"], row["source_id"])):
            stats[domain].cited += 1
            evidence_domain[(row["case_id"], row["id"])] = domain
    for row in db.query("SELECT case_id, evidence_ids, status FROM findings"):
        if row["status"] not in GOOD + BAD:
            continue
        for domain in {evidence_domain.get((row["case_id"], e)) for e in json.loads(row["evidence_ids"])} - {None}:
            if row["status"] in GOOD:
                stats[domain].supported += 1
            else:
                stats[domain].refuted += 1
    stats.pop("", None)
    return stats


def source_hints(db, limit: int) -> str:
    stats = list(domain_stats(db).values())
    reliable = sorted((s for s in stats if s.supported >= 2), key=lambda s: (s.score, s.supported), reverse=True)
    doubtful = [s for s in stats if s.refuted >= 2 and s.score < 0.5]
    low_yield = [s for s in stats if s.fetched >= 3 and s.cited == 0]
    lines = []
    if reliable:
        lines.append("- Produced verified evidence before: " + ", ".join(
            f"{s.domain} ({s.supported} supported, score {s.score:.2f})" for s in reliable[:limit]))
    if doubtful:
        lines.append("- Evidence often failed fact-checking (corroborate before relying on it): " + ", ".join(
            s.domain for s in doubtful[:limit]))
    if low_yield:
        lines.append("- Often fetched without usable evidence (try other sources first): " + ", ".join(
            s.domain for s in low_yield[:limit]))
    return ("## Source reputation from earlier cases\n" + "\n".join(lines)) if lines else ""
