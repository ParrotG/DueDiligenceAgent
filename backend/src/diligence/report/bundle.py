"""Everything the document builders need for one report version, loaded in one place."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..schemas import AssetRecord, CaseScope, FigureRecord, FinalReport, QuestionRecord, ReferenceRecord, SourceRecord
from .citations import report_citations


@dataclass
class ReportBundle:
    case_id: str
    version: int
    status: str                          # draft | accepted
    report: FinalReport
    scope: CaseScope | None
    case_dir: Path
    references: dict[int, ReferenceRecord]
    sources: dict[str, SourceRecord]
    figures: list[FigureRecord]          # selected figures, reading order
    assets: dict[str, AssetRecord]
    questions: list[QuestionRecord] = field(default_factory=list)
    models: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    organisation: str = "DiligenceBrief"
    generated: str = field(default_factory=lambda: date.today().isoformat())
    _order: list[int] | None = None

    # ------------------------------------------------------------- citations
    def citation_order(self) -> list[int]:
        """Case reference numbers in order of first citation (display number = index + 1)."""
        if self._order is None:
            self._order = [n for n in report_citations(self.report, self.figures) if n in self.references]
        return self._order

    def mapping(self) -> dict[int, int]:
        return {n: i for i, n in enumerate(self.citation_order(), 1)}

    def cited(self) -> list[tuple[int, ReferenceRecord, SourceRecord | None]]:
        return [(i, self.references[n], self.sources.get(self.references[n].source_id))
                for i, n in enumerate(self.citation_order(), 1)]

    # ------------------------------------------------------------- figures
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
        mapping = self.mapping()
        nums = sorted({mapping[n] for n in fig.refs if n in mapping})
        if fig.kind == "evidence_excerpt" and fig.refs and (ref := self.references.get(fig.refs[0])):
            src = self.sources.get(ref.source_id)
            when = f", accessed {src.fetched_at[:10]}" if src else ""
            return f"excerpt of the archived copy of reference [{mapping.get(ref.n, '?')}]{when}"
        origin = "DiligenceBrief chart" if fig.origin != "sandbox" else "DiligenceBrief analysis (sandbox chart)"
        return origin + (f"; data from references {', '.join(f'[{n}]' for n in nums)}" if nums else "")


def load_bundle(services, case_id: str, version: int | None = None) -> ReportBundle:
    store = services.store
    row = store.get_report(case_id, version) if version else store.latest_report(case_id)
    if row is None:
        raise KeyError(f"no report for case {case_id}" + (f" version {version}" if version else ""))
    version, report, _, status = row
    scope_row = store.latest_scope(case_id)
    figures = [f for f in store.list_figures(case_id, report_version=version, statuses=["selected"])]
    figures.sort(key=lambda f: (f.order, int(f.id[1:]) if f.id[1:].isdigit() else 0))
    refs = {r.n: r for r in store.list_references(case_id)}
    sources = {s.id: s for s in store.list_sources(case_id)}
    questions = store.list_items(case_id, "question")
    return ReportBundle(
        case_id=case_id, version=version, status=status, report=report,
        scope=scope_row[1] if scope_row else None, case_dir=services.settings.case_dir(case_id),
        references=refs, sources=sources, figures=figures,
        assets={a.id: a for a in store.list_assets(case_id)},
        questions=questions,
        models=store.models_used(case_id),
        counts={
            "sources": len(sources),
            "references": len(refs),
            "excerpts": sum(len(r.excerpts) for r in refs.values()),
            "tasks": len(store.list_tasks(case_id)),
            "questions": len(questions),
            "claims": len(store.list_items(case_id, "claim")),
            "reviews": len(store.list_items(case_id, "review")),
        },
        organisation=services.settings.report.organisation,
    )
