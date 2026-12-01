"""Report production: charts, reference-checked values, icons, images policy, vision modes, PDF, workflow."""

from __future__ import annotations

import re
from pathlib import Path

import io
import json
import zipfile

import pytest
from agents.tool_context import ToolContext

from diligence.config import Settings
from diligence.report import charts, icons
from diligence.report import figures as F
from diligence.report import images as I
from diligence.report.pdf import page_count, pdf_available
from diligence.roles.context import AgentContext
from diligence.roles.report_tools import inspect_figure
from diligence.report.figures import numbers_in, value_in_text
from diligence.vision import VisionService, build_vision, effective_mode, prepare_image, probe_image
from diligence.workflow.orchestrator import Orchestrator


# ----------------------------------------------------------------------------- helpers
class FakeVisionBackend:
    model = "fake-vision"

    def __init__(self, reply: str = "VERDICT: pass\nISSUES: none"):
        self.reply = reply
        self.calls: list[tuple[str, int]] = []

    async def complete(self, system, prompt, images):
        self.calls.append((prompt, len(images)))
        assert images and images[0].data_url.startswith("data:image/")
        return self.reply, {"input": 10, "output": 5}


async def invoke(tool, ctx: AgentContext, **args):
    tc = ToolContext(context=ctx, tool_name=tool.name, tool_call_id="t1", tool_arguments=json.dumps(args))
    return await tool.on_invoke_tool(tc, json.dumps(args))


async def run_case(services, **kw) -> str:
    orch = Orchestrator(services, auto=True, **kw)
    case_id = await orch.start("Due diligence on Acme Water Ltd as a potential supplier")
    out = await orch.advance(case_id)
    assert out.status == "done"
    return case_id


# ----------------------------------------------------------------------------- charts
def test_charts_render_and_validate():
    ev = [{"date": "1989", "label": "Founded"}, {"date": "May 2018", "label": "Restructuring"},
          {"date": "2020-11", "label": "Winding-up order"}, {"date": "unknown", "label": "dropped"}]
    r = charts.timeline(ev, title="Events")
    assert r.png[:8] == b"\x89PNG\r\n\x1a\n" and r.width > 1000 and "omitted" in r.warnings[0]
    with pytest.raises(charts.ChartError):
        charts.timeline([{"date": "2020", "label": "only one"}])
    r = charts.metric_chart([{"name": "Revenue", "points": [{"period": "FY2016", "value": 5}, {"period": "FY2015", "value": -2}]}],
                            unit="SGD m", title="Revenue")
    assert r.png
    assert charts.period_key("Q3 2021") > charts.period_key("H1 2021") > charts.period_key("FY2020")
    assert charts.compact_number(1_234_000) == "1.2M" and charts.compact_number(-115e6) == "-115M"
    with pytest.raises(charts.ChartError):
        charts.risk_heatmap([{"area": "x", "high": 0, "medium": 0, "low": 0}])
    # many / long events -> vertical layout; currency is not parsed as mathtext
    long_ev = [{"date": f"{2010 + i}", "label": f"Event {i} costing S$1.{i} billion and S$2 million"} for i in range(8)]
    assert charts.timeline(long_ev, title="S$ events").height > 0
    assert charts._esc("S$1 and S$2") == r"S\$1 and S\$2"


@pytest.mark.skipif(not charts.graphviz_available(), reason="Graphviz 'dot' not installed")
def test_structure_chart():
    r = charts.structure([{"id": "a", "label": "Parent", "kind": "parent"}, {"id": "b", "label": "Subject", "kind": "subject"}],
                         [{"from": "a", "to": "b", "label": "51%", "verified": False}])
    assert r.png and "dashed" in r.warnings[0]


def test_numbers_in_quotes():
    q = "Revenue fell to S$277.4 million (FY2017); net loss of (115.6) million; US$1.2bn bonds; 12.5% stake"
    assert value_in_text(277.4e6, q) and value_in_text(277.4, q) and value_in_text(-115.6e6, q)
    assert value_in_text(1.2e9, q) and value_in_text(12.5, q)
    assert not value_in_text(300, q)
    assert 2017 in numbers_in(q)


