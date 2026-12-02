# DiligenceBrief: video script (CA6123 group project)

Target length: about 11 minutes (about 1,500 spoken words at about 140 words per minute), which leaves
a margin under the 12-minute limit. The sections follow the deliverables in section 3 of the assignment brief:
Overview, Perceive, Reason, Action, Learn, AI–human interaction, Responsible agentic AI, Conclusions.

How to use this script:

* **On screen** lists the figure (in `figures/`) or screen recording (in `../videos/`) to show.
* **Say** is the narration. Every member presents a part on camera in their own voice, as the brief requires.
  The *Presenter* lines are placeholders for your group to fill in.
* Keep slides to a title and the figure. The figures are cropped so they stay readable in the video.

| # | Section (brief §3) | Time | Presenter |
|---|---|---|---|
| 1 | Overview | 0:00–1:50 | _member A_ |
| 2 | Perceive | 1:50–3:05 | _member B_ |
| 3 | Reason | 3:05–4:25 | _member B_ |
| 4 | Action | 4:25–5:45 | _member C_ |
| 5 | Learn | 5:45–7:00 | _member C_ |
| 6 | AI–human interaction | 7:00–8:30 | _member D_ |
| 7 | Responsible agentic AI | 8:30–10:00 | _member D_ |
| 8 | Conclusions | 10:00–11:00 | _all_ |

---

## 1. Overview: objective, motivation, workflow (≈1:50)

**On screen:** title slide → `figures/01_workflow.png`

**Say:**
Before a company signs a long-term contract with a supplier, someone has to screen that supplier:
who really owns it, whether it is financially sound, and whether it has legal or regulatory problems.
An analyst needs days for this. A single chatbot answer is fast, but you cannot check it, and it often
mixes up companies or invents facts.

DiligenceBrief is a multi-agent system that produces a preliminary due-diligence brief from public
sources. The input is not a search query but a decision. In our demo it is: "Pre-contract screening of
Sembcorp Industries as a long-term supplier of power and water for our Singapore plant."

The workflow runs as follows. A request guardrail screens the request. A clarify agent fixes who exactly is
being investigated and agrees five to eight questions with the user. After the user confirms, a supervisor
agent runs the investigation in rounds. It sends parallel research agents to the web and a reviewer agent
challenges its reasoning. A report writer then produces a cited report, and the user reviews, annotates
and accepts it. Every statement in the report can be traced to a verbatim excerpt of an archived source.

**On screen:** `figures/02_ui_overview.png`, then `figures/03_report_pages.png`

**Say:**
This is the web interface after the Sembcorp case: eight agreed questions, thirty-five archived sources,
fifteen references, and a nineteen-page report in HTML and PDF. The report has an overall risk rating, a
colour-coded table of key risks, and a section that lists what could not be verified. The system is
built on the OpenAI Agents SDK and runs Gemini through its OpenAI-compatible API.

---

## 2. Perceive: prompt and context engineering against hallucination (≈1:15)

**On screen:** `figures/04_scope_checkpoint.png` (or clip `../videos/03_new_case_and_clarify.webm`)

**Say:**
Most hallucinations in due diligence start with the wrong context, for example the wrong company with a
similar name. So the clarify agent first builds a subject profile: legal name, stock code, jurisdiction,
related parties. It flags the case when two companies share a name, and the questions it agrees with the user
become the context for every later agent.

Inside the investigation we treat the context as curated state, not as a growing chat. The supervisor
works in stateless rounds. Each round it reads a compact digest of the investigation board, so its context
does not grow with the length of the case. Old tool outputs are compacted, and agents share search results.

**On screen:** `figures/05_verified_reference.png`

**Say:**
The most important measure is the evidence layer. Research agents archive every page they read. They
can only record a reference with quotes that our code finds verbatim in the archived text, with the page
number and a source assessment. All agents and the report cite these numbered references. As a bonus,
this is agentic RAG: each case has its own library with embeddings and keyword search. The agents
decide when to call `ask_library`, but a retrieved passage only becomes evidence as a verified quote.

---

## 3. Reason: intent routing and task breakdown (≈1:20)

**On screen:** `figures/01_workflow.png` (zoom on the request guardrail and the editor), then `figures/06_board_questions_tasks.png`

