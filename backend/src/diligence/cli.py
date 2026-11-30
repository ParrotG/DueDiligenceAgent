"""Command-line interface for testing and running investigations.

Examples::

    diligence check                         # config + LLM + search + fetch smoke test
    diligence search "Hyflux restructuring" --news
    diligence fetch https://en.wikipedia.org/wiki/Hyflux
    diligence run "Due diligence on Hyflux Ltd as a potential supplier"
    diligence run "..." --auto --stop-after brief   # stage-by-stage testing
    diligence resume <case_id>
    diligence show <case_id> report
    diligence ask <case_id> "Who were the auditors?"
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import warnings
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text

warnings.filterwarnings("ignore", message=".*SOCKS support.*")

app = typer.Typer(add_completion=False, help="DiligenceBrief – multi-agent due-diligence research (CLI).")
console = Console()

KIND_STYLE = {
    "stage": "bold cyan", "tool_call": "dim", "source": "green", "critic": "magenta",
    "warning": "yellow", "error": "bold red", "human": "bold blue", "interrupt": "bold blue",
    "task_done": "bold green", "brief_ready": "bold green", "plan_ready": "bold green",
    "report_ready": "bold green", "verified": "bold green", "evidence_rejected": "yellow",
}


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "trafilatura", "ddgs", "primp", "openai", "agents", "pypdf"):
        logging.getLogger(noisy).setLevel(logging.INFO if verbose else logging.ERROR)


def _services(with_llm: bool = True):
    from .llm import LLMConfigError
    from .services import Services

    try:
        return Services.create(with_llm=with_llm)
    except LLMConfigError as exc:
        console.print(f"[bold red]{exc}[/]")
        raise typer.Exit(2)


def _print_event(event: dict) -> None:
    style = KIND_STYLE.get(event["kind"], "")
    agent = f"[{event['agent']}] " if event.get("agent") else ""
    console.print(f"  {agent}{event['message']}", style=style, highlight=False, markup=False)


# ---------------------------------------------------------------------------
# Smoke tests and single tools
# ---------------------------------------------------------------------------
@app.command()
def config() -> None:
    """Show the effective configuration (secrets masked)."""
    from .config import PROJECT_ROOT, get_settings

    s = get_settings()
    data = s.model_dump(mode="json")
    key = s.resolved_api_key()
    data["llm"]["api_key"] = (key[:6] + "…" + key[-4:]) if key else "(not set)"
    console.print(f"[bold]Project root:[/] {PROJECT_ROOT}")
    console.print_json(json.dumps(data))


@app.command()
def check(skip_llm: bool = typer.Option(False, help="Skip the LLM call."),
          verbose: bool = typer.Option(False, "-v")) -> None:
    """Smoke-test LLM endpoint, web search and page fetching."""
    _setup_logging(verbose)

    async def main() -> None:
        from agents import Agent, Runner

        services = _services(with_llm=not skip_llm)
        s = services.settings
        try:
            if not skip_llm:
                from .llm import model_settings

                console.print(f"LLM: model={s.llm.model} api={s.llm.api} base_url={s.llm.base_url or '(OpenAI default)'} "
                              f"reasoning_effort={s.llm.reasoning_effort or '(provider default)'}"
                              + (f" extra_body={s.llm.extra_body}" if s.llm.extra_body else ""))
                agent = Agent(name="ping", instructions="Reply with exactly: OK", model=s.llm.model,
                              model_settings=model_settings(s, "intake"))
                from agents import RunConfig

                run_config = RunConfig(model_provider=services.model_provider) if services.model_provider else None
                result = await Runner.run(agent, "ping", max_turns=1, run_config=run_config)
                console.print(f"  [green]LLM reply:[/] {result.final_output!r}  "
                              f"tokens={result.context_wrapper.usage.total_tokens}")
                v = services.vision
                if v is None:
                    console.print(f"Vision: [yellow]off[/] (llm.vision.mode={s.llm.vision.mode})")
                else:
                    try:
                        ok, answer = await v.probe()
                        console.print(f"Vision: mode={v.mode} transport={v.backend.transport} model={v.model} "
                                      + ("[green]image understood[/]" if ok else "[yellow]unexpected answer[/]")
                                      + f" {answer[:80]!r}")
                    except Exception as exc:
                        console.print(f"Vision: [red]failed[/] mode={v.mode} model={v.model}: {exc}")
            hits = await services.searcher.search("OpenAI company profile", max_results=3)
            console.print(f"Search: [green]{len(hits)} hits[/] " + (hits[0].url if hits else ""))
            doc = await services.fetcher.fetch("https://example.com", use_cache=False)
            console.print(f"Fetch: [green]{doc.method} HTTP {doc.status}[/] '{doc.title}' {len(doc.text)} chars")
            console.print(f"Sandbox backend: {s.sandbox.backend}")
            from .report import charts, icons
            from .report.pdf import pdf_available

            pdf_ok, pdf_detail = pdf_available()
            console.print(
                "Report tools: "
                + f"graphviz={'[green]yes[/]' if charts.graphviz_available() else '[yellow]no (structure charts skipped)[/]'} "
                + (f"pdf=[green]{pdf_detail}[/] " if pdf_ok else f"pdf=[yellow]no ({pdf_detail[:80]})[/] ")
                + f"icons={'[green]yes[/]' if icons.exists('scale') else '[yellow]no[/]'}")
        finally:
            await services.aclose()

    asyncio.run(main())


@app.command()
def serve(
    host: str = typer.Option(None, "--host", help="Bind address (default: api.host, 127.0.0.1)."),
    port: int = typer.Option(None, "--port", help="Port (default: api.port, 8765)."),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Start the local web UI / API server (single user)."""
    import uvicorn

    from .api.app import create_app

    _setup_logging(verbose)
    services = _services()
    s = services.settings
    host, port = host or s.api.host, port or s.api.port
    if host not in ("127.0.0.1", "localhost", "::1"):
        console.print(f"[yellow]Binding to {host}: the API has no authentication; expose it only on a trusted network.[/]")
    console.print(f"DiligenceBrief web UI: [bold]http://{'localhost' if host in ('0.0.0.0', '::') else host}:{port}[/]")
    uvicorn.run(create_app(services), host=host, port=port, log_level="info" if verbose else "warning")


