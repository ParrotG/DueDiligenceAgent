"""CLI test: interactive human-in-the-loop session driven through Typer's runner."""

from __future__ import annotations

from typer.testing import CliRunner

from diligence import cli


def test_cli_interactive_run_and_show(services, monkeypatch):
    monkeypatch.setattr(cli, "_services", lambda with_llm=True: services)
    services.aclose = _noop  # keep the shared fixture open across commands
    # confirm_brief(ambiguous) -> select candidate 1 -> confirm (no notes) -> approve plan -> accept report
    answers = "select\n1\nconfirm\n\napprove\naccept\n"
    result = CliRunner().invoke(cli.app, ["run", "Due diligence on Acme Water", "-q"], input=answers)
    assert result.exit_code == 0, result.output
    assert "Human review: confirm_brief" in result.output and "done" in result.output
    case_id = services.store.list_cases()[0]["id"]
    for view in ("summary", "findings", "sources", "report", "usage", "events"):
        r = CliRunner().invoke(cli.app, ["show", case_id, view])
        assert r.exit_code == 0, r.output


async def _noop():
    return None
