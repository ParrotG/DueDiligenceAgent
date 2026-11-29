# DiligenceBrief

A multi-agent system that produces **preliminary due-diligence briefs** on organisations
(primarily public companies) from publicly available sources. It is built on the
[OpenAI Agents SDK](https://github.com/openai/openai-agents-python) and works with any
OpenAI-compatible endpoint.

Built for the CA6123 *Agentic AI and Applications* group project.

## How it works

```
User request
   │
   ▼
Intake router ── out of scope? ──► polite refusal
   │
   ▼
Research Brief agent ── profile, aliases, control structure, history, ambiguity ──► [HUMAN] confirm / revise / pick entity
   │
   ▼
Research Planner ── focused sub-questions (tasks) ──► [HUMAN] approve / drop / revise
   │
   ▼
Research Workers (parallel), each a Researcher ⇄ Critic loop
   web search → fetch & archive → record verbatim evidence → findings → critique → refine
   │
   ▼
Fact-Checker ── deterministic quote re-check + LLM support judgement + corroboration
   │
   ▼
Synthesizer ── story-line report citing findings [F#] → evidence → sources
   │
   ▼
[HUMAN] accept / revise / research more / go back to the brief
```

Key design points:

* **Evidence discipline**: agents can only cite evidence recorded with `record_evidence`, which
  verifies the quote against the archived page text (exact or near-exact match). Findings without
  verifiable evidence are discarded; the fact-checker re-verifies every quote; report citations to
  unknown findings are stripped.
* **Shared document library per case**: every fetched page is archived once (`data/cases/<id>/library`)
  and indexed with SQLite FTS5 so all agents can search and re-read it (agentic RAG).
* **Resumable state machine** with persisted human-in-the-loop checkpoints (interrupts).
* **Observability**: workflow events, token usage per agent run and Agents SDK trace spans are stored
  in SQLite.
* **Optional execution sandbox** for researcher agents: Agents SDK `UnixLocalSandboxClient`
  (development) or `DockerSandboxClient` (separate container, network disabled).

## Tech stack

| Layer | Choice |
|---|---|
| Agents | OpenAI Agents SDK (`openai-agents`), Chat Completions or Responses API |
| Web | DDGS metasearch, HTTPX + Trafilatura extraction, pypdf, Playwright fallback for JS pages |
| Storage | SQLite: `cases.db` (investigations) and `sessions.db` (conversation memory), decoupled |
| Sandbox | Agents SDK sandbox (`unix_local` / `docker`) |
| Tooling | `uv` (Python 3.12), `pytest` |

Planned: FastAPI + SSE API, React front-end (`pnpm`), Docker Compose packaging, learning gate.

## Setup

Requirements: [uv](https://docs.astral.sh/uv/), internet access.

```bash
cd backend
uv sync                                   # creates .venv with Python 3.12 and all dependencies
uv run playwright install chromium        # optional: JS-rendering fallback for fetches
```

Configuration:

* `config.toml` (project root): non-secret defaults (models, budgets, search, fetch, sandbox…).
* `.env.local` (project root, git-ignored): secrets. Copy `.env.local.example` and fill in:

```bash
cp .env.local.example .env.local
# DILIGENCE_LLM__API_KEY=sk-...
```

LLM endpoint settings (`config.toml`, section `[llm]`, or environment variables):

| Setting | Where | Example |
|---|---|---|
| API key | `.env.local`: `DILIGENCE_LLM__API_KEY` | `sk-...` |
| Endpoint | `config.toml` `llm.base_url` or `DILIGENCE_LLM__BASE_URL` | empty = official OpenAI |
| Model | `config.toml` `llm.model` or `DILIGENCE_LLM__MODEL` | `gpt-5-mini` |
| API flavour | `config.toml` `llm.api` | `chat_completions` (any compatible provider) or `responses` |
| Per-role models | `config.toml` `[llm.role_models]` | e.g. a stronger model for `synthesizer` |
| Structured output | `config.toml` `llm.structured_output` | `json_schema` (OpenAI), `json_object` (e.g. DeepSeek), `prompt` |
| Reasoning effort | `config.toml` `llm.reasoning_effort`, per role in `[llm.role_reasoning_effort]` | `""` (provider default), `low`, `medium`, `high`, … |
| Provider extras | `config.toml` `[llm.extra_body]` | vendor-specific request fields, e.g. a thinking toggle |

Any setting can be overridden with `DILIGENCE_<SECTION>__<KEY>` environment variables.

## Usage (CLI)

Run from `backend/`:

```bash
uv run diligence config                    # effective configuration (key masked)
uv run diligence check                     # smoke test: LLM, search, fetch
uv run diligence search "Hyflux restructuring" --news
uv run diligence fetch https://en.wikipedia.org/wiki/Hyflux

# Full investigation with human-in-the-loop checkpoints
uv run diligence run "Due diligence on Hyflux Ltd as a potential water-treatment partner"

# Unattended, or stage by stage
uv run diligence run "Due diligence on Wirecard AG" --auto
uv run diligence run "Due diligence on Wirecard AG" --auto --stop-after brief
uv run diligence resume <case_id>          # continue a paused / interrupted case

uv run diligence cases                     # list cases
uv run diligence show <case_id> summary    # also: brief plan tasks findings sources evidence report usage events
uv run diligence export <case_id> -o report.md
uv run diligence ask <case_id> "Who audited the company?"   # follow-up Q&A with memory
uv run diligence sandbox-test              # requires sandbox.backend = unix_local | docker
```

Reports are also written to `data/cases/<case_id>/reports/report_v<N>.md`.

## Tests

```bash
cd backend
uv run pytest -q
```

The test suite runs fully offline: a role-aware fake LLM and fake web layer drive the complete
multi-agent workflow (brief → plan → researcher/critic loops → verification → report → Q&A),
including human-in-the-loop interrupts, the CLI and failure handling.

## Project layout

```
config.toml              global defaults          .env.local   secrets (git-ignored)
backend/
  src/diligence/
    config.py            settings loader          llm.py       SDK/client wiring
    services.py          service container        sandbox.py   execution sandbox
    schemas.py           pydantic models          render.py    Markdown rendering
    observability.py     event bus + trace store  cli.py       Typer CLI
    storage/             SQLite schema, repository, document library (FTS5, quote check)
    web/                 search (DDGS), fetch (HTTPX/Trafilatura/pypdf/Playwright), source tiers
    roles/               agents: intake, brief, planner, worker (researcher+critic),
                         verifier, synthesizer, qa; tools, prompts, runner
    workflow/            orchestrator state machine (HITL interrupts)
  tests/                 offline tests (fake LLM + fake web)
docs/                    assignment brief, developer guide (Chinese)
data/                    runtime data (git-ignored)
```

## Disclaimer

Output is an automated preliminary screening of public information, not legal, financial or
investment advice. Verify material findings with primary records.