@app.command()
def search(query: str, news: bool = typer.Option(False, "--news"), n: int = typer.Option(8, "-n")) -> None:
    """Run a DDGS web/news search."""
    _setup_logging(False)

    async def main() -> None:
        services = _services(with_llm=False)
        try:
            hits = await services.searcher.search(query, kind="news" if news else "text", max_results=n)
            table = Table("#", "Title", "URL", "Date/Source", show_lines=False)
            for i, h in enumerate(hits, 1):
                table.add_row(str(i), h.title[:70], h.url, f"{h.date[:10]} {h.source}".strip())
            console.print(table)
        finally:
            await services.aclose()

    asyncio.run(main())


@app.command()
def fetch(url: str, render: bool = typer.Option(False, "--render", help="Force Playwright."),
          chars: int = typer.Option(1500, help="Characters of text to print.")) -> None:
    """Fetch a URL and show the extracted text."""
    _setup_logging(False)

    async def main() -> None:
        services = _services(with_llm=False)
        try:
            from .web.fetch import FetchError
            from .web.source_tier import classify_source

            try:
                doc = await services.fetcher.fetch(url, render=render, use_cache=False)
            except FetchError as exc:
                console.print(f"[red]Fetch failed:[/] {exc}")
                raise typer.Exit(1)

            console.print(Panel.fit(
                f"title: {doc.title}\nfinal_url: {doc.final_url}\nmethod: {doc.method}  status: {doc.status}\n"
                f"published: {doc.published}  site: {doc.site}  tier: {classify_source(doc.final_url)}\n"
                f"chars: {len(doc.text)} truncated={doc.truncated}", title="fetched"))
            console.print(doc.text[:chars], markup=False, highlight=False)
        finally:
            await services.aclose()

    asyncio.run(main())


# ---------------------------------------------------------------------------
# Investigation workflow
# ---------------------------------------------------------------------------
def _ask_text(label: str, required: bool = True) -> str:
    while True:
        value = Prompt.ask(label, default="" if not required else None) or ""
        if value.strip() or not required:
            return value.strip()


