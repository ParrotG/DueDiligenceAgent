"""Report production: charts, datapoints, icons, images policy, vision modes, Word/PDF, workflow."""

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
from diligence.roles.tools import numbers_in, record_datapoint, value_in_quote
from diligence.schemas import DatapointRecord, EvidenceRecord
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
    assert value_in_quote(277.4e6, q) and value_in_quote(277.4, q) and value_in_quote(-115.6e6, q)
    assert value_in_quote(1.2e9, q) and value_in_quote(12.5, q)
    assert not value_in_quote(300, q)
    assert 2017 in numbers_in(q)


async def test_record_datapoint_requires_number_in_quote(services):
    case_id = services.store.create_case("x")
    services.store.insert_evidence(EvidenceRecord(id="E1", case_id=case_id, source_id="S1", char_start=0, char_end=1,
                                                  quote="Revenue for FY2019 was S$412.5 million, down 8%."))
    ctx = AgentContext.for_role(services, case_id, role="researcher", stage="research", task_id="T1")
    bad = await invoke(record_datapoint, ctx, evidence_id="E1", metric="Revenue", value=500, unit="SGD million", period="FY2019")
    assert "REJECTED" in bad
    ok = await invoke(record_datapoint, ctx, evidence_id="E1", metric="Revenue", value=412.5e6, unit="SGD", period="FY2019")
    assert ok.startswith("Recorded D1")
    assert services.store.list_datapoints(case_id)[0].value == 412.5e6


async def test_metric_figure_rejects_mixed_units(services):
    case_id = services.store.create_case("x")
    for i, (unit, period) in enumerate([("SGD m", "2019"), ("SGD m", "2020"), ("%", "2020")], 1):
        services.store.insert_datapoint(DatapointRecord(id=f"D{i}", case_id=case_id, metric="Revenue", value=i,
                                                        unit=unit, period=period, entity="", evidence_id="E1"))
    with pytest.raises(charts.ChartError, match="different units"):
        await F.metric_figure(services, case_id, 1, ["D1", "D3"], title="x", created_by="t")
    fig = await F.metric_figure(services, case_id, 1, ["D1", "D2"], title="Revenue", created_by="t")
    assert fig.id == "G1" and (services.settings.case_dir(case_id) / fig.path).is_file()
    assert F.metric_groups(services, case_id) == [["D1", "D2"]]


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
    services.store.insert_datapoint(DatapointRecord(id="D1", case_id=case_id, metric="Revenue", value=3, unit="SGD",
                                                    period="2020", entity="", evidence_id="E1"))
    fig = await F.metric_figure(services, case_id, 1, ["D1"], title="Revenue", created_by="t")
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
    assert set(kinds) == {"timeline", "risk_overview"}          # G999 ignored
    assert kinds["timeline"].section == "timeline"               # "TIMELINE" normalised
    assert kinds["risk_overview"].section == "Legal"             # fuzzy heading match
    assert kinds["risk_overview"].title == "Risk overview (redrawn)"
    assert all(f.alt_text for f in selected)
    report = store.latest_report(case_id)[1]
    assert {s.icon for s in report.sections} == {"gavel", "chart-line"}  # invalid icon resolved

    reports = services.settings.case_dir(case_id) / "reports"
    md = (reports / f"report_v{version}.md").read_text()
    assert "![Timeline of events](../figures/" in md and "*Figure 1." in md
    html = (reports / f"report_v{version}.html").read_text()
    assert "Executive summary" in html and "Appendix A – Evidence index" in html and "Appendix D" in html
    assert 'href="#F1"' in html and 'id="F1"' in html                 # citation links + anchors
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
        resp = {"action": "confirm", "notes": ""} if out.interrupt.kind == "confirm_brief" else {"action": "approve"}
        out = await orch.advance(case_id, resp)
    payload = out.interrupt.payload
    assert "figures" in out.interrupt.actions and payload["figures"] and "html" in payload["files"]
    out = await orch.advance(case_id, {"action": "figures", "feedback": "Drop the heatmap"})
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
    ev = services.store.list_evidence(case_id)[0]

    async def no_browser(*a, **k):
        raise RuntimeError("no browser")

    services.fetcher.screenshot = no_browser
    ctx = AgentContext.for_role(services, case_id, role="illustrator", stage="illustrating")
    ctx.report_version = 9
    out = await invoke(capture_screenshot, ctx, evidence_id=ev.id, title="Key quote")
    assert "evidence card" in out
    fig = services.store.list_figures(case_id, report_version=9)[0]
    assert fig.kind == "evidence_excerpt" and fig.source_ids == [ev.source_id]
    assert (services.settings.case_dir(case_id) / fig.path).read_bytes()[:4] == b"\x89PNG"
    assert "limit" in (await invoke(capture_screenshot, ctx, evidence_id=ev.id, title="x")
                       + await invoke(capture_screenshot, ctx, evidence_id=ev.id, title="y"))