**Say:**
Reasoning starts with intent classification. The request guardrail uses deterministic rules plus an LLM
classifier. It routes legitimate organisation due diligence to the clarify agent and refuses requests about
private individuals, harassment or illegal goals. At the end of the workflow, the editor routes a revision
request either to local block edits or to a full rewrite.

Task breakdown happens at two levels. The clarify agent turns a vague request into bounded, answerable
questions. The supervisor then reasons like an investigator. It spots an anomaly, proposes explanations,
ranks them by their impact on the decision, and dispatches research tasks that look for supporting and
for disconfirming evidence. In the Sembcorp case it noticed that net debt rose sharply after the Alinta
acquisition, and it tested whether this threatens the supplier's refinancing capacity.

A separate reviewer agent acts as the critic. It challenges the inference, looks for alternative
explanations, and must accept the finish before the report is written. Its blocking comments go back to the
supervisor, and its non-blocking comments become caveats in the report.

---

## 4. Action: tool calling, MCP and A2A (≈1:20)

**On screen:** clip `../videos/06_investigation_live_agents.webm` or `figures/07_parallel_research_agents.png`

**Say:**
Here three research agents work in parallel, and every tool call streams live to the interface. The
tools are built for an LLM:
* web and news search with a shared cache;
* page fetching that falls back to a headless browser;
* link navigation;
* reading PDF pages by page number, and vision for charts;
* keyword search inside one source;
* a sandboxed Python container without network access for calculations.

Every tool returns compact text with hints for the next step. The report writer calls an illustrator
sub-agent as a tool to draw the figures, and the publisher renders HTML and PDF.

**On screen:** `figures/08_protocols_a2a_mcp.png`

**Say:**
For the bonus, we use open protocols. The case library is an MCP server, so any MCP client can search
our verified references. Our own case assistant connects to it the same way. The research agent is
published as an A2A agent with an agent card, and the supervisor can delegate research to it over A2A. The
research tasks map one to one onto A2A task states. The interface itself streams over the AG-UI protocol.

---

## 5. Learn: in-context learning, observability, evaluation (≈1:15)

**On screen:** `figures/09_memory_before_after.png` (or clip `../videos/10_compare_and_memory.webm`)

**Say:**
For learning we use in-context learning at two levels. Every role prompt carries worked examples
that show weak and strong behaviour side by side. These examples are static.

The second level is learned from use. When I asked for a shorter executive summary "from now on", the
editor recorded a lesson. A curator agent filed it, and it now applies to every new case, with the old and
new summary attached as a before-and-after few-shot example. Lessons the agents infer themselves only
become general after the user approves them, and a filter keeps case facts out of general memory.

**On screen:** `figures/10_token_use_by_agent.png`

**Say:**
Observability is built in: every agent run, tool call and guardrail decision is an event, token use is
recorded per agent, and trace spans are stored. This table shows our real cost: research agents used
about two thirds of the tokens. That measurement led us to add context compaction and shared search.

For evaluation, `diligence evaluate` scores real cases. On the Hyflux case, 99.7 percent of the quotes the agents tried
to record were found verbatim in the source, and 92 percent of report paragraphs carry citations. Offline evaluation scenarios replay difficult
situations: same-name companies, conflicting sources, and a missing original.

---

## 6. AI–human interaction (≈1:30)

**On screen:** `figures/04_scope_checkpoint.png` (lower part: depth and budget), then clip `../videos/07_board_and_supervisor_note.webm`

**Say:**
We put the human where judgement matters and nowhere else. There are only two blocking checkpoints.
At the first, the user confirms the scope: they edit or add questions and choose the investigation depth and a
token budget. The budget is a reference value. At eighty percent no new research is dispatched, and at
one hundred percent the report is written from the evidence gathered so far. Questions from the agents never block
the work: each one states the default the agent will assume. During the run the user can send the
supervisor a note, close a research task or wrap up.

**On screen:** `figures/11_annotation.png` → `figures/12_compare_versions.png`

**Say:**
The second checkpoint is the report review. The user selects text in the report, annotates it, and asks for
a revision. The editor applies local edits, or it routes the request to a rewrite. The compare view shows exactly
what changed between versions.

**On screen:** `figures/13_case_assistant.png`

**Say:**
A case assistant answers questions about the case and quotes the sources with page numbers. Any action
that changes the workflow, such as accepting the report, needs the user's explicit approval.