async def test_metric_chart_values_must_be_stated_in_the_reference(services):
    from diligence import references as R

    from .fakes import ABOUT_URL, fake_fetch

    case_id = services.store.create_case("x")
    src, _ = services.library.add(case_id, await fake_fetch(ABOUT_URL))
    res = R.record_reference(services, case_id, src.id, quotes=["Revenue was SGD 812.4 million in FY2021"],
                             assessment="company page", reliability="medium", primary=True)
    n = res.ref.n
    good = [{"name": "Revenue", "points": [{"period": "FY2021", "value": 812.4, "ref": n},
                                           {"period": "FY2022", "value": 640.0, "ref": n}]}]  # FY2022: source text
    bad = [{"name": "Revenue", "points": [{"period": "FY2021", "value": 900, "ref": n}]}]
    with pytest.raises(charts.ChartError, match="not stated in reference"):
        await F.metric_figure(services, case_id, 1, bad, unit="SGD million", title="x", created_by="t")
    with pytest.raises(charts.ChartError, match="unit is required"):
        await F.metric_figure(services, case_id, 1, good, unit="", title="x", created_by="t")
    fig = await F.metric_figure(services, case_id, 1, good, unit="SGD million", title="Revenue", created_by="t")
    assert fig.id == "G1" and fig.refs == [n] and (services.settings.case_dir(case_id) / fig.path).is_file()


# ----------------------------------------------------------------------------- icons & images
def test_icons():
    assert len(icons.names()) > 1000 and icons.exists("scale")
    assert icons.svg("scale", "#dc3c3d").startswith("<svg")
    assert icons.search("court law")[0][0] in ("gavel", "scale")
    assert icons.resolve("not-an-icon", "Legal & regulatory") == "scale"
    assert icons.resolve("gavel", "anything") == "gavel"


def test_license_policy():
    allowed = ["cc0", "public domain", "cc by", "cc by-sa"]
    assert I.license_allowed("CC BY-SA 4.0", allowed) and I.license_allowed("Public domain", allowed)
    assert not I.license_allowed("CC BY-NC 2.0", allowed) and not I.license_allowed("", allowed)
    assert not I.license_allowed("Fair use", allowed)


async def test_commons_search_applies_policy(services):
    def page(i, lic, restr="", mime="image/png"):
        return {"index": i, "title": f"File:Acme logo {i}.png", "imageinfo": [{
            "url": f"https://upload.wikimedia.org/{i}.png", "thumburl": f"https://upload.wikimedia.org/t{i}.png",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{i}", "mime": mime, "width": 400, "height": 200,
            "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": "<a href='x'>Jane</a>"},
                            "Restrictions": {"value": restr}}}]}

    async def fake_json(url, params=None):
        assert "commons.wikimedia.org" in url
        return {"query": {"pages": [page(1, "CC BY-SA 4.0"), page(2, "CC BY-NC 3.0"),
                                    page(3, "CC0", "personality"), page(4, "CC0", mime="video/webm")]}}

    services.fetcher.get_json = fake_json
    cands = await I.search_commons(services, "Acme logo")
    assert [c.allowed for c in cands] == [True, False, False]
    assert cands[0].author == "Jane" and "Wikimedia Commons" in cands[0].attribution
    assert "personality" in cands[2].reason or "people" in cands[2].reason


def test_normalise_image_rejects_garbage():
    with pytest.raises(I.ImageError):
        I.normalise_image(b"<svg onload=alert(1)>")
    data, mime, w, h = I.normalise_image(probe_image())
    assert mime == "image/jpeg" and (w, h) == (320, 200)


