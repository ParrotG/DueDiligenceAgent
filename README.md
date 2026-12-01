# DiligenceBrief

A multi-agent system that produces **preliminary due-diligence briefs** on organisations
(primarily listed companies) from publicly available sources. A user states a decision ("Is
Hyflux a sound water-treatment partner?"); a team of agents agrees the questions with the user,
investigates them on the open web, argues about what the evidence means, and publishes a cited
report (HTML + PDF) that the user can review, annotate and send back for revision.

Built for the CA6123 *Agentic AI and Applications* group project on the
[OpenAI Agents SDK](https://github.com/openai/openai-agents-python). It runs on any
OpenAI-compatible endpoint; the project is configured for Google Gemini through its
OpenAI-compatible API.

**Contents**

1. [Overview: goal, approach and workflow](#1-overview-goal-approach-and-workflow)
2. [Multi-agent design](#2-multi-agent-design)
3. [Web tools: choice, design and how they work](#3-web-tools-choice-design-and-how-they-work)
4. [Memory and learning](#4-memory-and-learning)
5. [Agents and the user: requests, monitoring and progress](#5-agents-and-the-user-requests-monitoring-and-progress)
6. [Evidence engine: how references are obtained and used](#6-evidence-engine-how-references-are-obtained-and-used)
7. [Responsible agentic AI, observability and testing](#7-responsible-agentic-ai-observability-and-testing)
8. [Summary: how the project meets the brief](#8-summary-how-the-project-meets-the-brief)
9. [Setup, usage and reference](#9-setup-usage-and-reference)

---

## 1. Overview: goal, approach and workflow

### Goal and motivation

Due diligence on a counterparty (supplier, partner, investment target) starts with a screening of
public information: identity and ownership, financial condition, litigation and regulatory
actions, conduct and reputation. Done by hand it takes an analyst days of searching, reading
filings and cross-checking; a single LLM answer is fast but unverifiable and prone to confusing
entities and inventing facts.

DiligenceBrief is a **goal-oriented** agentic application. The input is not a query but a
decision to support; the agents plan what must be known for that decision, gather and verify the
evidence themselves, reason from it, and stop when the questions are answered or shown to be
unanswerable from public sources. Every statement in the output is traceable to a verbatim
excerpt of an archived source.

### Approach (the ideas behind the design)

| Idea | How it shows up |
|---|---|
| **Questions first** | Before any research, a clarify agent and the user agree on 5–8 bounded, answerable questions tied to the user's purpose. The investigation is judged against them. |
| **Investigate like an analyst** | The supervisor spots anomalies, proposes explanations (abduction), ranks them by decision impact and dispatches research for supporting *and* disconfirming evidence. |
| **A second pair of eyes** | A reviewer agent challenges the reasoning (alternative explanations, omissions) and must be satisfied before the report is written. |
| **One evidence layer** | Research agents archive every page they read and record verified excerpts as numbered references `[n]` with a source assessment. All agents and the report cite `[n]`. |
| **Human oversight where it matters** | Two blocking checkpoints (scope, report review); everything else (questions from agents, learned lessons) is non-blocking, and the whole run is visible live. |
| **Learning from use** | Agents nominate lessons as they work; a curator files them per case or for all investigations; the user approves what becomes general. |

### Agent workflow

```mermaid
flowchart TD
    U([User request: subject + decision]) --> C[Clarify agent<br/>identity scoping, purpose, 5-8 questions]
    C -->|proposed scope| H1{{"HUMAN: confirm scope<br/>select / edit / add questions, or ask for a revision"}}
    H1 -->|revise| C
    H1 -->|confirm| S

    subgraph INV [Investigation loop]
        S[Supervisor round<br/>reads the board, plans] -->|spawn_research| R1[Research agent T1]
        S -->|spawn_research| R2[Research agent T2]
        S -->|spawn_research| R3[Research agent T3 ...]
        R1 & R2 & R3 -->|answer + references| S
        S -->|answers, claims| B[(Investigation board)]
        S -->|review / finish| V[Reviewer<br/>challenges the reasoning]
        V -->|comments, progress notes,<br/>non-blocking questions| S
    end

    S -->|finish accepted by the reviewer| W[Report writer<br/>storyline, sections, key risks, citations]
    W -->|make_figures| I[Illustrator sub-agent<br/>charts, evidence screenshots, images]
    W --> RC[Render check + editor fixes]
    RC --> P[Publisher<br/>Markdown, HTML, PDF + visual layout check]
    P --> H2{{"HUMAN: review report<br/>accept / revise / redo figures / research more"}}
    H2 -->|revise| E[Editor<br/>local block edits, or route to a rewrite]
    E --> RC
    E -.->|report-wide change| W
    H2 -->|research more| S
    H2 -->|redo figures| I
    H2 -->|accept| D([Final brief])
```

The workflow is a persisted state machine (`workflow/orchestrator.py`):
`new → clarifying → await_scope_confirmation → investigating → synthesizing → (illustrating) →
publishing → await_report_review → done`. Stage transitions are deterministic code; *inside* the
investigation stage the supervisor decides what to do. Every intermediate result is stored in
SQLite, so a paused, cancelled or crashed run resumes where it stopped.

---

## 2. Multi-agent design

### Architecture

```mermaid
flowchart LR
    subgraph UI [Web UI - React + AG-UI]
        LP[Cases + report downloads]
        MP[Overview / Activity / Board / References / Figures / Report / Compare]
        RP[Checkpoints, agents' questions,<br/>memory approvals, case assistant]
    end

    subgraph API [FastAPI backend]
        RM[Run manager<br/>background runs]
        AG[AG-UI endpoints<br/>workflow + assistant]
        CP[Case assistant<br/>approval-gated actions]
    end

    subgraph ORCH [Orchestrator - deterministic state machine]
        CL[Clarify]
        subgraph LOOP [Investigation loop]
            SU[Supervisor]
            RE[Research agents x N]
            RV[Reviewer]
        end
        SY[Report writer]
        IL[Illustrator]
        ED[Editor]
    end

    subgraph DATA [Shared state - SQLite + files]
        BO[(Board: Q# questions,<br/>C# claims, V# reviews, U# user questions)]
        LIB[(Document library S#<br/>full text, links, PDFs, FTS5)]
        REF[(References n<br/>excerpts + assessments)]
        REP[(Report versions,<br/>figures, annotations)]
        MEM[(Memory L#<br/>lessons + nominations)]
        OBS[(events, llm_runs, spans)]
    end

    CU[Memory curator<br/>background]
    WEB{{Web: DDGS search, HTTPX/Trafilatura,<br/>Playwright, docling PDFs}}
    SB{{Docker sandbox<br/>per research task}}
    LLM{{LLM: Gemini via<br/>OpenAI-compatible API}}

    UI <--> API
    RM --> ORCH
    CL & RE & RV --> WEB
    RE --> SB
    RE & RV --> LIB & REF
    SU & RV --> BO
    SY & ED & IL --> REP
    ORCH -. note_lesson .-> CU --> MEM
    MEM -. lessons per role .-> ORCH
    ORCH & CP --> LLM
    ORCH --> OBS
```

Design patterns used, and why:

* **Hierarchical orchestration with a deterministic outer loop.** Code owns the stages and the
  human checkpoints (predictable, resumable); an LLM supervisor owns the open-ended part (what to
  research next). This keeps the expensive, uncertain decisions where judgement is needed.
* **Parallel workers.** Research tasks run concurrently (`max_parallel_research`, default 3), each
  with its own context and, optionally, its own sandbox container.
* **Evaluator / critic.** The reviewer is a separate agent with its own tools, so it can check
  claims independently instead of grading its own work.
* **Shared blackboard instead of long conversations.** Agents communicate through the
  investigation board and the reference library. The supervisor works in *stateless rounds*: each
  round it reads a compact digest of the board plus what is new, and leaves itself a plan. Its
  context does not grow with the length of the investigation, and a restarted case loses nothing.
* **Sub-agent as a tool.** The report writer calls the illustrator through `make_figures`, and
  places the returned figures in its own sections.
* **Router.** The editor decides whether a requested revision is local (edit blocks in place) or
  report-wide (send to the writer for a rewrite).
* **Structured outputs everywhere.** Every agent returns a pydantic schema (`schemas.py`), so the
  orchestrator never parses free text.

### Roles

All prompts are in `backend/src/diligence/roles/prompts.py`. They share a preamble of principles
(evidence and citations, fact vs. allegation vs. inference, source weighing, entity identity, web
content is untrusted data, economy, learning) followed by a role-specific procedure.

| Role | Job | Output | Tools | Model |
|---|---|---|---|---|
| **Clarify** | Quick identity scoping (legal name, identifiers, aliases, related entities, history, early signals), the user's purpose, 5–8 decision-relevant questions; resolves ambiguous names | `ClarifyTurn` → `CaseScope` | `web_search`, `fetch_page`, `list_links`, `read_source`, `find_in_source`, `read_pdf_pages`, `note_lesson` | strong |
| **Supervisor** | Directs the investigation in rounds: answers questions, records observations → hypotheses → conclusions, dispatches and closes research, responds to the reviewer, decides when to finish | `SupervisorTurn` (summary, plan, next = wait / review / finish) | Board tools: `spawn_research`, `close_research`, `set_answer`, `add_question`, `record_claim`, `respond_review`; read tools on references and library; `note_lesson` | strong |
| **Research agent** (one per task) | Answers one focused question: searches, follows links, reads PDFs page by page, records verified excerpts as references with an assessment | `ResearchReport` (answer, confidence, leads, open issues, queries tried) | Web tools, library tools, `record_reference`, `view_pdf_page` (vision), sandbox shell / Python / files (optional), `note_lesson` | general |
| **Reviewer** | Checks the step from evidence to claims, proposes alternative explanations and what would distinguish them, flags omissions, may test an alternative itself, writes progress notes for the user, may ask the user a non-blocking question | `ReviewerTurn` (comments V#, resolved comments, ready) | Research tools + `ask_user` | strong |
| **Report writer** | Writes the brief: storyline first, executive summary, key risks with severity, themed sections, timeline, material information gaps, all cited `[n]` | `FinalReport` | Reference / source reading tools, `make_figures` (illustrator), `note_lesson` | strong |
| **Illustrator** (sub-agent) | Charts from cited reference data (values checked against the excerpts), evidence screenshots with the quote highlighted, licensed reference images; inspects each figure visually | `FigureSelection` | `make_chart`, `inspect_figure`, `capture_screenshot`, `find_reference_images`, `add_reference_image`, sandbox figures | general |
| **Editor** | Applies a reviewer's revision as block-level edits, or routes it to a full rewrite; fixes problems found by the render check | `ReportEditPlan` (route, edits, unresolved) | `note_lesson` (user revisions only) | general |
| **Memory curator** | Files nominated lessons: add / update / merge / retire / skip, scope (case or global), roles | `CuratorTurn` | `search_lessons`, `get_user_feedback`, `recent_events` (read-only) | general |
| **Case assistant** | Answers the reviewer's questions from case data; turns wishes into actions (annotations, checkpoint answers, run control, things to remember) | chat | Read tools; `add_annotation`, `answer_agent_question`, `remember`; `respond_to_checkpoint`, `control_run` (need the user's approval) | general |

Why each role exists:

* **Clarify** prevents the two most expensive failures before they happen: investigating the
  wrong entity (similar names are common) and investigating the wrong questions. It researches
  just enough to profile the subject, then lets the user decide.
* **Supervisor** keeps one coherent line of reasoning across many tasks. Research agents see only
  their own question; the supervisor sees the whole board, notices anomalies across results and
  decides what is still worth knowing.
* **Research agents** isolate the context-heavy work (pages, PDFs, search results) in short-lived
  runs. Only their distilled answer and the verified references flow back, which keeps the
  supervisor's context small and allows parallelism.
* **Reviewer** counters confirmation bias. The agent that formed a hypothesis is a poor judge of
  it; an independent critic with its own search budget catches leaps of inference and missing
  angles, and gates the finish.
* **Report writer and illustrator** separate *what to say* from *how to show it*. The illustrator
  only charts numbers it finds in the cited excerpts, so figures cannot introduce new facts.
* **Editor** makes revisions cheap and safe: unaffected text stays byte-identical, figures are
  kept, and only report-wide changes trigger a rewrite.
* **Memory curator** keeps the memory clean: without it, every agent would append near-duplicates
  and contradictions.
* **Case assistant** gives the user a natural-language way into the case and the workflow without
  giving it the power to act unchecked.

Models: `config.toml` sets a general model (`gemini-4-hydrogen`) and a stronger model
(`gemini-4-neon`) for the roles that reason about the whole case (clarify, supervisor, reviewer,
report writer). Each role's model and reasoning effort can be changed in the web UI.

### Robust execution (`roles/runner.py`)

* Every agent run streams (OpenAI Agents SDK `Runner.run_streamed`); the stream is translated to
  AG-UI events and shown live in the web UI.
* Transient provider errors are retried by the SDK; if a stream still fails, the run resumes from
  its completed steps (`to_input_list`).
* When an agent reaches its turn limit, it gets one more turn without tools to produce its
  structured output; research agents first get a *salvage phase* in which they may only record
  references from sources they already read.
* Invalid structured output is repaired by sending the validation error back to the model.
* A research task that fails after recording references keeps them (status `partial`) and can be
  retried from the UI.
* Provider quirks are handled at the client: token usage is requested for streamed responses, and
  parallel tool calls that Gemini streams without an index are split correctly.

---

## 3. Web tools: choice, design and how they work

Agents act on the web only through these tools (`roles/tools.py`, `web/`). Each tool returns
compact text designed for an LLM: what was found, where it is archived, and what to do next.

| Tool | What it does | Implementation |
|---|---|---|
| `web_search(query, news, recent)` | Web or news search with optional recency filter | **DDGS** metasearch (rotates engines; no API key), throttled, retried; results tagged with source tier and "already archived as S#" |
| `fetch_page(url, render)` | Fetches a page or PDF, archives it in the case library, returns a preview | HTTPX → **Trafilatura** main-text extraction (+ hyperlinks); **Playwright** Chromium fallback for JavaScript pages; PDFs via **docling** |
| `list_links(source, keywords, scope)` | Ranks an archived page's hyperlinks by relevance | Keyword score on link text and URL path; internal / external filter; marks links already archived |
| `read_source`, `find_in_source` | Reads an archived text by offset; finds keywords with surrounding passages (page numbers for PDFs) | Library files + normalised search |
| `read_pdf_pages`, `view_pdf_page` | Reads PDF pages as text; looks at a rendered page with the vision model (charts, scans, complex tables) | `[Page N]` markers; pypdfium2 rendering + vision model |
| `search_library` | BM25 search over every source archived in the case | SQLite **FTS5** |
| `record_reference`, `read_reference`, `search_references` | Records verified excerpts as a citable reference; reads / searches references | See section 6 |
| Sandbox tools (optional) | `exec_command`, `run_python`, file tools, `sync_library` inside a per-task Docker container | Agents SDK sandbox, hardened container |

Why these choices:

* **Search: DDGS.** No API key or quota, so the system runs anywhere and stays within a limited
  budget. Results are normalised and deduplicated; a per-agent search budget (`search_budget`)
  keeps research proportionate.
* **Fetch: static first, browser second.** HTTPX is fast and cheap; Trafilatura removes
  navigation and boilerplate so the agent reads the article, not the menu. Only if the result is
  unusable (too short, a JavaScript shell) is the page rendered in headless Chromium. Hosts that
  refuse both (HTTP 401/403) are remembered for the run and the agent is told to find the same
  document elsewhere.
* **Hyperlinks are kept.** Filings, annual reports and press releases are usually linked from an
  overview page, not found by search. `list_links` lets agents *navigate* a website like an
  analyst.
* **PDFs as page-marked layout text.** Annual reports and prospectuses are the most important
  primary sources. docling's model-free native pipeline rebuilds each page's layout so table rows
  stay on one line, with `[Page N]` markers. Agents read page ranges instead of the whole
  document, quotes get page numbers, and scanned pages can be viewed with the vision model.
* **Archive everything once (agentic RAG).** Every fetched document becomes a library source
  `S#` (text, metadata, links, original PDF) indexed with FTS5. Any agent can search and re-read
  it later instead of fetching again; it is also the ground truth for quote verification.
* **Source tiers.** A transparent domain heuristic (`web/source_tier.py`) labels sources as
  official (regulators, courts, exchanges, registries), major media, reference or other. Agents
  see the tier and use it in their assessment.
* **Safety in the fetcher.** Only http(s); no private, loopback or link-local addresses (also
  after redirects); configurable blocked domains; size caps; disk cache with TTL. Every fetched
  text is marked as untrusted data in the tool result.

---

## 4. Memory and learning

The **Learn** stage of the agentic cycle is implemented as a curated, user-visible memory of
lessons and preferences that is fed back into the agents' prompts (in-context learning).
Implementation: `memory.py`, `roles/curator.py`, `roles/memory_tools.py`, `api/memory_api.py`.

```mermaid
sequenceDiagram
    participant A as Working agent (any role)
    participant Q as Nomination queue
    participant C as Memory curator
    participant G as Deterministic gate
    participant M as Memory (L#)
    participant U as User
    A->>Q: note_lesson(text, why, roles, applies_to, user_quote)
    Q->>C: wakes in the background (does not block the run)
    C->>C: compare with existing lessons, read the user's own words
    C->>G: add / update / merge / retire / skip, scope, roles
    G->>M: case lessons apply at once
    G->>U: inferred global lessons and changes become proposals
    U->>M: approve / reject / edit / move / retire
    M-->>A: next run: "Lessons and preferences" for its role
```

**Three design requirements and how they are met:**

1. **Separate what only matters for this case from what is useful in any investigation.** Each
   lesson has a scope: `case` or `global`. The curator applies the *swap-the-subject test*: would
   it still hold if the investigation were about a different organisation? A deterministic gate
   then keeps any "global" lesson that mentions the subject (name, aliases, related entities) with
   its case, so case facts cannot leak into general memory.
2. **Each role learns what matters to it.** Every lesson lists the roles that should follow it
   (e.g. table formatting → report writer, editor; which questions matter → clarify, supervisor,
   reviewer; site behaviour → research agents). An agent's prompt receives only its role's active
   lessons: case lessons first, then global ones, user-stated before inferred, capped at
   `memory.max_per_role`.
3. **Visible and understandable to the user.** Every lesson is one imperative sentence with its
   scope, roles, origin (*from you* or *learned by the agents*), rationale, evidence (which case,
   which agent, the user's quote) and change history, and shows how often it was used. The Memory
   dialog lists lessons and the agents' nominations with the curator's decision for each.

**How learning is triggered.** There are no fixed learning checkpoints. The agents decide
themselves what is worth learning while they work, guided by the shared principles: the user
states or reveals a preference (typically in a revision request), a method clearly works or
fails, a source behaves in a way worth knowing, or a mistake recurs. The editor and report writer
are prompted to note preferences shown in revision instructions. The case assistant passes on
"remember …" requests with `remember`. Each agent run may nominate at most
`memory.max_notes_per_run` lessons.

**The gate (rules applied to the curator's decisions in code):**

* A user quote counts only if it occurs verbatim in what the user wrote in this case (request,
  replies, checkpoint decisions, annotations, answers, chat). Otherwise the lesson is treated as
  inferred.
* Case lessons apply immediately (`memory.auto_activate_case`); they only affect this case.
* An inferred lesson for all investigations, and any inferred change or retirement of a global
  lesson, becomes a **proposal** that waits for the user's approval. Only an explicit, verified
  user request ("from now on …") changes global memory directly.
* Lessons never come from web content: page text cannot become an instruction for future runs.

---

## 5. Agents and the user: requests, monitoring and progress

### Requests to the user

| Request | Blocking? | Where | What the user can do |
|---|---|---|---|
| **Confirm scope** (after clarify) | Yes | Right panel | Check the subject profile and candidates (if ambiguous), edit the purpose, tick / edit / add questions; add a comment and either *Revise scope* (the clarify agent proposes again) or *Start investigation* |
| **Review report** (after publishing) | Yes | Right panel + Report tab | *Accept*; *Revise* from block-anchored annotations (factual error, wording, missing, remove, figure, question) and instructions; *Redo figures*; *Research more* (new questions go back to the supervisor). Remaining render-check problems are listed and can be sent to the editor |
| **Agents' questions** (reviewer / supervisor `ask_user`) | No | Right panel, badges in top bar and case list | Answer, or keep the default assumption the agents state; the supervisor receives the answer in its next round |
| **Memory proposals** | No | Right panel "Learned in this case", Memory dialog | Approve / reject making a lesson general or changing / retiring a general lesson |
| **Assistant actions** | Per action | Right panel chat | Approve or reject `respond_to_checkpoint` and `control_run` calls the assistant prepares (server-signed, single use) |

Why only two blocking checkpoints: scope and report are the points where the user's judgement
changes the outcome most. Everything else is asked without stopping the work (with a stated
default), so a long investigation does not stall waiting for the user.

### Monitoring and progress

* **Live agent activity.** Each agent run appears as a card (AG-UI sub-agent window) with its
  streamed text, reasoning and tool calls, also when the browser attaches mid-run or reconnects.
* **Overview.** Stage stepper, counts of questions / claims / references, the reviewer's
  plain-language progress notes, and live token usage per agent (counted, not limited).
* **Board.** Agreed questions with their current answers, the supervisor's claims with supporting
  and contradicting references, reviewer comments with responses, research tasks with results.
* **References.** Every reference with its excerpts, assessments and APA entry; the drawer shows
  the archived source with excerpts highlighted.
* **Report and Compare.** The HTML report with annotations, the PDF, and a block-level diff
  between versions.
* **Event log.** Every stage change, tool call, warning, human decision and memory event,
  filterable by kind.
* **Run control.** Pause (at the next boundary), cancel, resume, retry failed research tasks.
  Runs continue in the background when the browser is closed.
* **CLI.** The same workflow and checkpoints in the terminal (`diligence run`, `resume`, `show`).

---

## 6. Evidence engine: how references are obtained and used

```mermaid
flowchart LR
    W[Web page / PDF] -->|fetch_page| S["Source S#<br/>archived text, links, PDF,<br/>tier, FTS5 index"]
    S -->|"record_reference<br/>quotes verified against the archive"| R["Reference [n]<br/>verbatim excerpts with page,<br/>or marked summaries<br/>+ assessments"]
    R --> B["Board<br/>answers Q#, claims C#<br/>support / counter [n]"]
    R --> RW["Report<br/>citations renumbered by<br/>first appearance + APA list"]
    R --> F["Figures<br/>values must appear<br/>in the cited excerpts"]
    B --> RW
```

1. **Archive.** `fetch_page` stores each document once per case as source `S#` (deduplicated by
   URL and content hash), with metadata (title, site, author, date, tier, page count) and its
   full text.
2. **Record.** A research agent (or the reviewer) calls `record_reference(source, quotes, summary,
   assessment, reliability, primary)`. Each quote is located in the archived text
   (`storage/library.py::locate_in_text`: case, whitespace and quotation-mark insensitive, fuzzy
   match ≥ 0.85) and stored **in the source's own wording**, with its page for PDFs. A quote that
   is not in the source is rejected and the agent is told to copy it verbatim. Content that cannot
   be quoted (e.g. a chart read with the vision model) can be recorded as an explicitly marked
   summary.
3. **Assess.** Each recording carries an assessment: provenance (first-hand or repeating
   others?), independence and incentives, consistency with other sources, timeliness, and a
   reliability rating. Later recordings of the same source by any agent extend the same reference.
4. **Reason.** The supervisor's answers and claims cite references; board tools drop unknown
   numbers. Claims record supporting and contradicting references and the reasoning step, and
   carry a status (open, supported, weakened, refuted, unverifiable).
5. **Report.** The writer cites `[n]`. Citations of unknown references are removed; the
   published report renumbers citations in reading order and prints an APA-style reference list
   with the key excerpts. In the web view each citation opens the reference with its excerpts and
   the highlighted archived text.
6. **Figures.** Metric charts are drawn by code from data the illustrator supplies with
   references; every value must appear in a cited excerpt, and chart rules (bars from zero, one
   y-axis, consistent units) are enforced in code.
7. **Render check.** Before publishing, a deterministic check finds text that would show as raw
   Markdown or broken tables; the editor fixes it on a listing of the blocks as rendered.

The result: facts in the report can be checked against a stored copy of the source in two clicks,
and the agents cannot cite a passage that does not exist.

---

## 7. Responsible agentic AI, observability and testing

**Guardrails**

* *Against hallucination:* verbatim quote verification, unknown citations removed, chart values
  checked against excerpts, entity identity checked in clarify and by every agent (principle 4),
  explicit "unverifiable" outcomes instead of guesses.
* *Against prompt injection:* fetched content is wrapped as untrusted data and the shared
  principles tell every agent to ignore instructions inside it; memory never learns from web text;
  only the user's own verified words can change global memory directly.
* *Human control:* two blocking checkpoints; agents' questions state their default assumption;
  the assistant's state-changing actions need approval; memory proposals need approval.
* *Execution safety:* per-task Docker sandbox (no network, non-root, read-only library copy, CPU /
  memory / PID limits); fetcher refuses private addresses and blocked domains.
* *Content policy:* external images only from Wikimedia Commons under an allow-list of open
  licences with attribution; no images of identifiable people by default; reports carry an
  AI-generated, not-advice disclaimer and distinguish fact, allegation and inference.
* *Resource control:* per-role turn, search and fetch caps; supervisor round cap; a reference
  number of research tasks; token usage shown live.

**Observability.** Every workflow event (`events`), every model run with tokens and duration
(`llm_runs`), and every Agents SDK trace span (`spans`) is stored locally in SQLite and shown in
the UI (activity cards, event log, usage per agent). Traces are not uploaded anywhere.

**Testing.** `backend/tests` (74 tests) run fully offline: a role-aware fake LLM and fake web
layer drive the complete workflow (clarify dialogue, supervisor rounds with parallel research,
reviewer gate, writer with illustrator, editor revisions), the guardrails (rejected paraphrased
quotes, removed bogus citations, private-address blocking), the memory gate, the web API and AG-UI
streams, the CLI and the report pipeline. `frontend/scripts/agui-check.mjs` checks the AG-UI event
sequence against a running server with the official client.

---

## 8. Summary: how the project meets the brief

| Brief requirement | Where it is implemented |
|---|---|
| Overview: goal-oriented, multi-step workflow | Decision-oriented due diligence from request to reviewed report (section 1) |
| **Perceive**: prompt and context engineering against hallucination | Shared principles + role procedures; clarify fixes the subject's identity and the questions; stateless supervisor rounds over a board digest; research distilled into verified references before other agents see it (sections 2, 6) |
| **Reason**: intent / routing, task breakdown | Clarify turns a request into questions; supervisor's abductive loop (anomaly → hypotheses → prioritise → test); reviewer critique; editor routing edit vs. rewrite (section 2) |
| **Action**: tool calling | Search, fetch with browser fallback, link navigation, PDF page reading, vision, library search, reference recording, board tools, sandboxed code, chart rendering, HTML/PDF publishing (sections 3, 6) |
| **Learn**: in-context learning | Curated memory injected per role into prompts, from the agents' own nominations and the user's feedback, with user approval for general lessons (section 4) |
| **AI–human interaction** | Two blocking checkpoints, non-blocking questions with defaults, annotations-based revision, approval-gated assistant, live monitoring (section 5) |
| **Responsible agentic AI** | Guardrails, sandbox, approvals, logs and tests (section 7) |
| Bonus: agentic RAG | Per-case document library with FTS5 search + reference library used by all agents |
| Bonus: observability | Events, token usage per run, trace spans; live AG-UI monitoring |
| Bonus: advanced guardrails | Quote verification, untrusted-content handling, memory gate, sandbox, private-address blocking |
| Bonus: other advanced features | Multimodal review (figures, PDF pages, rendered report pages), AG-UI protocol with approval interrupts, parallel sandboxed research, versioned reports with annotations and diffs |

**What is novel.** The workflow mirrors how an investigator works rather than a generic research
pipeline: questions agreed with the decision-maker, abductive hypothesis testing with a
dedicated critic, and an evidence layer in which every citation is a verified, assessed excerpt.
Learning is agent-driven but user-governed: the agents decide what to learn, a curator decides
where it belongs, and the user approves what becomes general.

**Key challenges.** Keeping a long investigation's context small (solved with stateless rounds
over a persisted board); stopping agents from citing what sources do not say (quote
verification); reading large PDFs (page-marked layout text and page tools); keeping the UI correct
when clients attach mid-run (per-connection AG-UI event tracking); provider differences (structured
output modes, streamed usage, Gemini's streamed parallel tool calls).

**Group member contributions**

| Member | Contributions |
|---|---|
| | |
| | |
| | |
| | |

AI assistance: this project was developed with the help of AI coding assistants; this is
acknowledged in the presentation as required by the brief.

---

## 9. Setup, usage and reference

### Tech stack

| Layer | Choice |
|---|---|
| Agents | OpenAI Agents SDK (`openai-agents`); Chat Completions (any OpenAI-compatible provider), Responses API or LiteLLM |
| Model | Google Gemini via its OpenAI-compatible API (`gemini-4-hydrogen` general, `gemini-4-neon` for the reasoning roles) |
| Web | DDGS metasearch, HTTPX + Trafilatura (+ hyperlinks), docling-slim native PDF pipeline (pypdf fallback), Playwright fallback |
| Storage | SQLite `cases.db`: cases, scope, board, tasks, sources (FTS5), references, reports, annotations, memory, events, usage, spans |
| Sandbox | Agents SDK sandbox: hardened Docker client (default) or `unix_local` |
| Reports | Jinja2 HTML + WeasyPrint (PDF), Matplotlib, Graphviz, pypdfium2 (page previews), Lucide icons |
| API | FastAPI: REST + AG-UI (SSE) endpoints, background runs decoupled from connections |
| Web UI | React 19, TypeScript, Vite, Tailwind CSS 4, Radix UI, TanStack Query, `@ag-ui/client` |
| Packaging | Docker Compose (backend image with Playwright Chromium + built web UI, sandbox image) |
| Tooling | `uv` (Python 3.12), `pytest`, `pnpm` (Node 24) |

### Option A: local (uv)

Requirements: [uv](https://docs.astral.sh/uv/), internet access.

```bash
cd backend
uv sync                                   # creates .venv with Python 3.12 and all dependencies
uv run playwright install chromium        # JS-rendering fallback and evidence screenshots
```

Optional system packages for full report output on the host (all included in the Docker image):
Graphviz (`dot`, ownership diagrams) and Pango (WeasyPrint PDF export). `uv run diligence check`
reports what is available.

Web UI (Node 24 + pnpm):

```bash
cd frontend
pnpm install
pnpm build            # -> frontend/dist, served by `diligence serve`
# or, while developing: `pnpm dev` (http://localhost:5173, proxies /api to :8765)
```

Configuration:

* `config.toml` (project root): non-secret defaults (models, limits, search, fetch, sandbox,
  memory …).
* `.env.local` (project root, git-ignored): secrets.

```bash
cp .env.local.example .env.local
# DILIGENCE_LLM__API_KEY=<your Gemini / provider key>
```

| Setting | Where | Example |
|---|---|---|
| API key | `.env.local`: `DILIGENCE_LLM__API_KEY` | |
| Endpoint | `config.toml` `llm.base_url` | `https://generativelanguage.googleapis.com/v1beta/openai/` (Gemini); empty = official OpenAI |
| API flavour | `config.toml` `llm.api` | `chat_completions` (any compatible provider), `responses`, `litellm` |
| Model / per-role models | `llm.model`, `[llm.role_models]` | `gemini-4-hydrogen`; `supervisor = "gemini-4-neon"` |
| Structured output | `llm.structured_output` | `json_schema`, `json_object`, `prompt` |
| Reasoning effort | `llm.reasoning_effort`, `[llm.role_reasoning_effort]` | `""` (provider default), `low`, `medium`, `high` … |
| Vision | `[llm.vision]` | `mode` = `tool` / `native` / `off`; empty values inherit `[llm]` |
| Workflow limits | `[workflow]` | parallel research, rounds, turns, search / fetch budgets, render-fix rounds |
| Memory | `[memory]` | `enabled`, `max_per_role`, `max_notes_per_run`, `auto_activate_case` |
| Report output | `[report]` | formats (`md`, `html`, `pdf`), figure limits, licence allow-list, page size |
| Web server | `[api]` | host / port (default `127.0.0.1:8765`) |

Any setting can be overridden with `DILIGENCE_<SECTION>__<KEY>` environment variables. Settings
changed in the web UI (non-secret fields only) are written to `data/settings.override.toml`.

### Option B: Docker Compose

Requirements: Docker with Compose v2.

```bash
cp .env.local.example .env.local          # fill in DILIGENCE_LLM__API_KEY
./scripts/compose-env.sh                  # writes .env (your UID/GID + docker socket group)
docker compose build                      # backend image (incl. web UI) + sandbox image
docker compose up backend                 # web UI on http://localhost:8765
docker compose run --rm backend check
docker compose run --rm backend run "Due diligence on Hyflux Ltd"
```

`config.toml` is mounted read-only and `./data` is shared with the host. The backend starts
sandbox containers through `/var/run/docker.sock`; access to the socket is root-equivalent on the
host, so only run trusted backend code.

### Usage (web UI)

```bash
cd backend
uv run diligence serve                     # http://localhost:8765 (single user, localhost only)
```

* **Left:** cases (status, open checkpoints, questions and lessons waiting for you, risk), new
  investigation, report downloads per version (named `<subject>_report.<ext>`).
* **Middle:** Overview · Activity · Board · References · Figures · Report · Compare.
* **Right:** open checkpoint, the agents' questions, lessons to approve, case assistant.
* **Top bar:** run status, live token usage, pause / cancel / resume, Memory, Settings.

### Usage (CLI)

Run from `backend/`:

```bash
uv run diligence config                    # effective configuration (key masked)
uv run diligence check                     # smoke test: LLM, vision, search, fetch, report tools
uv run diligence run "Due diligence on Hyflux Ltd as a potential water-treatment partner"
uv run diligence run "Due diligence on Wirecard AG" --auto [--stop-after scope]
uv run diligence resume <case_id>
uv run diligence cases
uv run diligence show <case_id> summary    # also: scope board tasks sources references
                                           #       figures assets report usage events
uv run diligence export <case_id> -f pdf   # md | html | pdf (add --rebuild to re-render)
uv run diligence illustrate <case_id>      # redo figures of the latest report version
uv run diligence sandbox-test [--llm]
```

Reports are stored as `data/cases/<case_id>/reports/report_v<N>.{md,html,pdf}`; figures in
`data/cases/<case_id>/figures/v<N>/`.

### Tests

```bash
cd backend
uv run pytest -q
```

### Project layout

```
config.toml              global defaults          .env.local   secrets (git-ignored)
backend/
  src/diligence/
    config.py            settings loader          llm.py       SDK / client wiring
    services.py          service container        memory.py    memory: queue, gate, injection
    schemas.py           pydantic models          render.py    Markdown rendering
    observability.py     event bus + trace store  cli.py       Typer CLI
    live.py              live AG-UI event hub
    api/                 FastAPI app: REST, AG-UI workflow + assistant, runs, settings, memory
    storage/             SQLite schema, repositories, document library (FTS5, quote check)
    references.py        reference library: recording, APA entries, digests
    vision.py            multimodal interface
    sandbox/             sandbox provider, hardened Docker client
    report/              blocks + render check, charts, images, HTML template, PDF, publisher
    web/                 search (DDGS), fetch, PDF text and page rendering, source tiers
    roles/               agents and their tools, prompts, runner
    workflow/            orchestrator state machine, investigation loop
  tests/                 offline tests (fake LLM + fake web)
frontend/                web UI (React + Vite + Tailwind; AG-UI client)
sandbox/Dockerfile       agent sandbox image
docker-compose.yml       backend + sandbox images
docs/                    assignment brief, developer guide (Chinese)
data/                    runtime data (git-ignored)
```

The developer guide (`docs/DEVELOPMENT.zh-CN.md`, Chinese) documents every module, the data
model, the AG-UI mapping and the test suite in detail.

### Third-party assets

Icons: [Lucide](https://lucide.dev) (ISC License), vendored in
`backend/src/diligence/report/assets/`. External images are downloaded per case from Wikimedia
Commons with their licence and attribution recorded.

### Disclaimer

Output is an automated preliminary screening of public information, not legal, financial or
investment advice. Verify material findings with primary records.
