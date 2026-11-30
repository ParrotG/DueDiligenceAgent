"""Everything the document builders need for one report version, loaded in one place."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..roles.synthesizer import cited_ids
from ..schemas import (
    AssetRecord,
    DatapointRecord,
    EvidenceRecord,
    FigureRecord,
    FinalReport,
    FindingRecord,
    ResearchBrief,
    SourceRecord,
)


@dataclass
class ReportBundle:
    case_id: str
    version: int
    status: str                          # draft | accepted
    report: FinalReport
    brief: ResearchBrief | None
    case_dir: Path
    findings: dict[str, FindingRecord]
    evidence: dict[str, EvidenceRecord]
    sources: dict[str, SourceRecord]
    datapoints: dict[str, DatapointRecord]
    figures: list[FigureRecord]          # selected figures, reading order
    assets: dict[str, AssetRecord]
    models: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    organisation: str = "DiligenceBrief"
    generated: str = field(default_factory=lambda: date.today().isoformat())

    # ------------------------------------------------------------- derived
    def cited_findings(self) -> list[FindingRecord]:
        ids = cited_ids(self.report)
        for fig in self.figures:
            ids.extend(f for f in fig.finding_ids if f not in ids)
        return [self.findings[i] for i in ids if i in self.findings]

    def used_sources(self) -> list[SourceRecord]:
        order: list[str] = []
        for f in self.cited_findings():
            for eid in f.evidence_ids:
                ev = self.evidence.get(eid)
                if ev and ev.source_id not in order:
                    order.append(ev.source_id)
        for fig in self.figures:
            for sid in self.figure_source_ids(fig):
                if sid not in order:
                    order.append(sid)
        return [self.sources[s] for s in order if s in self.sources]

    def figure_source_ids(self, fig: FigureRecord) -> list[str]:
        ids = list(fig.source_ids)
        for did in fig.datapoint_ids:
            dp = self.datapoints.get(did)
            ev = self.evidence.get(dp.evidence_id) if dp else None
            if ev and ev.source_id not in ids:
                ids.append(ev.source_id)
        for fid in fig.finding_ids:
            f = self.findings.get(fid)
            for eid in (f.evidence_ids if f else []):
                ev = self.evidence.get(eid)
                if ev and ev.source_id not in ids:
                    ids.append(ev.source_id)
        asset = self.assets.get(fig.asset_id)
        if asset and asset.source_id and asset.source_id not in ids:
            ids.append(asset.source_id)
        return ids

    def figures_for(self, section: str) -> list[FigureRecord]:
        key = section.strip().lower()
        return [f for f in self.figures if f.section.strip().lower() == key]

    def figure_path(self, fig: FigureRecord) -> Path:
        return self.case_dir / fig.path

    def figure_credit(self, fig: FigureRecord) -> str:
        """Provenance line printed under the figure caption."""
        asset = self.assets.get(fig.asset_id)
        if asset is not None:
            return asset.attribution or f"{asset.title}, {asset.license}"
        srcs = self.figure_source_ids(fig)
        if fig.kind == "evidence_excerpt" and srcs and (src := self.sources.get(srcs[0])):
            return f"excerpt of archived source {src.id} ({src.site}), accessed {src.fetched_at[:10]}"

        def short(ids: list[str], n: int = 6) -> str:
            return ", ".join(ids[:n]) + (f" and {len(ids) - n} more (Appendix C)" if len(ids) > n else "")

        origin = "DiligenceBrief chart" if fig.origin != "sandbox" else "DiligenceBrief analysis (sandbox chart)"
        parts = [origin]
        if refs := (fig.datapoint_ids or fig.finding_ids):
            parts.append(f"data {short(refs)}")
        if srcs:
            parts.append("sources " + short(srcs))
        return "; ".join(parts)


def load_bundle(services, case_id: str, version: int | None = None) -> ReportBundle:
    store = services.store
    row = store.get_report(case_id, version) if version else store.latest_report(case_id)
    if row is None:
        raise KeyError(f"no report for case {case_id}" + (f" version {version}" if version else ""))
    version, report, _, status = row
    brief_row = store.latest_brief(case_id)
    figures = [f for f in store.list_figures(case_id, report_version=version, statuses=["selected"])]
    figures.sort(key=lambda f: (f.order, int(f.id[1:]) if f.id[1:].isdigit() else 0))
    findings = {f.id: f for f in store.list_findings(case_id)}
    return ReportBundle(
        case_id=case_id, version=version, status=status, report=report,
        brief=brief_row[1] if brief_row else None, case_dir=services.settings.case_dir(case_id),
        findings=findings,
        evidence={e.id: e for e in store.list_evidence(case_id)},
        sources={s.id: s for s in store.list_sources(case_id)},
        datapoints={d.id: d for d in store.list_datapoints(case_id)},
        figures=figures,
        assets={a.id: a for a in store.list_assets(case_id)},
        models=store.models_used(case_id),
        counts={
            "sources": len(store.list_sources(case_id)),
            "evidence": len(store.list_evidence(case_id)),
            "findings": len(findings),
            "supported": sum(f.status == "supported" for f in findings.values()),
            "partial": sum(f.status == "partial" for f in findings.values()),
            "rejected": sum(f.status in ("unsupported", "contradicted") for f in findings.values()),
            "tasks": len(store.list_tasks(case_id)),
        },
        organisation=services.settings.report.organisation,
    )