# ----------------------------------------------------------------------------- vision
def test_vision_mode_resolution(tmp_path):
    s = Settings(storage={"data_dir": str(tmp_path)}, llm={"api_key": "k", "vision": {"mode": "native"}})
    assert effective_mode(s) == "tool"  # chat_completions drops tool-output images
    s2 = Settings(storage={"data_dir": str(tmp_path)}, llm={"api_key": "k", "api": "litellm", "vision": {"mode": "native"}})
    assert effective_mode(s2) == "native" and build_vision(s2).backend.transport == "litellm"
    s3 = Settings(storage={"data_dir": str(tmp_path)}, llm={"api_key": "k", "vision": {"mode": "off"}})
    assert build_vision(s3) is None
    v = build_vision(Settings(storage={"data_dir": str(tmp_path)}, llm={"api_key": "k", "model": "m",
                                                                         "vision": {"model": "vl", "base_url": "https://x"}}))
    assert v.mode == "tool" and v.model == "vl" and v.backend.transport == "chat_completions"
    img = prepare_image(probe_image(), max_px=100)
    assert img.width == 100 and img.data_url.startswith("data:image/png;base64,")


async def test_vision_probe_and_usage(services):
    backend = FakeVisionBackend("47, blue")
    services.vision = VisionService(services.settings, backend, mode="tool", store=services.store)
    ok, answer = await services.vision.probe()
    assert ok and answer == "47, blue"


async def test_inspect_figure_modes(services):
    case_id = services.store.create_case("x")
    events = [{"date": "2019", "label": "Revenue event", "refs": []}, {"date": "2020", "label": "Other", "refs": []}]
    fig = await F.timeline_figure(services, case_id, 1, events, title="Revenue", created_by="t")
    ctx = AgentContext.for_role(services, case_id, role="illustrator", stage="illustrating")
    ctx.report_version = 1

    services.vision = None
    assert "unavailable" in await invoke(inspect_figure, ctx, figure_id=fig.id)

    backend = FakeVisionBackend("VERDICT: revise\nISSUES: - labels overlap")
    services.vision = VisionService(services.settings, backend, mode="tool", store=services.store)
    text = await invoke(inspect_figure, ctx, figure_id=fig.id, focus="labels")
    assert "labels overlap" in text and "Revenue" in backend.calls[0][0]
    assert services.store.get_figure(case_id, fig.id).review.startswith("vision revise")
    assert any(r["agent"] == "vision" for r in services.store.usage_summary(case_id))

    services.vision = VisionService(services.settings, backend, mode="native", store=services.store)
    out = await invoke(inspect_figure, ctx, figure_id=fig.id)
    assert isinstance(out, list) and out[1].image_url.startswith("data:image/png;base64,")


# ----------------------------------------------------------------------------- workflow & documents
async def test_workflow_produces_figures_and_html(services):
    services.vision = VisionService(services.settings, FakeVisionBackend(), mode="tool", store=services.store)
    case_id = await run_case(services)
    store = services.store
    version = store.latest_report(case_id)[0]
    selected = store.list_figures(case_id, report_version=version, statuses=["selected"])
    kinds = {f.kind: f for f in selected}
    assert set(kinds) == {"timeline"}                            # G999 ignored
    assert kinds["timeline"].section == "Legal"                  # "legal" matched to the final heading
    assert all(f.alt_text for f in selected)
    report = store.latest_report(case_id)[1]
    assert {s.icon for s in report.sections} == {"gavel", "chart-line"}  # invalid icon resolved

    reports = services.settings.case_dir(case_id) / "reports"
    md = (reports / f"report_v{version}.md").read_text()
    assert "![Timeline of events](../figures/" in md and "*Figure 1." in md
    html = (reports / f"report_v{version}.html").read_text()
    assert "Executive summary" in html and "Appendix A – References" in html and "Appendix D" in html
    assert 'href="#ref-1"' in html and 'id="ref-1"' in html           # citation links + anchors
    assert "Appendix B – Questions examined" in html and "Unverified" in html
    assert 'alt="Timeline of events"' in html                         # alt text
    assert 'data-block="exec.p1"' in html and 'data-block="fig.' in html  # annotation anchors
    assert f'src="../figures/v{version}/' in html
    assert "Reviewed" in html  # auto mode accepts before publishing: final documents
    assert html.count("<svg") >= 5  # inline icons
    files = store.get_meta(case_id)["report_files"][str(version)]
    assert set(files) == {"md", "html"}

    from diligence.report.html_builder import block_texts
    blocks = block_texts(html)
    assert blocks["exec.p1"] and any(k.startswith("s1.p") for k in blocks)


