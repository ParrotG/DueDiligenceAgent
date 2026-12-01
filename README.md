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
Clarify agent ⇄ user ── quick identity scoping, purpose, 5-8 answerable questions
   │                     [HUMAN] reply / select, edit, add questions
   ▼
Supervisor (stateless rounds over the investigation board)
   ├─ delegates research tasks ──► Research agents (parallel)
   │                                 search, follow links, read PDFs page by page,
   │                                 record references [n]: excerpts + source assessment
   ├─ answers the questions, records observations → hypotheses → conclusions (claims)
   ├─ Reviewer: checks the reasoning, proposes alternative explanations, flags omissions,
   │            posts progress notes and asks the user non-blocking questions
   └─ dispatches more research until the questions are answered or shown to be unverifiable
   │ finish (after the reviewer's check)
   ▼
Report writer ── storyline first, conclusions per theme, numeric citations [n] + APA references
   └─ Illustrator (sub-agent) ── charts whose values are checked against the cited references,
                                 visual self-review, evidence screenshots, licensed images
   │
   ▼
Publisher ── Markdown + HTML (web review) + PDF (WeasyPrint), optional visual layout check
   │
   ▼
[HUMAN] accept / revise / redo figures / research more
   │ revise
   ▼
Editor ── local changes applied block by block (figures kept, straight to Publisher);
          report-wide changes go back to the report writer

Memory (alongside every stage)
  any agent ── note_lesson ──► Memory curator ── add / update / merge / retire, case or global
                                     │            (inferred global changes wait for [HUMAN] approval)
  every agent run ◄── "Lessons and preferences" for its role (this case first, then global)
```

Key design points:

* **Questions first**: the clarify agent and the user agree on bounded, answerable questions
  before any research starts. It is the only blocking checkpoint before the report review; later
  questions from the agents never block the work (they state the default they assume).
* **Supervisor and reviewer**: the supervisor works like an investigator: it spots anomalies,
  proposes explanations, prioritises them by decision impact and dispatches research that looks for
  supporting and disconfirming evidence. The reviewer tests the inference, looks for alternative
  mechanisms and missing directions, and must be satisfied (no blocking comment) before the report is
  written. The supervisor runs in stateless rounds over a persisted board, so its context stays small
  and an interrupted case resumes where it stopped.
* **One evidence layer: references**: research agents record the relevant passages of a source
  as a reference `[n]` (verbatim quotes verified against the archived text, or marked summaries)
  together with an assessment of provenance, independence and incentives, consistency and
  timeliness. Every agent cites `[n]`; conclusions may go beyond single sources when the
  reasoning is visible. The report numbers citations in order of appearance and prints an
  APA-style reference list with the key excerpts.
* **Deep reading**: archived pages keep their hyperlinks (`list_links` ranks them for the question)
  so agents can follow sub-pages, linked filings and cited reports. PDFs are converted with
  docling's model-free native pipeline into page-marked, layout-preserving text (table rows stay on
  one line); agents read pages (`read_pdf_pages`), search them (page numbers in results) and look
  at a rendered page with the vision model (`view_pdf_page`) for charts, scans or complex tables.
* **Reports that conclude**: the writer states what the evidence shows, leaves out what is merely
  unknown, and collects material unverifiable points (what is missing, why, how to obtain it) in
  one section. Key risks carry a severity, or `unverified` for a material concern that could be
  neither confirmed nor ruled out.
* **Live token usage, no token limit**: token use is counted per model response and shown live
  (per agent on the Overview). It is not limited; the investigation is bounded by the supervisor's
  round cap, a reference number of research tasks and per-agent turn / search / fetch caps.
* **Report checked as rendered**: the report Markdown subset (paragraphs, lists, sub-headings,
  tables) is rendered to HTML/PDF; a render check flags text that would show as raw Markdown or a
  broken table, and the editor fixes it on the rendered block listing (plus the PDF layout review).
* **Memory: agents learn, you stay in control**: agents nominate what is worth learning while they
  work (`note_lesson`; the case assistant's `remember`): a preference you stated or revealed in a
  revision, a method that worked or failed, a site that blocks access. A memory curator checks each
  nomination against the existing lessons and your own words, then adds, updates, merges or
  retires lessons, scoped to *this case* or to *all investigations* (the swap-the-subject test). A
  deterministic gate verifies quotes of your words, keeps lessons that name the subject with its
  case, and lets inferred lessons for all investigations apply only after you approve them. Each
  role's prompt carries the lessons for that role; the activity log shows which were used.
* **Shared document library per case**: every fetched page is archived once
  (`data/cases/<id>/library`) and indexed with SQLite FTS5 so all agents can search and re-read it.
* **Execution sandbox per research task**: research agents get shell (`exec_command`), `run_python`,
  `read_file` / `write_file` / `list_files` and `sync_library` inside a separate, hardened Docker
  container (no network, non-root, CPU/memory/PID limits, read-only copy of the case library
  including the original PDFs). If Docker is unavailable the agents continue without it.
* **Traceable figures**: charts are rendered by deterministic code (Matplotlib timelines and metric
  charts, Graphviz ownership diagrams); every metric value must be stated in the reference it
  cites. Chart rules are enforced in code: bars start at zero, one y-axis, consistent units.
* **Multimodal review through a generic interface**: images (figures, candidate images, PDF pages,
  rendered report pages) go to a vision model as standard `image_url` parts (any OpenAI-compatible
  multimodal endpoint) or through LiteLLM's provider-native APIs, either in a separate call
  (`tool` mode) or to the agent's own model (`native` mode).
* **Conservative image policy**: external images only from Wikimedia Commons under an allow-list of
  open licences, with attribution; no images of identifiable people by default.
* **One report source, two views**: the report is rendered once to HTML (Jinja2) and, through
  WeasyPrint (CSS Paged Media), to PDF. Every paragraph, table row and figure carries a stable
  `data-block` id for reviewer annotations.
* **Web UI** (React + AG-UI): case management on the left; overview, live agent monitoring,
  investigation board, reference library, figures and report review in the middle; checkpoints
  (including the proposed scope) and a case assistant on the right. Every agent run streams as an
  AG-UI sub-agent with its text, reasoning and tool calls.
* **Resilient runs**: transient provider errors are retried (Agents SDK model retries) and an
  interrupted run resumes from its completed steps; a research task that still fails keeps the
  references it recorded (`partial`) and can be retried from the web UI.

## Tech stack

| Layer | Choice |
|---|---|
| Agents | OpenAI Agents SDK (`openai-agents`), Chat Completions or Responses API |
| Web | DDGS metasearch, HTTPX + Trafilatura extraction (+ hyperlinks), docling-slim native PDF pipeline (pypdf fallback), Playwright fallback for JS pages |
| Storage | SQLite `cases.db`: cases, scope, board, tasks, sources (FTS5), references, reports, events, usage, spans, memory (lessons, nominations, history) |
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

* `config.toml` (project root): non-secret defaults (models, limits, search, fetch, sandbox…).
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
* **Middle**: *Overview* (stage stepper, questions / claims / references, token use, reviewer
  progress notes) · *Activity* (live agent
  cards with streamed text / reasoning / tool calls, full event log) · *Board* (agreed questions and
  answers, claims, reviewer comments, research tasks with results) · *References* (references with
  excerpts and assessments, archived sources; drawer with the APA entry and the archived text with
  highlighted excerpts) · *Figures* · *Report* (review view with annotations, or the PDF) ·
  *Compare* (block-level diff between versions).
* **Right**: everything that needs your decision: the open checkpoint (the proposed scope with
  question selection and a comment box to revise it, report review: accept, revise from annotations, redo figures, more research),
  the agents' non-blocking questions (answer or keep their assumption), lessons learned in this
  case that wait for your approval, and the case assistant, which answers from the case data and
  can act (answer a checkpoint or an agent's question, pause / resume, pass something to remember)
  after your approval.
* **Top bar**: run status, live token usage, pause / cancel / resume; memory, settings and system check.
* **Memory** (brain icon): every lesson with its scope, roles, origin (from you / learned), the
  evidence and change history, and how often it was used; approve or reject proposals, edit, move
  between *this case* and *all investigations*, retire, delete, add your own, export / import JSON.
  *Noted in this case* lists the agents' nominations and what the curator did with each.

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
uv run diligence run "Due diligence on Wirecard AG" --auto --stop-after scope
uv run diligence resume <case_id>          # continue a paused / interrupted case

uv run diligence cases                     # list cases
uv run diligence show <case_id> summary    # also: scope board tasks sources references
                                           #       figures assets report usage events
uv run diligence export <case_id> -f pdf   # md | html | pdf (add --rebuild to re-render)
uv run diligence sandbox-test [--llm]      # check sandbox isolation and tools
uv run diligence illustrate <case_id>      # redo figures of the latest report version and re-publish
```

Reports are written to `data/cases/<case_id>/reports/report_v<N>.{md,html,pdf}` (downloaded from
the web UI as `<subject>_report.<ext>`); figures to `data/cases/<case_id>/figures/v<N>/`.

## Tests

```bash
cd backend
uv run pytest -q
```

The test suite runs fully offline: a role-aware fake LLM and fake web layer drive the complete
multi-agent workflow (clarify dialogue → supervisor rounds with parallel research → reviewer gate →
report writer with the illustrator sub-agent → editor revisions), including the checkpoints, the
render check and editor fixes, the memory (nomination → curator → gate → prompts, approvals), the web API (AG-UI streams, board, references, annotations, assistant approvals),
the CLI, PDF page tools, link ranking and failure handling.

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
    storage/             SQLite schema, repository, document library (FTS5, quote check, links, PDFs)
    references.py        reference library: recording, APA entries, digests
    vision.py            multimodal interface (OpenAI-compatible / LiteLLM)
    sandbox/             sandbox provider, hardened Docker client, workspace tools
    report/              house style, Lucide icons, charts, images, HTML template, PDF, publisher
    web/                 search (DDGS), fetch (HTTPX/Trafilatura/Playwright, links), PDF text
                         (docling native pipeline) and page rendering, source tiers
    roles/               agents: clarify, supervisor, research, reviewer, synthesizer (writer),
                         illustrator, editor, memory curator; board and research tools, prompts, runner
    workflow/            orchestrator state machine (HITL interrupts), investigation loop
    memory.py            memory: nominations, curator queue, gate, prompt injection, user actions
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