def _handle_interrupt(interrupt) -> dict:
    """Show an interrupt to the user and collect a decision."""
    p = interrupt.payload
    console.rule(f"[bold blue]Human review: {interrupt.kind}")
    console.print(Markdown(p.get("markdown", "")))
    console.rule()
    if interrupt.kind == "confirm_brief":
        brief = p["brief"]
        choices = ["confirm", "revise"] + (["select"] if brief.get("candidates") else [])
        action = Prompt.ask("Action", choices=choices, default="confirm")
        if action == "confirm":
            return {"action": "confirm", "notes": _ask_text("Notes for the planner (optional)", required=False)}
        if action == "select":
            cands = brief["candidates"]
            idx = int(Prompt.ask("Candidate number", choices=[str(i) for i in range(1, len(cands) + 1)]))
            c = cands[idx - 1]
            return {"action": "revise", "feedback": f"The intended subject is: {c['name']} — {c['description']} "
                                                    f"({c['distinguishing_facts']}). Re-scope the brief for this entity."}
        return {"action": "revise", "feedback": _ask_text("What should change in the brief?")}
    if interrupt.kind == "approve_plan":
        action = Prompt.ask("Action", choices=["approve", "drop", "revise"], default="approve")
        if action == "approve":
            return {"action": "approve"}
        if action == "drop":
            ids = _ask_text("Task ids to drop (comma separated)")
            return {"action": "approve", "drop_tasks": [x.strip().upper() for x in ids.split(",") if x.strip()]}
        return {"action": "revise", "feedback": _ask_text("How should the plan change?")}
    if interrupt.kind == "review_report":
        for kind, path in (p.get("files") or {}).items():
            console.print(f"{kind.upper():<5} [link=file://{path}]{path}[/link]")
        for f in p.get("figures") or []:
            console.print(f"  {f['id']} [{f['kind']}] {f['title']} → {f['section']}", highlight=False)
        for note in p.get("layout_review") or []:
            colour = "green" if note["verdict"] == "pass" else "yellow"
            console.print(f"  layout p{note['page']}: [{colour}]{note['verdict']}[/]", highlight=False)
        action = Prompt.ask("Action", choices=["accept", "revise", "figures", "research", "rebrief"], default="accept")
        if action == "accept":
            return {"action": "accept"}
        if action == "figures":
            return {"action": "figures", "feedback": _ask_text("What should change in the figures?")}
        if action == "revise":
            return {"action": "revise", "instructions": _ask_text("Revision instructions")}
        if action == "research":
            qs = _ask_text("Additional questions (separate with ';')")
            return {"action": "research", "questions": [q.strip() for q in qs.split(";") if q.strip()]}
        return {"action": "rebrief", "feedback": _ask_text("What was wrong with the scope/subject?")}
    raise typer.BadParameter(f"unknown interrupt {interrupt.kind}")


async def _drive(services, orchestrator, case_id: str) -> None:
    response = None
    while True:
        try:
            outcome = await orchestrator.advance(case_id, response)
        except Exception as exc:
            console.print(f"[bold red]Stage failed:[/] {type(exc).__name__}: {exc}")
            console.print(f"Progress is saved. Fix the problem and run: [bold]diligence resume {case_id}[/]")
            _print_usage(services, case_id)
            raise typer.Exit(1)
        response = None
        if outcome.interrupt:
            response = _handle_interrupt(outcome.interrupt)
            continue
        console.print(f"[bold]Case {case_id}:[/] {outcome.status} — {outcome.message}")
        if outcome.status == "done":
            latest = services.store.latest_report(case_id)
            if latest:
                files = (services.store.get_meta(case_id).get("report_files") or {}).get(str(latest[0]), {})
                for kind, path in files.items():
                    console.print(f"Report ({kind}): [link=file://{path}]{path}[/link]")
        _print_usage(services, case_id)
        return


def _print_usage(services, case_id: str) -> None:
    rows = services.store.usage_summary(case_id)
    if not rows:
        return
    table = Table("agent", "runs", "requests", "input tok", "output tok", "total tok", "time (s)", "failures",
                  title="Token usage")
    for r in rows:
        table.add_row(r["agent"], str(r["runs"]), str(r["requests"]), str(r["input_tokens"]), str(r["output_tokens"]),
                      str(r["total_tokens"]), f"{(r['duration_ms'] or 0) / 1000:.1f}", str(r["failures"]))
    console.print(table)


