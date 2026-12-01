"""CLI test: interactive human-in-the-loop session driven through Typer's runner."""

from __future__ import annotations

from typer.testing import CliRunner

from diligence import cli


def test_cli_interactive_run_and_show(services, monkeypatch):
    monkeypatch.setattr(cli, "_services", lambda with_llm=True: services)
    services.aclose = _noop  # keep the shared fixture open across commands
    # confirm_scope (ambiguous) -> reply -> confirm, drop Q2, add a question (no notes) -> accept report
    answers = "reply\nThe SGX-listed one\nedit\nQ2\nAny contract losses?\n\naccept\n"
    result = CliRunner().invoke(cli.app, ["run", "Due diligence on Acme Water", "-q"], input=answers)
    assert result.exit_code == 0, result.output
    assert "Human review: confirm_scope" in result.output and "done" in result.output
    case_id = services.store.list_cases()[0]["id"]
    qs = [q.question for q in services.store.list_items(case_id, "question")]
    assert qs == ["Is Acme Water involved in material litigation since 2019?", "Any contract losses?"]
    for view in ("summary", "scope", "board", "tasks", "sources", "references", "report", "usage", "events"):
        r = CliRunner().invoke(cli.app, ["show", case_id, view])
        assert r.exit_code == 0, r.output


async def _noop():
    return None
