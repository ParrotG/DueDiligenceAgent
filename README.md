# Due Diligence Agent

A Google ADK assistant that researches companies from public sources and produces a cited draft for review. It moves through a Research Brief, a Research Planner, parallel Research Workers, and a Research Evaluator. Each worker checks its own evidence and follows up on useful gaps before handing off a subquestion report.

## Setup

Install [uv](https://docs.astral.sh/uv/) and sync the Python 3.11 environment.

```bash
uv sync --locked
cp -n .env.local.example .env.local
```

Set `GEMINI_API_KEY` or `GOOGLE_API_KEY` in the project root's `.env.local`. The default model is `gemini-4-neon` with medium thinking. Edit [config.toml](config.toml) to change research budgets or pass `--model` to override the model for one run.

## Run an investigation

```bash
uv run --locked python -m due_diligence.cli --trace
```

Describe the subject, the decision the research should inform, and any scope or source restrictions. The assistant asks a focused question when the brief identifies material ambiguity. It retains the brief, plan, subquestion reports, and draft for the life of the current case.

```text
Research whether IANA's example.com domain is available for registration. Use the official page at https://www.iana.org/help/example-domains.
/brief
/status
/revise Put the answer in the first sentence and keep the citation.
/approve
```

For a company-name-only investigation, the workers first try to locate public originals. If the case has no readable original after that pass, the assistant asks for an official website or announcement link. Paste the public HTTP(S) URL in the same session. If the brief encounters a 404 before obtaining a readable original, the assistant requests a replacement immediately. A readable replacement updates the brief and starts planning, or resumes the existing plan when workers have already run. An inaccessible link leaves the case open for another source.

Use `/status` before approving to see each research question, its evaluation status, rounds, and any stopping reason. It reads the current case without a model call. Use `/brief` to view the recorded brief, `/restart [scope]` to return to the brief, `/reset` to clear the case, or `/quit` to exit. You can also give draft feedback in plain language. Use `--prompt` for a single request.

The stages can use Google Search for discovery, URL Context for interpretation, and HTTPX to fetch public HTML, text, JSON, XML, and text-bearing PDF originals. Grounded Google Search responses appear in a temporary local preview. Use `--preview-search` to keep it available in batch mode. The native ADK SkillToolset loads unmodified upstream [research skills](skills/UPSTREAM.md) and their bundled reference files on demand.

## Development

```bash
uv run --locked python -m unittest discover -s tests -v
```

Tests run without live API calls. The [Chinese architecture guide](docs/architecture.zh-CN.md) describes the graph, research state, source tools, and skill loading.

## Three-case evaluation

From the repository root, run `.venv/bin/python -m tests.case_eval` for the offline video demo. Each case prints the expected behavior, actual reply, workflow stages, document requests and PASS/FAIL. The exit code is nonzero on failure. The replay uses scripted agent responses, the application workflow and fixed fictional documents.

Run `.venv/bin/python -m tests.case_eval --live` to use the configured Gemini model on the same cases. Enter the key at the hidden prompt. Documents and discovery tools remain controlled so the only external dependency is Gemini. This mode consumes API quota and its results can vary.

## Claim evidence checks

Every document slice the agents read gets an evidence ID (`E1`, `E2`, …) with its URL, PDF page or text offset and the retrieved text. The Research Evaluator cites these IDs beside shareholding, voting-rights and control conclusions and registers each one with `record_claim`, a tool only the evaluator receives. [evidence.py](due_diligence/evidence.py) then checks each claim in code. It confirms the evidence was read in this case and that the quoted excerpt can be located (page and paragraph). It also checks that the figure, company, holder and reporting period match and that the excerpt covers the claimed measure. For example, 55% of ordinary shares does not establish 55% of voting rights. Control conclusions are interpretive, so they always go to the reviewer with the excerpt. Unsupported claims, uncited ownership figures and missing voting-rights evidence join the evidence gaps shown before approval, and `/status` lists each claim's result.

Run `.venv/bin/python -m tests.claim_eval` for four offline cases: a supported current-period voting disclosure, an ordinary-share disclosure cited as voting rights, a prior-period figure, and an excerpt missing from the original. Add `--live` to let Gemini write the drafts for the first three cases from the same fixed documents.