@app.command()
def run(
    request: str = typer.Argument(..., help="Investigation request, e.g. 'Due diligence on Hyflux Ltd'"),
    auto: bool = typer.Option(False, "--auto", help="Auto-approve all human checkpoints."),
    stop_after: Optional[str] = typer.Option(None, help="Pause after: brief | plan | research | verify | report"),
    quiet: bool = typer.Option(False, "-q", help="Hide tool-call events."),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Start a new investigation (interactive human-in-the-loop by default)."""
    _setup_logging(verbose)
    from .workflow.orchestrator import Orchestrator, OutOfScope

    async def main() -> None:
        services = _services()
        services.events.subscribe(lambda e: None if (quiet and e["kind"] == "tool_call") else _print_event(e))
        orch = Orchestrator(services, auto=auto, stop_after=stop_after)
        try:
            try:
                case_id = await orch.start(request)
            except OutOfScope as exc:
                console.print(f"[yellow]{exc}[/]")
                return
            except Exception as exc:
                console.print(f"[bold red]Intake failed:[/] {type(exc).__name__}: {exc}")
                raise typer.Exit(1)
            console.print(f"[bold]Case id:[/] {case_id}")
            await _drive(services, orch, case_id)
        finally:
            await services.aclose()

    asyncio.run(main())


@app.command()
def resume(
    case_id: str,
    auto: bool = typer.Option(False, "--auto"),
    stop_after: Optional[str] = typer.Option(None),
    quiet: bool = typer.Option(False, "-q"),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Resume a case from its persisted state."""
    _setup_logging(verbose)
    from .workflow.orchestrator import Orchestrator

    async def main() -> None:
        services = _services()
        services.events.subscribe(lambda e: None if (quiet and e["kind"] == "tool_call") else _print_event(e))
        try:
            await _drive(services, Orchestrator(services, auto=auto, stop_after=stop_after), case_id)
        finally:
            await services.aclose()

    asyncio.run(main())


@app.command()
def cases(limit: int = typer.Option(20, "-n")) -> None:
    """List investigations."""
    services = _services(with_llm=False)
    table = Table("case id", "title", "status", "tokens", "created")
    for c in services.store.list_cases(limit):
        table.add_row(c["id"], c["title"][:50], c["status"], str(c["total_tokens"]), c["created_at"][:19])
    console.print(table)


@app.command()
def show(
    case_id: str,
    what: str = typer.Argument(
        "summary", help="summary|brief|plan|tasks|findings|sources|evidence|datapoints|figures|assets|report|usage|events"),
) -> None:
    """Inspect a case."""
    from .render import render_brief, render_plan

    services = _services(with_llm=False)
    store = services.store
    case = store.get_case(case_id)
    if not case:
        console.print(f"[red]unknown case {case_id}[/]")
        raise typer.Exit(1)
    if what == "summary":
        console.print(Panel.fit(
            f"{case['title']}\nstatus: {case['status']}\ntokens: {case['total_tokens']}\nrequest: {case['request']}",
            title=case_id))
        for t in store.list_tasks(case_id):
            r = t["result"]
            console.print(f"  {t['id']} [{t['status']}] {t['task'].title}"
                          + (f" — {len(r.finding_ids)} findings, coverage {r.coverage_score}/10" if r else "")
                          + (f" — {t['error']}" if t["error"] else ""))
    elif what == "brief":
        b = store.latest_brief(case_id)
        console.print(Markdown(render_brief(b[1])) if b else "no brief")
    elif what == "plan":
        p = store.latest_plan(case_id)
        console.print(Markdown(render_plan(p[1])) if p else "no plan")
    elif what == "tasks":
        for t in store.list_tasks(case_id):
            console.print(Panel(t["result"].model_dump_json(indent=1) if t["result"] else t["status"],
                                title=f"{t['id']} {t['task'].title}"))
    elif what == "findings":
        table = Table("id", "task", "status", "conf", "kind", "risk", "statement", "evidence")
        for f in store.list_findings(case_id):
            table.add_row(f.id, f.task_id, f.status, f.confidence, f.kind, "⚠" if f.risk_flag else "",
                          f.statement, ",".join(f.evidence_ids))
        console.print(table)
    elif what == "sources":
        table = Table("id", "tier", "method", "chars", "title", "url")
        for s in store.list_sources(case_id):
            table.add_row(s.id, s.tier, s.method, str(s.chars), s.title[:50], s.final_url)
        console.print(table)
    elif what == "evidence":
        for e in store.list_evidence(case_id):
            console.print(f"[bold]{e.id}[/] ({e.source_id}, {e.created_by}) {e.note}\n   “{e.quote[:300]}”", highlight=False)
    elif what == "datapoints":
        table = Table("id", "metric", "entity", "period", "value", "unit", "evidence")
        for d in store.list_datapoints(case_id):
            table.add_row(d.id, d.metric, d.entity, d.period, f"{d.value:,.6g}", d.unit, d.evidence_id)
        console.print(table)
    elif what == "figures":
        table = Table("id", "v", "status", "kind", "title", "section", "origin", "review")
        for f in store.list_figures(case_id):
            table.add_row(f.id, str(f.report_version), f.status, f.kind, f.title[:40], f.section[:24], f.origin,
                          f.review[:60])
        console.print(table)
    elif what == "assets":
        table = Table("id", "status", "kind", "licence", "title", "url")
        for a in store.list_assets(case_id):
            table.add_row(a.id, a.status, a.kind, a.license[:30], a.title[:40], a.url[:60])
        console.print(table)
    elif what == "report":
        r = store.latest_report(case_id)
        console.print(Markdown(r[2]) if r else "no report")
    elif what == "usage":
        _print_usage(services, case_id)
    elif what == "events":
        for e in store.list_events(case_id):
            console.print(f"{e['ts'][11:19]} {e['kind']:<12} {e['agent']:<16} {e['message']}", highlight=False, markup=False)
    else:
        console.print(f"[red]unknown view {what}[/]")


@app.command()
def export(
    case_id: str,
    fmt: str = typer.Option("md", "--format", "-f", help="md | html | pdf"),
    out: Path = typer.Option(None, "-o", help="Output path"),
    rebuild: bool = typer.Option(False, "--rebuild", help="Re-render the documents from stored data first."),
) -> None:
    """Export the latest report (Markdown, HTML or PDF)."""
    import shutil

    from .report.publisher import publish

    services = _services(with_llm=False)
    r = services.store.latest_report(case_id)
    if not r:
        console.print("[red]no report yet[/]")
        raise typer.Exit(1)
    version = r[0]
    files = (services.store.get_meta(case_id).get("report_files") or {}).get(str(version), {})
    if rebuild or fmt not in files or not Path(files[fmt]).exists():
        if fmt not in services.settings.report.formats:
            services.settings.report.formats = [*services.settings.report.formats, fmt]

        async def main() -> dict:
            try:
                return await publish(services, case_id, version, layout_review=False)
            finally:
                await services.aclose()

        files = asyncio.run(main())["files"]
    if fmt not in files:
        console.print(f"[red]{fmt} could not be produced[/] (see `diligence check` for missing tools)")
        raise typer.Exit(1)
    out = out or Path(f"{case_id}_report_v{version}.{fmt}")
    shutil.copyfile(files[fmt], out)
    console.print(f"written {out}")


@app.command()
def illustrate(
    case_id: str,
    feedback: str = typer.Option("", "--feedback", help="Instructions for the illustrator."),
    quiet: bool = typer.Option(False, "-q"),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Redo the figures of the latest report version and re-publish its documents."""
    _setup_logging(verbose)
    from .report.publisher import publish
    from .roles.illustrator import run_illustration

    async def main() -> None:
        services = _services()
        if not quiet:
            services.events.subscribe(_print_event)
        try:
            latest = services.store.latest_report(case_id)
            if latest is None:
                console.print("[red]no report yet[/]")
                raise typer.Exit(1)
            version, report = latest[0], latest[1]
            brief = services.store.latest_brief(case_id)
            stats = await run_illustration(services, case_id, version, report, brief[1] if brief else None,
                                           feedback=feedback)
            result = await publish(services, case_id, version)
            console.print(f"figures: {stats}")
            for kind, path in result["files"].items():
                console.print(f"{kind.upper():<5} [link=file://{path}]{path}[/link]")
            _print_usage(services, case_id)
        finally:
            await services.aclose()

    asyncio.run(main())


@app.command()
def ask(case_id: str, question: str, verbose: bool = typer.Option(False, "-v")) -> None:
    """Ask a follow-up question about a case (conversation memory in sessions.db)."""
    _setup_logging(verbose)
    from .roles.qa import ask as qa_ask

    async def main() -> None:
        services = _services()
        services.events.subscribe(_print_event)
        try:
            answer = await qa_ask(services, case_id, question)
            console.print(Markdown(str(answer)))
        finally:
            await services.aclose()

    asyncio.run(main())


# ---------------------------------------------------------------------------
# Learn stage
# ---------------------------------------------------------------------------
@app.command()
def learn(case_id: str, verbose: bool = typer.Option(False, "-v")) -> None:
    """Draft lesson proposals from a case and keep its approved plan as a few-shot example."""
    _setup_logging(verbose)
    from .learning.gate import learn_from_case

    async def main() -> None:
        services = _services()
        try:
            if services.store.get_case(case_id) is None:
                console.print(f"[red]unknown case {case_id}[/]")
                raise typer.Exit(1)
            result = await learn_from_case(services, case_id)
        finally:
            await services.aclose()
        console.print(f"{result.signals} signal(s) | proposed lesson ids: {result.proposed or 'none'} | "
                      f"exemplar: {result.exemplar or '-'}")
        for reason in result.screened_out:
            console.print(f"  screened out – {reason}", style="yellow", markup=False)
        if result.proposed:
            console.print("Review them with: diligence learnings")

    asyncio.run(main())


@app.command()
def learnings(
    action: str = typer.Argument("list", help="list | show | approve | reject | disable"),
    learning_id: int = typer.Argument(0, help="Learning id (for show / approve / reject / disable)."),
    status: Optional[str] = typer.Option(None, "--status", help="Filter the list: proposed | approved | ..."),
    content: Optional[str] = typer.Option(None, "--content", help="Edited lesson text when approving."),
) -> None:
    """Learning inbox: review what the Learn stage proposed; only approved items reach the prompts."""
    from .learning.repo import LearningRepo

    services = _services(with_llm=False)
    repo = LearningRepo(services.db)
    if action == "list":
        table = Table("id", "kind", "scope", "status", "uses", "title", "case")
        for item in repo.list(status=status):
            table.add_row(str(item.id), item.kind, item.scope, item.status, str(item.uses), Text(item.title[:60]),
                          item.source_case_id or "")
        console.print(table)
        return
    item = repo.get(learning_id)
    if item is None:
        console.print(f"[red]unknown learning id {learning_id}[/]")
        raise typer.Exit(1)
    decisions = {"approve": "approved", "reject": "rejected", "disable": "disabled"}
    if action in decisions:
        item = repo.decide(learning_id, decisions[action], content=content)
        console.print(f"learning {item.id} is now {item.status}")
    elif action != "show":
        console.print(f"[red]unknown action {action!r}[/]")
        raise typer.Exit(2)
    console.print(Panel(Text(f"{item.content}\n\nwhy: {item.rationale}"),  # Text: no markup parsing
                        title=Text(f"#{item.id} {item.kind} → {item.scope} ({item.status}) – {item.title}")))


@app.command("learn-eval")
def learn_eval(
    case: list[str] = typer.Option([], "--case", help="Reuse cases that already have a brief (repeatable)."),
    suite: Optional[Path] = typer.Option(None, "--file", help="JSON list of {request, want?, avoid?}."),
    want: str = typer.Option("", help="Dimensions the reviewer wants covered, comma-separated "
                                      "(default: the supplier-screening set)."),
    avoid: str = typer.Option("", help="Dimensions to leave out (default: esg_reputation, business_operations)."),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Before/after evaluation of the Learn stage: the planner with learning off vs on, same brief."""
    _setup_logging(verbose)
    from .learning.evaluate import SUPPLIER_AVOID, SUPPLIER_SUITE, SUPPLIER_WANT, compare_case, prepare_case, save_results

    want_dims = [x.strip() for x in want.split(",") if x.strip()] or SUPPLIER_WANT
    avoid_dims = [x.strip() for x in avoid.split(",") if x.strip()] or SUPPLIER_AVOID
    items = json.loads(suite.read_text("utf-8")) if suite else ([] if case else SUPPLIER_SUITE)

    async def main() -> list:
        services = _services()
        rows = []
        try:
            jobs = [(cid, want_dims, avoid_dims) for cid in case]
            for item in items:
                console.print(f"preparing brief: {item['request']}", style="dim", markup=False)
                cid = await prepare_case(services, item["request"])
                jobs.append((cid, item.get("want") or want_dims, item.get("avoid") or avoid_dims))
            for cid, w, a in jobs:
                console.print(f"planning twice (learning off / on): {cid}", style="dim")
                rows.append(await compare_case(services, cid, w, a))
            console.print(f"results saved to {save_results(services, rows)}", style="dim", markup=False)
        finally:
            await services.aclose()
        return rows

    rows = asyncio.run(main())
    table = Table("subject", "learning", "tasks", "wanted covered", "avoided present", "planner tokens",
                  "learned ids", "dimensions")
    for r in rows:
        for label, s in (("off", r.off), ("on", r.on)):
            table.add_row(Text(r.subject[:28]) if label == "off" else "", label, str(s.tasks),
                          f"{s.want_covered}/{len(r.want)}", str(s.avoid_present), f"{s.tokens:,}",
                          ",".join(map(str, s.learned_ids)) or "-", Text(", ".join(s.dimensions)))
    console.print(table)
    if rows:
        n = len(rows)
        mean = lambda f: sum(f(r) for r in rows) / n  # noqa: E731
        console.print(
            f"Mean over {n} case(s) – wanted covered: {mean(lambda r: r.off.want_covered):.2f} → "
            f"{mean(lambda r: r.on.want_covered):.2f}; avoided present: {mean(lambda r: r.off.avoid_present):.2f} → "
            f"{mean(lambda r: r.on.avoid_present):.2f}; planner tokens: {mean(lambda r: r.off.tokens):,.0f} → "
            f"{mean(lambda r: r.on.tokens):,.0f}", markup=False)


@app.command("sandbox-test")
def sandbox_test(
    llm: bool = typer.Option(False, "--llm", help="Also let an LLM agent use the sandbox tools."),
) -> None:
    """Check the configured sandbox backend (container isolation, tools, library sync)."""
    _setup_logging(False)

    async def main() -> None:
        services = _services(with_llm=llm)
        s = services.settings
        try:
            if not services.sandbox.enabled:
                console.print("[yellow]sandbox.backend is 'none'; set it to 'docker' or 'unix_local'[/]")
                return
            base = s.data_dir / "sandbox-test"
            library = base / "library"
            library.mkdir(parents=True, exist_ok=True)
            (library / "S1.txt").write_text("Acme Corp reported revenue of 120 in 2023 and 150 in 2024.\n")
            console.print(f"Backend: [bold]{s.sandbox.backend}[/] image={s.sandbox.docker_image}")
            async with services.sandbox.open(workspace_dir=base / "workspace", library_dir=library,
                                             on_warning=lambda m: console.print(f"[red]{m}[/]")) as sbx:
                if sbx is None:
                    raise typer.Exit(1)
                (library / "S2.txt").write_text("Archived after the sandbox started.\n")
                console.print(f"  {await sbx.sync_library()}")
                checks = {
                    "user": "id -un",
                    "workspace": "pwd && ls library work",
                    "python": "python3 -c 'import pandas, pypdf; print(\"pandas\", pandas.__version__)'",
                    "network": "python3 -c 'import socket; socket.create_connection((\"1.1.1.1\", 53), 3)' "
                               "&& echo REACHABLE || echo 'no network (expected)'",
                    "memory limit": "cat /sys/fs/cgroup/memory.max 2>/dev/null || echo n/a",
                    "pids limit": "cat /sys/fs/cgroup/pids.max 2>/dev/null || echo n/a",
                    "secrets": "env | grep -ci api_key || true",
                }
                for label, cmd in checks.items():
                    res = await sbx.exec(cmd, timeout=30)
                    out = (res.stdout or res.stderr).decode("utf-8", "replace").strip().replace("\n", " | ")
                    console.print(f"  {label:<13} {out}", highlight=False, markup=False)
                if llm:
                    from agents import RunConfig, Runner

                    agent = services.sandbox.build_agent(
                        library_dir=library, name="sandbox_probe", model=s.llm.model,
                        instructions="You are testing a sandbox. Use the tools as asked and report results briefly.",
                    )
                    result = await Runner.run(
                        agent,
                        "1) list_files('library'); 2) run_python to read library/S1.txt and compute revenue "
                        "growth in percent; 3) write_file the result to work/growth.txt; 4) report.",
                        max_turns=10, run_config=RunConfig(sandbox=sbx.run_config()),
                    )
                    console.print(Panel(str(result.final_output), title="agent"))
            exported = sorted(p.relative_to(base) for p in (base / "workspace").rglob("*") if p.is_file())
            console.print(f"  exported work files: {[str(p) for p in exported] or '-'}")
        finally:
            await services.aclose()

    asyncio.run(main())


def main() -> None:  # entry point for `diligence`
    app()


if __name__ == "__main__":
    sys.exit(main())
