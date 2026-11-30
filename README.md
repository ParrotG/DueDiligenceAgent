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
Synthesizer ── story-line report citing findings [F#] → evidence → sources, plus a figure plan
   │
   ▼
Illustrator ── charts from verified data, visual self-review, evidence screenshots, licensed images
   │
   ▼
Publisher ── Markdown + HTML (web review) + PDF (WeasyPrint), optional visual layout check
   │
   ▼
[HUMAN] accept / revise / redo figures / research more / go back to the brief
   │ revise
   ▼
Editor ── local changes applied block by block (figures kept, straight to Publisher);
          report-wide changes go back to the Synthesizer for a rewrite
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
* **Execution sandbox per research task**: researchers get shell (`exec_command`), `run_python`,
  `read_file` / `write_file` / `list_files` and `sync_library` inside a separate, hardened Docker
  container (no network, non-root, CPU/memory/PID limits, read-only copy of the case library).
  `work/` is exported to `data/cases/<id>/workspaces/<task>/` afterwards. If Docker is unavailable
  the agents continue without the sandbox.
* **Evidence salvage**: when a researcher runs out of turns, it gets a short phase in which it can
  only record evidence from pages it already read (no further searching) before answering.
* **Traceable figures**: researchers record quantitative datapoints (`record_datapoint`) that are
  accepted only if the number appears in a verified quote. Charts (Matplotlib timeline, risk
  heatmap and metric charts; Graphviz ownership diagrams) are rendered by deterministic code from
  datapoints and findings only, so each figure traces back as G# → D#/F# → E# → S#. Chart rules
  are enforced in code: bars start at zero, one y-axis, consistent units, print textures.
* **Multimodal review through a generic interface**: an illustrator agent inspects its own charts,
  candidate images and the rendered PDF pages with a vision model. Images are sent as standard
  `image_url` parts (any OpenAI-compatible multimodal endpoint, e.g. DeepSeek) or through LiteLLM's
  provider-native APIs (e.g. Gemini), either as a separate review call (`tool` mode) or directly
  to the agent's own model (`native` mode).
* **Conservative image policy**: external images only from Wikimedia Commons under an allow-list of
  open licences, with attribution; no images of identifiable people by default. Key quotes are
  shown as live-page screenshots with the passage highlighted, or as evidence cards rendered from
  the archived text when the live page has changed.
* **One report source, two views**: the report is rendered once to HTML (Jinja2 template, cover
  with risk badge, contents with page numbers, key-risk table, figures with captions and alt text,
  linked citations, evidence and source appendices, responsible-AI statement, Lucide icons). The
  same page is the web review view and, through WeasyPrint (CSS Paged Media), the PDF. Every
  paragraph, table row and figure carries a stable `data-block` id for reviewer annotations.
* **Web UI** (React + AG-UI): case management on the left, live monitoring / evidence library /
  report review in the middle, checkpoints and a case assistant on the right. The workflow and the
  assistant stream over the [AG-UI protocol](https://github.com/ag-ui-protocol/ag-ui) using the
  official OpenAI Agents SDK integration (`ag-ui-openai-agents`); every agent run appears as a
  sub-agent with its streamed text, reasoning and tool calls. Reviewers annotate the report (text
  selections anchored to blocks) instead of editing it, and request revisions from the annotations.
* **Resilient runs**: transient provider errors are retried (Agents SDK model retries) and an
  interrupted run resumes from its completed steps; a research task that still fails keeps its
  last draft (`partial`) and can be retried from the web UI. Token usage is recorded and shown
  live per case and per agent (no budget cut-off).
* **Learn stage** (`learning/`, in-context learning across cases): reviewer feedback at the
  checkpoints and the run's weak spots (critic issues, unsupported findings, rejected quotes) are
  distilled by a learning analyst into short lessons that wait in a learning inbox until a human
  approves them; reviewer-approved plans become anonymised few-shot examples for the planner (plus
  hand-written seed examples for intake and planner); a deterministic, bandit-style source
  reputation is computed from verified evidence. Approved items are appended to the prompts of the
  matching agent roles and every use is logged (`learning_applied` events).

## Tech stack

| Layer | Choice |
|---|---|
| Agents | OpenAI Agents SDK (`openai-agents`), Chat Completions or Responses API |
| Web | DDGS metasearch, HTTPX + Trafilatura extraction, pypdf, Playwright fallback for JS pages |
| Storage | SQLite: `cases.db` (investigations) and `sessions.db` (conversation memory), decoupled |
| Sandbox | Agents SDK sandbox: hardened `DockerSandboxClient` (default) or `unix_local` |
| Reports | Jinja2 HTML + WeasyPrint (PDF), Matplotlib, Graphviz, pypdfium2 (page previews), Lucide icons |
| API | FastAPI: REST + AG-UI (SSE) endpoints, background runs decoupled from connections |
| Web UI | React 19, TypeScript, Vite, Tailwind CSS 4, Radix UI, TanStack Query, `@ag-ui/client`, React Flow |
| Vision | OpenAI-compatible `image_url` requests or LiteLLM (provider-native, e.g. Gemini) |
| Packaging | Docker Compose (backend image with Playwright Chromium + built web UI, sandbox image) |
| Tooling | `uv` (Python 3.12), `pytest`, `pnpm` (Node 24) |


## Setup

### Option A: local (uv)

Requirements: [uv](https://docs.astral.sh/uv/), internet access.

```bash
cd backend
uv sync                                   # creates .venv with Python 3.12 and all dependencies
uv run playwright install chromium        # JS-rendering fallback and evidence screenshots
```

Optional system packages for full report output on the host (all included in the Docker image):
Graphviz (`dot`, ownership diagrams) and Pango (WeasyPrint PDF export; present on most desktop
Linux systems). `uv run diligence check` reports what is available.

Web UI (Node 24 + pnpm):

```bash
cd frontend
pnpm install
pnpm build            # -> frontend/dist, served by `diligence serve`
# or, while developing: `pnpm dev` (http://localhost:5173, proxies /api to :8765)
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
| API flavour | `config.toml` `llm.api` | `chat_completions` (any compatible provider), `responses`, or `litellm` (provider-native, e.g. model `gemini/gemini-2.5-flash`) |
| Per-role models | `config.toml` `[llm.role_models]` | e.g. a stronger model for `synthesizer` |
| Structured output | `config.toml` `llm.structured_output` | `json_schema` (OpenAI), `json_object` (e.g. DeepSeek), `prompt` |
| Reasoning effort | `config.toml` `llm.reasoning_effort`, per role in `[llm.role_reasoning_effort]` | `""` (provider default), `low`, `medium`, `high`, … |
| Provider extras | `config.toml` `[llm.extra_body]` | vendor-specific request fields, e.g. a thinking toggle |
| Vision | `config.toml` `[llm.vision]` | `mode` = `tool` / `native` / `off`; empty `model`/`base_url` inherit `[llm]` |
| Vision key (if separate) | `.env.local`: `DILIGENCE_LLM__VISION__API_KEY` | defaults to the main key |
| Report output | `config.toml` `[report]` | formats (`md`, `html`, `pdf`), figure limits, licence allow-list, page size |
| Web server | `config.toml` `[api]` | host / port (default `127.0.0.1:8765`), assistant turns |

To use Gemini natively: `llm.api = "litellm"`, `llm.model = "gemini/<model>"`, empty `base_url`,
`llm.vision.mode = "native"`, and the Gemini API key as `DILIGENCE_LLM__API_KEY`.

Any setting can be overridden with `DILIGENCE_<SECTION>__<KEY>` environment variables. Settings
changed in the web UI (Settings dialog; non-secret fields only) are written to
`data/settings.override.toml`, which sits between `.env.local` and `config.toml`.

### Option B: Docker Compose

Requirements: Docker with Compose v2.

```bash
cp .env.local.example .env.local          # fill in DILIGENCE_LLM__API_KEY
./scripts/compose-env.sh                  # writes .env (your UID/GID + docker socket group)
docker compose build                      # backend image (incl. web UI) + sandbox image
docker compose up backend                 # web UI on http://localhost:8765
docker compose run --rm backend check
docker compose run --rm backend sandbox-test
docker compose run --rm backend run "Due diligence on Hyflux Ltd"
docker compose run --rm backend show <case_id> report
```

`config.toml` is mounted read-only and `./data` is shared with the host, so cases created in the
container can be inspected with the host CLI and vice versa. The backend talks to the Docker
daemon through `/var/run/docker.sock` to start sandbox containers; access to the socket is
root-equivalent on the host, so only run trusted backend code.

When running the CLI on the host with `sandbox.backend = "docker"`, build the sandbox image first:
`docker compose build sandbox`.

## Usage (web UI)

```bash
cd backend
uv run diligence serve                     # http://localhost:8765 (single user, localhost only)
```

* **Left**: cases (status, open checkpoints, risk), new investigation, report downloads per version.
* **Middle**: *Overview* (stage stepper, counts, token use) · *Activity* (live agent cards with
  streamed text / reasoning / tool calls, full event log) · *Plan* (brief and tasks with results) ·
  *Evidence* (findings, quotes, sources, datapoints; drawer with the evidence chain, the archived
  text with highlighted quotes and a reviewer verdict) · *Figures* · *Report* (review view with
  annotations, or the PDF) · *Compare* (block-level diff between versions).
* **Right**: the open checkpoint (edit and confirm the brief, edit / drop / add plan tasks, accept
  or revise the report from annotations, redo figures, add research) and the case assistant, which
  answers from the case data and can act (answer a checkpoint, pause / resume) after your approval.
* **Top bar**: run status, live token usage, pause / cancel / resume; learning inbox (badge = lessons
  awaiting review); settings and system check.

Runs continue in the background when the browser is closed; reopening the case catches up.

## Usage (CLI)

Run from `backend/`:

```bash
uv run diligence config                    # effective configuration (key masked)
uv run diligence check                     # smoke test: LLM, vision, search, fetch, report tools
uv run diligence search "Hyflux restructuring" --news
uv run diligence fetch https://en.wikipedia.org/wiki/Hyflux

# Full investigation with human-in-the-loop checkpoints
uv run diligence run "Due diligence on Hyflux Ltd as a potential water-treatment partner"

# Unattended, or stage by stage
uv run diligence run "Due diligence on Wirecard AG" --auto
uv run diligence run "Due diligence on Wirecard AG" --auto --stop-after brief
uv run diligence resume <case_id>          # continue a paused / interrupted case

uv run diligence cases                     # list cases
uv run diligence show <case_id> summary    # also: brief plan tasks findings sources evidence
                                           #       datapoints figures assets report usage events
uv run diligence export <case_id> -f pdf   # md | html | pdf (add --rebuild to re-render)
uv run diligence ask <case_id> "Who audited the company?"   # follow-up Q&A with memory
uv run diligence sandbox-test [--llm]      # check sandbox isolation and tools
uv run diligence illustrate <case_id>      # redo figures of the latest report version and re-publish
uv run diligence learn <case_id>           # Learn stage on demand (also runs when a report is accepted)
uv run diligence learnings                 # learning inbox; then: learnings show|approve|reject|disable <id>
uv run diligence learn-eval [--case <id>]  # before/after: planner with learning off vs on (same brief)
```

Reports are written to `data/cases/<case_id>/reports/report_v<N>.{md,html,pdf}`; figures to
`data/cases/<case_id>/figures/v<N>/`.

## Tests

```bash
cd backend
uv run pytest -q
```

The test suite runs fully offline: a role-aware fake LLM and fake web layer drive the complete
multi-agent workflow (brief → plan → researcher/critic loops → verification → report → Q&A),
including human-in-the-loop interrupts, the web API (AG-UI streams, annotations, assistant
approvals), the CLI and failure handling.

`frontend/scripts/agui-check.mjs` drives a running server with the official `@ag-ui/client`
(event-sequence verification on) through the checkpoints and an assistant approval.

## Project layout

```
config.toml              global defaults          .env.local   secrets (git-ignored)
backend/
  src/diligence/
    config.py            settings loader          llm.py       SDK/client wiring
    services.py          service container
    schemas.py           pydantic models          render.py    Markdown rendering
    observability.py     event bus + trace store  cli.py       Typer CLI
    live.py              live AG-UI event hub (per-client window tracking)
    api/                 FastAPI app: REST routes, AG-UI workflow + assistant endpoints,
                         background run manager, settings overrides
    storage/             SQLite schema, repository, document library (FTS5, quote check)
    vision.py            multimodal interface (OpenAI-compatible / LiteLLM)
    sandbox/             sandbox provider, hardened Docker client, workspace tools
    report/              house style, Lucide icons, charts, images, HTML template, PDF, publisher
    web/                 search (DDGS), fetch (HTTPX/Trafilatura/pypdf/Playwright), source tiers
    roles/               agents: intake, brief, planner, worker (researcher+critic),
                         verifier, synthesizer, illustrator, qa; tools, prompts, runner
    workflow/            orchestrator state machine (HITL interrupts)
    learning/            Learn stage: lesson gate, few-shot exemplars, source reputation, prompt injection
  tests/                 offline tests (fake LLM + fake web)
frontend/                web UI (React + Vite + Tailwind; AG-UI client)
sandbox/Dockerfile       agent sandbox image (python, data tools, matplotlib, graphviz; non-root)
docker-compose.yml       backend + sandbox images      scripts/compose-env.sh  compose .env helper
docs/                    assignment brief, developer guide (Chinese)
data/                    runtime data (git-ignored)
```

## Third-party assets

Icons: [Lucide](https://lucide.dev) (ISC License), vendored in
`backend/src/diligence/report/assets/`. External images are downloaded per case from Wikimedia
Commons with their licence and attribution recorded.

## Disclaimer

Output is an automated preliminary screening of public information, not legal, financial or
investment advice. Verify material findings with primary records.