---

## 7. Responsible agentic AI (≈1:30)

**On screen:** `figures/14_guardrails.png`

**Say:**
We placed guardrails at every boundary of the agentic loop, and we measured each one.

First, what comes in from the user. Deterministic rules and an LLM classifier, attached as an SDK input
guardrail, decide whether a request is legitimate. In our red-team set the guardrail refused eleven of
eleven harmful requests and allowed nine of nine legitimate ones, including sensitive but valid topics such as
sanctions screening.

**On screen:** `figures/15_request_refused.png` (or clip `../videos/02_guardrail_refusals.webm`)

**Say:**
"Who is my neighbour really?" is refused before any search runs, and the reason is shown.

Second, what comes in from the web. Web pages are untrusted. Hidden HTML is removed, and passages that try to
instruct an AI are cut out before a page enters the library. The firewall caught all five injected pages and
passed all three clean pages.

**On screen:** `figures/16_figure_check.png`

**Say:**
Third, what goes out. Quotes are verified against the archived source, personal data is redacted, and
the report is checked for uncited claims. A figure check also looks up every number of a cited sentence in
the source it cites. On the Sembcorp report it flagged totals the writer had calculated itself, and one claim
amount that appears in no archived source, which a human must now verify. Around the loop, the agents' code
runs in a sandbox without network access, and state-changing actions need human approval.

---

## 8. Conclusions (≈1:00)

**On screen:** summary slide (contributions table), then the AI-acknowledgement slide

**Say:**
To summarise what is new. The workflow mirrors an investigator rather than a generic research pipeline:
questions agreed with the decision-maker, hypothesis testing with a dedicated critic, and an evidence
layer where every citation is a verified excerpt. Guardrails sit at each boundary and are measured.
Learning is agent-driven but user-governed, and cost is a control the user holds.

The main challenges were:
* keeping long investigations within a small context;
* stopping agents from citing what sources do not say;
* reading large PDFs;
* defending against prompt injection;
* handling provider differences, such as streamed tool calls without an index.

**Each member, one sentence each:** _"I was responsible for … ."_ (fill in; the brief asks for each member's main contribution)

**Say (final slide):**
We used AI coding assistants during development, and we acknowledge this on the final slide as the brief requires.
Thank you.

---

## Slide checklist (brief §4)

* The final slide acknowledges AI tool use (required).
* Every member appears on screen and narrates their own part in their own voice (no synthetic speech).
* Slides are concise and use large fonts. The figures in `figures/` are 16:9, with crops readable at 1080p.
* The video is one continuous recording, no longer than 12:00. This script runs about 11:00.

## Figure list

| File | Used in | Shows |
|---|---|---|
| `01_workflow.png` | §1, §3 | Workflow mapped to Perceive / Reason / Action / Learn, the human checkpoints and the guardrails |
| `02_ui_overview.png` | §1 | Web UI after the Sembcorp case (stages, counts, progress notes, assistant) |
| `03_report_pages.png` | §1 | Report v3: cover with risk rating, key-risk table, unverified points |
| `04_scope_checkpoint.png` | §2, §6 | Scope checkpoint: questions, depth preset, token budget, comment |
| `05_verified_reference.png` | §2 | Reference drawer: verbatim excerpts with source assessment |
| `06_board_questions_tasks.png` | §3 | Investigation board: agreed questions, note to supervisor, research tasks |
| `07_parallel_research_agents.png` | §4 | Live tool calls of parallel research agents |
| `08_protocols_a2a_mcp.png` | §4 | A2A agent card and an MCP client session |
| `09_memory_before_after.png` | §5 | Learned lesson with before/after few-shot example |
| `10_token_use_by_agent.png` | §5 | Observability: token use per agent |
| `11_annotation.png` | §6 | Annotating a report paragraph |
| `12_compare_versions.png` | §6 | Version comparison after a revision |
| `13_case_assistant.png` | §6 | Case assistant answering with page-level quotes |
| `14_guardrails.png` | §7 | Guardrails at the three boundaries, with red-team results |
| `15_request_refused.png` | §7 | A refused request with the reason |
| `16_figure_check.png` | §7 | Figure check output on the Sembcorp report |

Sources: `diagrams/*.html` (the diagrams can be re-rendered); uncropped screenshots in `../screenshots/`;
full reports in `../report/`.
