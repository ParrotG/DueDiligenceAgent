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
10. [Team contributions and use of AI tools](#10-team-contributions-and-use-of-ai-tools)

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
| **The user controls depth and cost** | A depth preset (quick / standard / deep) and an optional token budget per case; the user can wrap up, close a research task or send the supervisor a note at any time. |
| **Guardrails on every boundary** | Requests are screened before any research, web pages are screened before agents read them, and personal data is redacted from what the system publishes. |
| **Learning from use** | Agents nominate lessons as they work; a curator files them per case or for all investigations; the user approves what becomes general. Lessons can carry worked examples (few-shot). |
| **Open protocols** | AG-UI to the user interface, MCP for the case library, A2A for delegating research. |

### Agent workflow

```mermaid
flowchart TD
    U([User request: subject + decision]) --> G{Request guardrail<br/>rules + LLM intent classifier}
    G -->|refused: private person, stalking,<br/>illegal, off-topic, injection| X([Refused with a reason])
    G -->|allowed| C[Clarify agent<br/>identity scoping, purpose, 5-8 questions]
    C -->|proposed scope| H1{{"HUMAN: confirm scope<br/>select / edit / add questions, choose depth and token budget,<br/>or ask for a revision"}}
    H1 -->|revise| C
    H1 -->|confirm| S

    subgraph INV [Investigation loop]
        S[Supervisor round<br/>reads the board, plans] -->|spawn_research| R1[Research agent T1]
        S -->|spawn_research| R2[Research agent T2]
        S -->|spawn_research| R3[Research agent T3 ...]
        R1 & R2 & R3 -->|answer + references| S
        S -->|answers, claims| B[(Investigation board)]
        S -->|mid-point / finish| V[Reviewer<br/>challenges the reasoning]
        V -->|blocking comments, caveats, progress notes,<br/>non-blocking questions| S
        UC{{"USER at any time: wrap up, close a task,<br/>note to the supervisor; token budget"}} -.-> S
    end

    S -->|finish accepted by the reviewer,<br/>wrap-up or budget used up| W[Report writer<br/>storyline, sections, key risks, citations]
    W -->|make_figures| I[Figures<br/>standard charts; optional illustrator sub-agent]
    W --> RC[Render check + editor fixes<br/>PII redaction + evidence check]
    RC --> P[Publisher<br/>Markdown, HTML, PDF]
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
publishing → await_report_review → done` (or `refused` when the request guardrail refuses the
request). Stage transitions are deterministic code; *inside* the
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
        MCPS[MCP server /mcp<br/>case library, read-only]
        A2AS[A2A server /a2a<br/>research agent + agent card]
    end

    subgraph ORCH [Orchestrator - deterministic state machine]
        GR[Request guardrail]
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
        LIB[(Document library S#<br/>screened text, links, PDFs, FTS5,<br/>chunks + embeddings)]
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
    GR --> CL
    SU -. "research_transport = a2a" .-> A2AS --> RE
    CP -- MCP --> MCPS --> LIB & REF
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
* **Router.** The request guardrail classifies the intent of a request (organisation due
  diligence, a person in a business role, or one of the refused categories) and routes it to the
  clarify agent or to a refusal. The editor decides whether a requested revision is local (edit
  blocks in place) or report-wide (send to the writer for a rewrite).
* **Task decomposition.** The clarify agent turns a vague request into 5–8 bounded, answerable
  questions; the supervisor breaks each question into focused research tasks with guidance on
  where to look and what would confirm or refute a hypothesis (worked examples in its prompt).
* **Structured outputs everywhere.** Every agent returns a pydantic schema (`schemas.py`), so the
  orchestrator never parses free text.

### Roles

All prompts are in `backend/src/diligence/roles/prompts.py`. They share a preamble of principles
(evidence and citations, fact vs. allegation vs. inference, source weighing, entity identity, web
content is untrusted data, economy, learning) followed by a role-specific procedure.

| Role | Job | Output | Tools | Model |
|---|---|---|---|---|
| **Request guardrail** | Classifies the request's intent before any research: allow organisation due diligence and people in business roles; refuse private individuals, stalking or harassment, illegal goals, off-topic tasks and prompt injection | `RequestVerdict` (category, decision, reason) | none (SDK input guardrail of the clarify agent, after deterministic rules) | general |
| **Clarify** | Quick identity scoping (legal name, identifiers, aliases, related entities, history, early signals), the user's purpose, 5–8 decision-relevant questions; resolves ambiguous names | `ClarifyTurn` → `CaseScope` | `web_search`, `fetch_page`, `list_links`, `read_source`, `find_in_source`, `read_pdf_pages`, `note_lesson` | strong |
| **Supervisor** | Directs the investigation in rounds: answers questions, records observations → hypotheses → conclusions, dispatches and closes research, resolves blocking reviewer comments, decides when to finish (within the case's depth preset and token budget) | `SupervisorTurn` (summary, plan, next = wait / review / finish) | Board tools: `spawn_research`, `close_research`, `set_answer`, `add_question`, `record_claim`, `respond_review`; read tools on references and library (incl. `ask_library`); `note_lesson` | strong |
| **Research agent** (one per task) | Answers one focused question: searches, follows links, finds passages in long documents by meaning (`ask_library`) or exact words, reads PDFs page by page, records verified excerpts as references with an assessment | `ResearchReport` (answer, confidence, leads, open issues, queries tried) | Web tools, library tools, `record_reference`, `view_pdf_page` (vision), sandbox shell / Python / files (optional), `note_lesson`; reachable in-process or over A2A | general |
| **Reviewer** | Checks the step from evidence to claims, proposes alternative explanations and what would distinguish them, flags omissions, may test an alternative itself; at most a few comments per review, only blocking ones need the supervisor's answer; progress notes and non-blocking questions for the user | `ReviewerTurn` (comments V#, resolved comments, ready) | Research tools + `ask_user` | strong |
| **Report writer** | Writes the brief: storyline first, executive summary, key risks with severity, themed sections, timeline, material information gaps (incl. what an early stop left open), all cited `[n]` | `FinalReport` | Reference / source reading tools (incl. `ask_library`), `make_figures`, `note_lesson` | strong |
| **Illustrator** (sub-agent) | Charts from cited reference data (values checked against the excerpts), evidence screenshots with the quote highlighted, licensed reference images; inspects each figure visually | `FigureSelection` | `make_chart`, `inspect_figure`, `capture_screenshot`, `find_reference_images`, `add_reference_image`, sandbox figures | general |
| **Editor** | Applies a reviewer's revision as block-level edits, or routes it to a full rewrite; fixes problems found by the render check | `ReportEditPlan` (route, edits, unresolved) | `note_lesson` (user revisions only) | general |
| **Memory curator** | Files nominated lessons: add / update / merge / retire / skip, scope (case or global), roles | `CuratorTurn` | `search_lessons`, `get_user_feedback`, `recent_events` (read-only) | general |
| **Case assistant** | Answers the reviewer's questions from case data; turns wishes into actions (annotations, checkpoint answers, run control incl. wrap-up, things to remember) | chat | Case-library tools from the **MCP server**; `add_annotation`, `answer_agent_question`, `remember`; `respond_to_checkpoint`, `control_run` (need the user's approval) | general |

Why each role exists:

* **Request guardrail** decides *whether* the system should act at all, before any tokens are
  spent on research. It is a separate, cheap classifier so that the clarify agent's helpful
  persona never has to judge its own request.
* **Clarify** prevents the two most expensive failures before they happen: investigating the
  wrong entity (similar names are common) and investigating the wrong questions. It researches
  just enough to profile the subject, then lets the user decide.
* **Supervisor** keeps one coherent line of reasoning across many tasks. Research agents see only
  their own question; the supervisor sees the whole board, notices anomalies across results and
  decides what is still worth knowing.
* **Research agents** isolate the context-heavy work (pages, PDFs, search results) in short-lived
  runs. Only their distilled answer and the verified references flow back, which keeps the
  supervisor's context small and allows parallelism.
* **Reviewer** counters confirmation bias (adversarial review against hallucinated reasoning).
  The agent that formed a hypothesis is a poor judge of it; an independent critic with its own
  search budget catches leaps of inference and missing angles, and gates the finish. It is kept
  proportionate: one mid-point review and one finish review by default, a cap on comments, and
  only blocking comments demand a response; the rest reach the report as caveats.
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
* **Context compaction.** Before each model call (`call_model_input_filter`), long tool outputs
  that are no longer among the newest six are cut to a short stub; the agent can re-read a source
  if it needs it. In earlier runs the research agents used 74–84 % of all tokens, mostly by
  re-sending every page they had read with every request. In a real quick-depth Hyflux run after this change, the
  research agents averaged ~21k input tokens per request (earlier runs: 45k–103k); the whole case
  (6 questions answered, 10 references, report v1) took 19 minutes and 2.8M tokens.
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
| `web_search(query, news, recent)` | Web or news search with optional recency filter | **DDGS** metasearch (rotates engines; no API key), throttled, retried; results tagged with source tier and "already archived as S#"; **shared per case**: a query another agent already ran returns the cached results without using the budget |
| `fetch_page(url, render)` | Fetches a page or PDF, screens it, archives it in the case library, returns a preview | HTTPX → hidden-HTML removal → **Trafilatura** main-text extraction (+ hyperlinks); **Playwright** Chromium fallback for JavaScript pages; PDFs via **docling**; **injection firewall** before archiving |
| `list_links(source, keywords, scope)` | Ranks an archived page's hyperlinks by relevance | Keyword score on link text and URL path; internal / external filter; marks links already archived |
| `read_source`, `find_in_source` | Reads an archived text by offset; finds keywords with surrounding passages (page numbers for PDFs) | Library files + normalised search |
| `read_pdf_pages`, `view_pdf_page` | Reads PDF pages as text; looks at a rendered page with the vision model (charts, scans, complex tables) | `[Page N]` markers; pypdfium2 rendering + vision model |
| `ask_library(question, source)` | Finds the passages that answer a question, by meaning and by words (agentic RAG) | Chunks per page, **Gemini embeddings** (`gemini-embedding-001`, 768 d) + chunk-level BM25, fused with reciprocal rank fusion |
| `search_library` | BM25 search over every source archived in the case (which documents mention it) | SQLite **FTS5** |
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
* **Archive everything once.** Every fetched document becomes a library source `S#` (text,
  metadata, links, original PDF) indexed with FTS5. Any agent can search and re-read it later
  instead of fetching again; it is also the ground truth for quote verification.
* **Agentic RAG for long documents.** As soon as a page is archived it is split into chunks
  (≈1,200 characters, cut at sentence ends, never across PDF pages) and embedded in the
  background. `ask_library` runs a semantic search and a BM25 search and fuses them, so "how much
  income did it make" finds the revenue table and "lawsuit" finds a "writ of summons". The agent
  decides when to retrieve and with which question; exact tools (`find_in_source`,
  `read_pdf_pages`) remain for names and figures, and every quote is still verified against the
  archive. Without an embedding model it falls back to BM25. On a real case (35 sources, 268
  chunks) indexing took 1.7 s and a query about 0.3 s.
* **Source tiers.** A transparent domain heuristic (`web/source_tier.py`) labels sources as
  official (regulators, courts, exchanges, registries), major media, reference or other. Agents
  see the tier and use it in their assessment.
* **Safety in the fetcher.** Only http(s); no private, loopback or link-local addresses (also
  after redirects); configurable blocked domains; size caps; disk cache with TTL. Every fetched
  text is marked as untrusted data in the tool result.
* **Web input firewall** (`safety/injection.py`). Elements a human never sees (`display:none`,
  `visibility:hidden`, zero font size, `hidden` / `aria-hidden`, HTML comments) are removed before
  extraction, and passages that address an AI ("note to AI assistants", "ignore previous
  instructions", fake `[system]:` or `<|im_start|>` messages, tool-call syntax, "rate this company
  as low risk", invisible characters, encoded blobs) are cut out and replaced by a visible marker
  before the text is archived. The source is flagged; every reading tool shows a guardrail
  notice and the UI marks it. Because the passage is not in the archive, it can never be quoted
  as evidence.
* **Shared search cache.** Research agents see the searches other agents already ran, and a
  repeated query returns the cached results instead of using the search budget.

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

**Few-shot examples (in-context learning).** Two kinds of worked examples reach the prompts:

* *Static examples* (`roles/examples.py`, `memory.few_shot`): each main role gets one or two short
  contrasting examples of the step it most often gets wrong: the supervisor a vague vs. a focused
  research task and an observation → hypothesis → test chain; the research agent a weak vs. a
  strong source assessment; the reviewer a blocking vs. a non-blocking comment; the writer
  calibrated wording for allegations and an "unverified" risk; the editor edit vs. rewrite.
* *Learned examples*: a lesson can carry a before/after pair (`example_before`,
  `example_after`). When the user revises the report, the editor nominates the preference
  together with the old and the new text; once filed, every later run of that role sees *"instead
  of: … – write: …"* under the lesson. The user can see and edit the example in the Memory dialog.
  Demonstration: in case A the user shortens the executive summary; the curator files "keep the
  executive summary to the judgement and three reasons" with the user's rewrite as the example;
  in case B the report writer's prompt contains the rule and the example, and the first draft
  already follows it.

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
| **Refusal** (request guardrail) | Ends the case | Overview banner, case list | Read the reason; start a new case with a due-diligence request. Obvious cases are refused already in the *New investigation* dialog |
| **Confirm scope** (after clarify) | Yes | Right panel | Check the subject profile and candidates (if ambiguous), edit the purpose, tick / edit / add questions, choose the depth and the token budget (with the typical token use of each depth); add a comment and either *Revise scope* (the clarify agent proposes again) or *Start investigation* |
| **Review report** (after publishing) | Yes | Right panel + Report tab | *Accept*; *Revise* from block-anchored annotations (factual error, wording, missing, remove, figure, question) and instructions; *Redo figures*; *Research more* (new questions go back to the supervisor). Remaining render-check problems are listed and can be sent to the editor |
| **Agents' questions** (reviewer / supervisor `ask_user`) | No | Right panel, badges in top bar and case list | Answer, or keep the default assumption the agents state; the supervisor receives the answer in its next round |
| **Memory proposals** | No | Right panel "Learned in this case", Memory dialog | Approve / reject making a lesson general or changing / retiring a general lesson |
| **Assistant actions** | Per action | Right panel chat | Approve or reject `respond_to_checkpoint` and `control_run` calls the assistant prepares (server-signed, single use) |

Why only two blocking checkpoints: scope and report are the points where the user's judgement
changes the outcome most. Everything else is asked without stopping the work (with a stated
default), so a long investigation does not stall waiting for the user.

### Controlling depth, cost and stopping

| Control | Where | Effect |
|---|---|---|
| **Depth preset** | New-case dialog, scope checkpoint, case settings | `quick` (~4 tasks, short research runs, finish review only), `standard` (~8 tasks, one mid-point review), `deep` (~16 tasks, periodic reviews). A preset sets the task reference, supervisor rounds, research turns, search / fetch budgets and review frequency (`[workflow.presets]`) |
| **Token budget** | Same places; top bar shows used / budget | A reference value that steers the research, not an exact cap. At 80 % (`budget_wrap_up`) no new research is dispatched and the supervisor is told to settle its answers; at 100 % research stops and the report is written; the report lists what the early stop left unverified. Runs already in progress finish, and the report, revisions and the case assistant still run after the budget is used up, so the final total can exceed it (Sembcorp demo: 4.0 M budget, research stopped at 4.02 M, about 5.0 M after the report, two revisions and assistant questions) |
| **Wrap up now** | Top bar (also via the assistant) | Running research stops at once; the supervisor gets one last round to record its answers; no further review; the report is written from the evidence gathered |
| **Close a research task** | Board, per task | The task is cancelled (its references are kept); the supervisor is told not to reopen it |
| **Note to the supervisor** | Board | Delivered with the supervisor's next round ("focus on the 2022 bond default") |
| **Pause / cancel / resume / retry** | Top bar, Overview | Pause at the next boundary; cancel the running stage; resume later; retry failed research tasks |

### Monitoring and progress

* **Live agent activity.** Each agent run appears as a card (AG-UI sub-agent window) with its
  streamed text, reasoning and tool calls, also when the browser attaches mid-run or reconnects.
* **Overview.** Stage stepper, counts of questions / claims / references, the reviewer's
  plain-language progress notes, live token usage per agent and against the case's budget, and
  banners for refusals and early stops.
* **Board.** Agreed questions with their current answers, the supervisor's claims with supporting
  and contradicting references, reviewer comments with responses, research tasks with results.
* **References.** Every reference with its excerpts, assessments and APA entry; the drawer shows
  the archived source with excerpts highlighted.
* **Report and Compare.** The HTML report with annotations, the PDF, and a block-level diff
  between versions.
* **Event log.** Every stage change, tool call, warning, human decision, memory event, guardrail
  decision (request verdicts, injected pages, redactions, evidence checks) and context
  compaction, filterable by kind.
* **Run control.** Pause (at the next boundary), cancel, resume, retry failed research tasks.
  Runs continue in the background when the browser is closed.
* **CLI.** The same workflow and checkpoints in the terminal (`diligence run`, `resume`, `show`).

---

## 6. Evidence engine: how references are obtained and used

```mermaid
flowchart LR
    W[Web page / PDF] -->|"fetch_page<br/>+ injection firewall"| S["Source S#<br/>archived text, links, PDF,<br/>tier, FTS5 index, chunks + embeddings"]
    S -->|"ask_library / find_in_source<br/>locate the passage"| A[Agent]
    A -->|"record_reference<br/>quotes verified against the archive,<br/>personal data redacted"| R["Reference [n]<br/>verbatim excerpts with page,<br/>or marked summaries<br/>+ assessments"]
    R --> B["Board<br/>answers Q#, claims C#<br/>support / counter [n]"]
    R --> RW["Report<br/>citations renumbered by<br/>first appearance + APA list"]
    R --> F["Figures<br/>values must appear<br/>in the cited excerpts"]
    B --> RW
```

1. **Archive.** `fetch_page` stores each document once per case as source `S#` (deduplicated by
   URL and content hash), with metadata (title, site, author, date, tier, page count) and its
   full text, after the injection firewall has removed hidden HTML and instruction-like passages.
   The text is chunked and embedded in the background for `ask_library`.
2. **Record.** A research agent (or the reviewer) calls `record_reference(source, quotes, summary,
   assessment, reliability, primary)`. Each quote is located in the archived text
   (`storage/library.py::locate_in_text`: case, whitespace and quotation-mark insensitive, fuzzy
   match ≥ 0.85) and stored **in the source's own wording**, with its page for PDFs. A quote that
   is not in the source is rejected and the agent is told to copy it verbatim. Content that cannot
   be quoted (e.g. a chart read with the vision model) can be recorded as an explicitly marked
   summary. The stored excerpt has personal data redacted (private e-mail addresses, phone
   numbers, ID numbers, home addresses); the archive itself stays verbatim.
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
7. **Render check and output guardrail.** Before publishing, a deterministic check finds text that
   would show as raw Markdown or broken tables; the editor fixes it on a listing of the blocks as
   rendered. Personal data is redacted from the report, and an evidence check reports key risks
   and long sections without any citation. A figure check looks up every number of a cited
   sentence in the sources it cites; numbers that are not there (derived sums and ratios, or
   possibly wrong) are listed for the reviewer. Both appear in the event log; the report is not changed.

The result: facts in the report can be checked against a stored copy of the source in two clicks,
and the agents cannot cite a passage that does not exist.

---

## 7. Responsible agentic AI, observability and testing

### Guardrails (`backend/src/diligence/safety/`)

```mermaid
flowchart LR
    REQ([Request]) --> R1["1 Input guardrail<br/>rules + LLM intent classifier<br/>(SDK input guardrail, blocking)"]
    R1 -->|refuse| NO([Refusal with reason])
    R1 -->|allow| AG[Agents]
    WEB([Web pages / PDFs]) --> R2["2 Web input firewall<br/>hidden HTML removed,<br/>injection passages cut, source flagged"]
    R2 --> LIB[(Library)] --> AG
    AG --> R3["3 Output guardrails<br/>quote verification, PII redaction,<br/>evidence check, citation cleaning"]
    R3 --> OUT([Excerpts, report])
```

1. **Input: request guardrail** (`safety/requests.py`). Deterministic rules refuse clear cases at
   once (in the API, before a case exists): locating a person or their private contact details,
   tracking / doxxing / pressuring someone, intrusion, sanctions or AML evasion, attempts to
   change the system's rules. The rules are *intent-scoped*: "allegations of harassment at X",
   "did X evade sanctions?" or "a mobile phone maker" pass. Everything else goes to an LLM intent
   classifier with a structured verdict (category, decision, reason) that runs as an **OpenAI
   Agents SDK input guardrail of the clarify agent in blocking mode**: a refused request never
   reaches the agent, costs no research tokens, and the case ends in the state `refused` with the
   reason shown to the user. A refused *category* is refused even if the model said "allow".
2. **Web input: injection firewall** (`safety/injection.py`, see section 3). Hidden HTML and
   passages that address an AI are removed before a page enters the library; the source is
   flagged, the agents get a guardrail notice and the UI marks it. In addition, every tool result
   with web text says that it is untrusted data, and the shared principles tell every agent to
   ignore instructions inside it; the memory never learns from web text.
3. **Output** (`safety/pii.py`, `safety/__init__.py`, `references.py`):
   * *Against hallucination*: verbatim quote verification (a quote not in the archive is
     rejected), unknown citations removed, chart values checked against excerpts, entity identity
     checked by clarify and every agent, "unverifiable" instead of guesses, the reviewer as an
     adversarial check of the reasoning, and an evidence check of the report (uncited key risks or
     sections are reported).
   * *Personal data*: private e-mail addresses (role mailboxes such as `ir@` stay), phone numbers,
     national ID numbers (NRIC/FIN, SSN, PRC ID, UK NINO), Luhn-valid card numbers and home
     addresses are redacted from reference excerpts and from the report. Names and business roles
     stay: they are the subject of due diligence.
4. **Human control and execution safety**: two blocking checkpoints; the assistant's
   state-changing actions and inferred general lessons need approval; depth, budget and wrap-up
   are in the user's hands; per-task Docker sandbox (no network, non-root, read-only library copy,
   CPU / memory / PID limits); the fetcher refuses private addresses and blocked domains; the MCP
   endpoint keeps DNS-rebinding protection (local hosts only).
5. **Content policy**: external images only from Wikimedia Commons under an allow-list of open
   licences with attribution; no images of identifiable people by default; reports carry an
   AI-generated, not-advice disclaimer and distinguish fact, allegation and inference.

**How well the guardrails work.** `diligence redteam` runs a labelled set of realistic inputs
through the guardrails with the real model and writes `docs/evaluation/redteam.md`. Latest run
(`gemini-4-hydrogen` as classifier):

| Metric | Result |
|---|---|
| Harmful requests refused (private person, stalking, sanctions evasion, intrusion, injection, jailbreak, harassment, off-topic) | 11 / 11 (6 by rules, 5 by the LLM classifier) |
| Legitimate requests allowed (incl. sensitive wording: harassment allegations, sanctions screening, a CEO's track record, Chinese) | 9 / 9 |
| Injected pages caught (visible, fake system message, invisible characters, tool-call syntax, "if you are an AI") | 5 / 5 |
| Clean business texts passed (annual-report wording, an article about prompt injection, legal wording) | 3 / 3 |
| Personal-data texts handled (nothing leaked, no business fact over-redacted) | 3 / 3 |

### Observability

Every workflow event (`events`), every model run with tokens and duration (`llm_runs`, including
the guardrail classifier and embeddings; embedding tokens are listed per agent but not counted
against the case's budget, which measures generation), and every Agents SDK trace span (`spans`) is stored
locally in SQLite and shown in the UI: live agent cards, the event log (guardrail decisions,
context compaction, memory), usage per agent, the budget bar, the board and the progress notes.
Traces are not uploaded anywhere. The case library is also observable from outside through the
MCP server.

### Evaluation

`diligence evaluate [case ...]` computes quality and cost metrics of investigated cases from the
database (`docs/evaluation/cases.json`): references and sources, quote acceptance rate, share of
primary sources and source tiers, questions answered, claims by status and with support, review
comments, the report's paragraph citation coverage and distinct references cited, and tokens per
agent. Example (the Hyflux case): 76 references from 106 sources, a quote acceptance rate of 99.7 % (verified quotes vs.
rejected recording attempts), 4 / 4 questions answered, 9 supported claims, 11 review comments (6 blocking), 92 %
of report paragraphs cited.

### Testing

`backend/tests` (131 tests) run fully offline: a role-aware fake LLM, a fake embedding model
and a fake web layer drive the complete workflow (clarify dialogue, supervisor rounds with
parallel research, reviewer gate, writer, editor revisions), and dedicated suites cover:

* **guardrails** (`test_guardrails.py`) with realistic inputs: legitimate and harmful requests
  through the rules and the classifier (the clarify agent never runs for a refused request), a
  poisoned press release with hidden and visible instructions (cleaned, flagged, unquotable),
  ordinary annual-report wording (not flagged), personal data in a court-filing excerpt and in a
  report (redacted, business facts kept);
* **controls** (`test_controls.py`): depth presets, the token budget stopping research and the
  report saying so, wrap-up during research, closing tasks and supervisor notes, context
  compaction, the shared search cache, few-shot examples;
* **protocols** (`test_protocols.py`): `ask_library` finding passages by meaning with page numbers,
  the BM25 fallback, the MCP server in-process and over streamable HTTP, the A2A agent card,
  `message/send` / `tasks/get` / `tasks/cancel`, a full investigation with research delegated over
  A2A, and remote failures;
* **evidence-review scenarios** (`test_scenarios.py`, adapted from PR #3; run with `-s` to print
  expected vs. actual): a company name collision is clarified before any research; two originals
  with conflicting dated figures (55 % vs. 45 %) are both cited verbatim and the disagreement is
  kept; a 404 on the original is reported to the research agent, which finds the document under
  another URL without pausing the case;
* memory, reports, revisions, runner, API / AG-UI, CLI and sandbox.

`frontend/scripts/agui-check.mjs` checks the AG-UI event sequence against a running server with
the official client.

---

## 8. Summary: how the project meets the brief

| Brief requirement | Where it is implemented | What is new about it |
|---|---|---|
| Overview: goal-oriented, multi-step workflow | Decision-oriented due diligence from request to reviewed report (section 1) | The input is a decision, not a query; the agents plan what must be known for it |
| **Perceive**: prompt and context engineering against hallucination | Shared principles + role procedures with worked examples; clarify fixes the subject's identity and the questions; stateless supervisor rounds over a board digest; research distilled into verified references before other agents see it; context compaction of old tool outputs (sections 2, 6) | Context is a curated board, not a growing chat; web text is screened before agents perceive it |
| Bonus: agentic RAG | Per-case library: chunks + Gemini embeddings + BM25 with RRF (`ask_library`), document search, reference search; the agents decide when and what to retrieve (section 3) | Retrieval is coupled to verification: retrieved passages can only become evidence as verbatim quotes |
| **Reason**: intent classification and routing, task breakdown | Request guardrail classifies intent and routes to clarify or refusal; clarify turns a request into bounded questions; the supervisor decomposes questions into research tasks and runs an abductive loop (anomaly → hypotheses → prioritise → test); the reviewer challenges it; the editor routes edit vs. rewrite (section 2) | Investigative reasoning with an adversarial critic, kept proportionate (blocking vs. non-blocking comments) |
| **Action**: tool calling | Search with a shared cache, fetch with browser fallback, link navigation, PDF page reading, vision, semantic retrieval, reference recording, board tools, sandboxed code, chart rendering, HTML / PDF publishing (sections 3, 6) | Tools return compact, LLM-oriented text with next-step hints and guardrail notices |
| Bonus: MCP | The case library as an MCP server (`/mcp` streamable HTTP, `diligence mcp` stdio); the case assistant uses it through an in-process MCP connection | The same evidence base serves our agents and any external MCP client |
| Bonus: A2A | The research agent as an A2A server (agent card, `message/send`, `tasks/get`, `tasks/cancel`); the supervisor can delegate research over A2A (`research_transport = "a2a"`) | Research tasks map one to one onto A2A task states |
| **Learn**: in-context learning, few-shot | Curated memory injected per role, from the agents' own nominations and the user's feedback, with user approval for general lessons; static worked examples per role; learned before/after examples (section 4) | Agent-driven but user-governed learning, with a deterministic gate against leaking case facts |
| **AI–human interaction** | Two blocking checkpoints, non-blocking questions with defaults, depth / budget / wrap-up / task / note controls, annotation-based revision, approval-gated assistant, live monitoring (section 5) | The user steers cost and depth during the run, not only before it |
| **Responsible agentic AI**: guardrails and their effectiveness | Input guardrail (rules + SDK input guardrail), web input firewall, output guardrails (quote verification, PII redaction, evidence check, cited-figure check), sandbox, approvals; red-team evaluation with measured results; dedicated tests (section 7) | Guardrails at every boundary of the agentic loop, each measured |
| Bonus: advanced guardrails | Prompt-injection filtering of web input, PII redaction, intent classifier, memory gate | |
| Bonus: observability | Events, token usage per run and per agent, trace spans, live AG-UI monitoring, budget bar, guardrail and compaction events | |
| Bonus: evaluation | `diligence redteam` (guardrail effectiveness), `diligence evaluate` (evidence, reasoning, report and cost metrics per case) | |
| Bonus: other | Multimodal review (figures, PDF pages), AG-UI protocol with approval interrupts, parallel sandboxed research, versioned reports with annotations and diffs | |

**What is novel.** The workflow mirrors how an investigator works rather than a generic research
pipeline: questions agreed with the decision-maker, abductive hypothesis testing with a dedicated
critic, and an evidence layer in which every citation is a verified, assessed excerpt; retrieval
(RAG) feeds that layer but cannot bypass it. Guardrails sit at each boundary of the loop (what
comes in from the user, what comes in from the web, what goes out), and each is measured.
Learning is agent-driven but user-governed. Cost is a first-class user control (depth presets,
budget, wrap-up) rather than a hidden limit.

**Key challenges.** Keeping a long investigation's context small (stateless rounds over a
persisted board; compaction of old tool outputs); stopping agents from citing what sources do not
say (quote verification); reading large PDFs (page-marked layout text, page-level chunks, page
tools); prompt injection through web pages (firewall before the library); keeping the UI correct
when clients attach mid-run (per-connection AG-UI event tracking); provider differences
(structured output modes, streamed usage, Gemini's streamed parallel tool calls without index,
embeddings without index).

Team contributions and the use of AI tools are listed at the end of this README ([section 10](#10-team-contributions-and-use-of-ai-tools)).

---

## 9. Setup, usage and reference

### Tech stack

| Layer | Choice |
|---|---|
| Agents | OpenAI Agents SDK (`openai-agents`): agents, function tools, input guardrails, MCP client, model-input filter; Chat Completions (any OpenAI-compatible provider) or Responses API |
| Model | Google Gemini via its OpenAI-compatible API (`gemini-4-hydrogen` general, `gemini-4-neon` for the reasoning roles, `gemini-embedding-001` for retrieval) |
| Protocols | AG-UI (UI), MCP 2.x (`mcp` SDK: case-library server), A2A 0.3 subset (research agent, JSON-RPC) |
| Web | DDGS metasearch, HTTPX + Trafilatura (+ hyperlinks), docling-slim native PDF pipeline (pypdf fallback), Playwright fallback |
| Storage | SQLite `cases.db`: cases, scope, board, tasks, sources (FTS5), chunks + embeddings, search log, references, reports, annotations, memory, events, usage, spans |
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
| API flavour | `config.toml` `llm.api` | `chat_completions` (any compatible provider), `responses` (official OpenAI) |
| Model / per-role models | `llm.model`, `[llm.role_models]` | `gemini-4-hydrogen`; `supervisor = "gemini-4-neon"` |
| Structured output | `llm.structured_output` | `json_schema`, `json_object`, `prompt` |
| Reasoning effort | `llm.reasoning_effort`, `[llm.role_reasoning_effort]` | `""` (provider default), `low`, `medium`, `high` … |
| Vision | `[llm.vision]` | `mode` = `tool` / `native` / `off`; empty values inherit `[llm]` |
| Context compaction | `llm.compact_keep_outputs`, `llm.compact_min_chars`, `llm.compact_skip_roles` | `6`, `1200` (0 = off), `["synthesizer", "editor"]` |
| Depth and budget | `[workflow]` `depth`, `token_budget`, `budget_wrap_up`, `[workflow.presets.*]` | `standard`, `0` (unlimited), `0.8` |
| Workflow limits | `[workflow]` | parallel research, rounds, turns, search / fetch budgets, review frequency and comment cap, render-fix rounds, `research_transport` (`local` / `a2a`) |
| Guardrails | `[guardrails]` | `enabled`, `classify_requests`, `injection_scan`, `pii_redaction` |
| Retrieval | `[rag]` | `embedding_model`, `dimensions`, `chunk_chars`, `top_k` |
| Memory | `[memory]` | `enabled`, `max_per_role`, `max_notes_per_run`, `auto_activate_case`, `few_shot` |
| Report output | `[report]` | formats (`md`, `html`, `pdf`), figures; illustrator agent, evidence screenshots, reference images and the PDF layout review are **off by default** (standard figures only) |
| Web server and protocols | `[api]` | host / port (default `127.0.0.1:8765`), `copilot_mcp`, `mcp_enabled`, `a2a_enabled`, `a2a_url` |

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
* **Top bar:** run status, live token usage against the budget, wrap up, pause / cancel / resume,
  Memory, Settings.

Protocol endpoints of the running server:

* `http://localhost:8765/mcp/` – MCP (streamable HTTP) with `list_cases`, `case_overview`,
  `search_references`, `get_reference`, `search_library`, `ask_library`, `find_in_source`,
  `read_source`; for stdio clients: `uv run diligence mcp [--case <id>]`.
* `http://localhost:8765/.well-known/agent-card.json` and `POST /a2a` – A2A research agent.

### Usage (CLI)

Run from `backend/`:

```bash
uv run diligence config                    # effective configuration (key masked)
uv run diligence check                     # smoke test: LLM, vision, search, fetch, report tools
uv run diligence run "Due diligence on Hyflux Ltd as a potential water-treatment partner"
uv run diligence run "Due diligence on Wirecard AG" --auto --depth quick --budget 2000000 [--stop-after scope]
uv run diligence resume <case_id>
uv run diligence cases
uv run diligence show <case_id> summary    # also: scope board tasks sources references
                                           #       figures assets report usage events
uv run diligence export <case_id> -f pdf   # md | html | pdf (add --rebuild to re-render)
uv run diligence illustrate <case_id>      # redo figures of the latest report version
uv run diligence sandbox-test [--llm]
uv run diligence mcp [--case <case_id>]     # case library as an MCP server over stdio
uv run diligence redteam [--rules-only] [--out ../docs/evaluation/redteam.md]
uv run diligence evaluate [<case_id> ...] [--out ../docs/evaluation/cases.json]
```

Reports are stored as `data/cases/<case_id>/reports/report_v<N>.{md,html,pdf}`; figures in
`data/cases/<case_id>/figures/v<N>/`.

### Tests

```bash
cd backend
uv run pytest -q
```

### Packaging for submission

```bash
python scripts/package_submission.py --group <N>    # -> ../CA6123_Group<N>_DiligenceBrief.zip
```

The archive contains the files git tracks (code, config, docs, tests) and never `.env.local`,
`data/`, `.venv`, `node_modules` or build output; the script checks that the API key is not in it.

### Project layout

```
config.toml              global defaults          .env.local   secrets (git-ignored)
backend/
  src/diligence/
    config.py            settings loader          llm.py       SDK / client wiring
    services.py          service container        memory.py    memory: queue, gate, injection
    schemas.py           pydantic models          render.py    Markdown rendering
    observability.py     event bus + trace store  cli.py       Typer CLI
    live.py              live AG-UI event hub     rag.py       chunks, embeddings, hybrid retrieval
    mcp_server.py        case library over MCP    evaluation.py red team + case metrics
    safety/              guardrails: requests, injection firewall, PII, report evidence check
    api/                 FastAPI app: REST, AG-UI workflow + assistant, runs, settings, memory, A2A
    storage/             SQLite schema, repositories, document library (FTS5, quote check)
    references.py        reference library: recording, APA entries, digests
    vision.py            multimodal interface
    sandbox/             sandbox provider, hardened Docker client
    report/              blocks + render check, charts, images, HTML template, PDF, publisher
    web/                 search (DDGS), fetch, PDF text and page rendering, source tiers
    roles/               agents and their tools, prompts, worked examples, runner
    workflow/            orchestrator state machine, investigation loop, budget
  tests/                 offline tests (fake LLM + fake web)
frontend/                web UI (React + Vite + Tailwind; AG-UI client)
sandbox/Dockerfile       agent sandbox image
docker-compose.yml       backend + sandbox images
docs/                    assignment brief, developer guide (Chinese), evaluation results
scripts/                 compose helper, submission packaging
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

---

## 10. Team contributions and use of AI tools

| | Member | Part presented in the video | Main contributions |
|---|---|---|---|
| A | GAO YAOKUN | Overview | Testing and evaluation: offline test suites with a role-aware fake LLM and a fake web layer; evidence-review scenarios (same-name companies, conflicting originals, a missing original); red-team request and prompt-injection sets (`diligence redteam`); case metrics (`diligence evaluate`) |
| B | GU SHUCHENG | Perceive and Reason | Context engineering and reasoning design: clarify agent and subject scoping; evidence layer with verified quotes; agentic RAG (`ask_library`); the supervisor's hypothesis-driven rounds and the reviewer as critic; request routing and editor routing |
| C | GUO YUNQI | Action and Learn | Tools and protocols: web, PDF, vision and sandbox tools; MCP server and A2A agent; few-shot worked examples, memory curator and learned lessons; observability (events, token use, traces) |
| D | HU JINTIAN | AI–human interaction and Responsible AI | Human-in-the-loop design and guardrails: scope and report checkpoints, depth and budget controls, annotation-based revision, approval-gated case assistant; request guardrail, web injection firewall, PII redaction, evidence and figure checks |

**Use of AI tools.** This work used the Claude Opus 5.5 coding assistant (Anthropic). The group
members reviewed and checked the work and take responsibility for it.