async def test_illustrator_failure_falls_back_to_standard(services, monkeypatch):
    from diligence.roles import illustrator

    async def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(illustrator, "run_agent", boom)
    case_id = await run_case(services)
    version = services.store.latest_report(case_id)[0]
    selected = services.store.list_figures(case_id, report_version=version, statuses=["selected"])
    assert selected and all(f.created_by == "standard" and f.caption for f in selected)
    assert any(e["kind"] == "error" and "illustrator failed" in e["message"]
               for e in services.store.list_events(case_id))


async def test_review_figures_action(services):
    services.settings.workflow.review_report = True
    orch = Orchestrator(services)
    case_id = await orch.start("Due diligence on Acme Water Ltd as a potential supplier")
    out = await orch.advance(case_id)
    while out.interrupt and out.interrupt.kind != "review_report":
        out = await orch.advance(case_id, {"action": "confirm"})
    payload = out.interrupt.payload
    assert "figures" in out.interrupt.actions and payload["figures"] and "html" in payload["files"]
    out = await orch.advance(case_id, {"action": "figures", "feedback": "Redraw the timeline"})
    assert out.interrupt.kind == "review_report"
    assert any(e["message"].startswith("illustrating report v1 (figure revision)")
               for e in services.store.list_events(case_id))
    out = await orch.advance(case_id, {"action": "accept"})
    assert out.status == "done" and services.store.latest_report(case_id)[3] == "accepted"


@pytest.mark.skipif(not pdf_available()[0], reason="WeasyPrint system libraries not installed")
async def test_pdf_export(services):
    services.settings.report.formats = ["md", "html", "pdf"]
    case_id = await run_case(services)
    version = services.store.latest_report(case_id)[0]
    pdf = Path(services.store.get_meta(case_id)["report_files"][str(version)]["pdf"])
    assert pdf.read_bytes()[:5] == b"%PDF-" and page_count(pdf) >= 4
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        toc = doc[1].get_textpage().get_text_range()
        last = doc[len(doc) - 1].get_textpage().get_text_range()
    finally:
        doc.close()
    assert "Contents" in toc and re.search(r"Executive summary[ .]*\d", toc)  # TOC page numbers
    assert f"of {page_count(pdf)}" in last                                     # running footer


async def test_evidence_card_fallback(services):
    """Without a usable live page the evidence figure falls back to an archived-text card."""
    from diligence.roles.report_tools import capture_screenshot

    case_id = await run_case(services)
    ref = services.store.list_references(case_id)[0]

    async def no_browser(*a, **k):
        raise RuntimeError("no browser")

    services.fetcher.screenshot = no_browser
    ctx = AgentContext.for_role(services, case_id, role="illustrator", stage="illustrating")
    ctx.report_version = 9
    out = await invoke(capture_screenshot, ctx, ref=ref.n, title="Key quote")
    assert "excerpt card" in out
    fig = services.store.list_figures(case_id, report_version=9)[0]
    assert fig.kind == "evidence_excerpt" and fig.refs == [ref.n] and fig.spec["source_id"] == ref.source_id
    assert (services.settings.case_dir(case_id) / fig.path).read_bytes()[:4] == b"\x89PNG"
    assert "limit" in (await invoke(capture_screenshot, ctx, ref=ref.n, title="x")
                       + await invoke(capture_screenshot, ctx, ref=ref.n, title="y"))
