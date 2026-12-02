# DiligenceBrief: video script (CA6123 group project)

Generated together with the slide deck `DiligenceBrief_video_slides.pptx`. The narration is also in the deck's
speaker notes. Sections follow the deliverables in §3 of the assignment brief.

| Member | Name | Presents |
|---|---|---|
| A | GAO YAOKUN | Overview |
| B | GU SHUCHENG | Perceive · Reason |
| C | GUO YUNQI | Action · Learn |
| D | HU JINTIAN | Human interaction · Responsible AI |

Spoken words: about 1230 (≈8.8 min at 140 words/min); with slide changes and
short demo clips the video runs about 10–11 minutes, under the 12-minute limit.


## Opening

### Slide 1: Cover

*Presenter:* A · GAO YAOKUN

> Hello, we are Gao Yaokun, Gu Shucheng, Guo Yunqi and Hu Jintian. Our project, DiligenceBrief, is a team of AI agents that screens a company before you sign a contract with it, and every sentence of its report can be traced back to the source it came from.

### Slide 2: A decision, not a query

*Presenter:* A · GAO YAOKUN

> The input is not a search query but a decision. In our demo the user asks for a pre-contract screening of Sembcorp Industries as a long-term supplier of power and water. The agents agreed eight questions, read thirty-five sources and wrote a nineteen-page cited report.


## 1 · Overview

### Slide 3: Agentic workflow

*Presenter:* A · GAO YAOKUN
*On screen:* `figures/01_workflow.png`

> **I'm Gao Yaokun. I was responsible for testing and evaluation, and I'll start with the overview.** Before a company signs a long-term contract with a supplier, someone has to screen it: who owns it, is it financially sound, does it have legal or regulatory problems. An analyst needs days for this; a single chatbot answer is fast but cannot be checked, and it often mixes up companies or invents facts. DiligenceBrief works like a small investigation team. A guardrail screens the request. A clarify agent fixes who exactly is investigated and agrees five to eight questions with the user. After the user confirms, a supervisor runs the investigation in rounds, sends parallel research agents to the web, and a reviewer challenges its reasoning. A report writer produces a cited report that the user reviews, annotates and accepts.

### Slide 4: What the user gets

*Presenter:* A · GAO YAOKUN
*On screen:* `figures/02_ui_overview.png`, `figures/03_report_pages.png`

> This is the interface after the Sembcorp case, and the report: an overall risk rating, a colour-coded table of key risks, and a section on what could not be verified. Every statement can be traced to a verbatim excerpt of an archived source. The system is built on the OpenAI Agents SDK with Gemini.


## 2 · Perceive

### Slide 5: Right subject, curated context

*Presenter:* B · GU SHUCHENG
*On screen:* `figures/04_scope_checkpoint.png` (or clip `../videos/03_new_case_and_clarify.webm`)

> **I'm Gu Shucheng. I worked on context engineering and the reasoning design of the agents.** Most hallucinations in due diligence start with the wrong context, for example the wrong company with a similar name. So the clarify agent first builds a subject profile: legal name, stock code, jurisdiction, related parties. It flags a case when two companies share a name, and the agreed questions frame every later agent. Inside the investigation the supervisor works in stateless rounds over a compact digest of the board, so its context does not grow with the case.

### Slide 6: Evidence layer and agentic RAG

*Presenter:* B · GU SHUCHENG
*On screen:* `figures/05_verified_reference.png`

> The most important measure is the evidence layer. Research agents archive every page they read, and can only record a reference with quotes that our code finds verbatim in the archived text, with the page number and a source assessment. All agents and the report cite these numbered references. This is also our agentic RAG: each case has its own library with embeddings and keyword search, and a retrieved passage only becomes evidence as a verified quote.


## 3 · Reason

### Slide 7: Routing and task breakdown

*Presenter:* B · GU SHUCHENG
*On screen:* `figures/06_board_questions_tasks.png` (or clip `../videos/07_board_and_supervisor_note.webm`)

> Reasoning starts with intent classification: the request guardrail routes legitimate organisation due diligence to the clarify agent and refuses requests about private individuals or illegal goals. At the end, the editor routes a revision to local edits or a rewrite. Task breakdown happens at two levels: the clarify agent turns a vague request into answerable questions, and the supervisor breaks each question into focused research tasks.

### Slide 8: Investigate like an analyst

*Presenter:* B · GU SHUCHENG

> The supervisor reasons like an investigator. It spots an anomaly, proposes explanations, ranks them by their impact on the decision, and dispatches research that looks for supporting and disconfirming evidence. In the Sembcorp case it noticed that net debt rose sharply after the Alinta acquisition and tested whether this threatens refinancing. A separate reviewer agent challenges the inference and must accept the finish; its blocking comments go back to the supervisor, the rest become caveats in the report.


## 4 · Action

### Slide 9: Tools built for an LLM

*Presenter:* C · GUO YUNQI
*On screen:* `figures/07_parallel_research_agents.png` (or clip `../videos/06_investigation_live_agents.webm`)

> **I'm Guo Yunqi. I built the tools, the MCP and A2A protocols, and memory and learning.** Here three research agents work in parallel, and every tool call streams live to the interface. The tools are built for an LLM: web search with a shared cache, page fetching with a browser fallback, reading PDF pages by number, vision for charts, and a sandboxed Python container without network access for calculations. Each tool returns compact text with hints for the next step.

### Slide 10: Open protocols: MCP and A2A

*Presenter:* C · GUO YUNQI
*On screen:* `figures/08_protocols_a2a_mcp.png`

> For the bonus we use open protocols. The case library is an MCP server, so any MCP client, including our own case assistant, can search the verified references. The research agent is published as an A2A agent with an agent card, and the supervisor can delegate research to it over A2A. The interface streams over AG-UI.


## 5 · Learn

### Slide 11: In-context learning from use

*Presenter:* C · GUO YUNQI
*On screen:* `figures/09_memory_before_after.png` (or clip `../videos/10_compare_and_memory.webm`)

> Learning uses in-context learning at two levels. Every role prompt carries static worked examples of weak and strong behaviour. And the system learns from use: when I asked for a shorter executive summary from now on, the editor recorded a lesson, a curator agent filed it, and it now applies to every case, with the old and new summary attached as a few-shot example. Lessons the agents infer themselves only become general after the user approves them.

### Slide 12: Observability and evaluation

*Presenter:* C · GUO YUNQI
*On screen:* `figures/10_token_use_by_agent.png`

> Every agent run, tool call and guardrail decision is an event, and token use is recorded per agent. This table shows research agents used about two thirds of the tokens, which led us to add compaction and shared search. For evaluation, diligence evaluate scores real cases: on the Hyflux case 99.7 percent of quotes were found verbatim and 92 percent of paragraphs carry citations. Offline scenarios replay hard cases such as same-name companies, conflicting sources and a missing original.


## 6 · AI–human interaction

### Slide 13: Humans where judgement matters

*Presenter:* D · HU JINTIAN
*On screen:* `figures/04_scope_checkpoint.png` (or clip `../videos/05_scope_checkpoint.webm`)

> **I'm Hu Jintian. I designed the human interaction and the guardrails.** We put the human where judgement matters and nowhere else. There are only two blocking checkpoints. At the first, the user confirms the scope, edits questions and chooses the depth and a token budget. The budget is a reference: at eighty percent no new research is dispatched, at one hundred percent the report is written from the evidence so far. During the run the user can send the supervisor a note, close a task or wrap up.

### Slide 14: Review, revise, ask

*Presenter:* D · HU JINTIAN
*On screen:* `figures/11_annotation.png`, `figures/12_compare_versions.png`, `figures/13_case_assistant.png` (or clip `../videos/09_annotation_and_revision.webm, 11_case_assistant_mcp.webm`)

> The second checkpoint is the report review. The user annotates text and asks for a revision; the editor applies local edits or routes it to a rewrite, and the compare view shows what changed. A case assistant answers questions with page-level quotes, and any action that changes the workflow needs the user's approval.


## 7 · Responsible AI

### Slide 15: Guardrails at every boundary

*Presenter:* D · HU JINTIAN
*On screen:* `figures/14_guardrails.png`

> We placed guardrails at every boundary of the agentic loop and measured each one. For requests, rules and an LLM classifier attached as an SDK input guardrail refused eleven of eleven harmful requests in our red-team set and allowed nine of nine legitimate ones. Web pages are untrusted: hidden HTML and passages that try to instruct an AI are removed before a page enters the library; all five injected pages were caught.

### Slide 16: Refuse early, check what goes out

*Presenter:* D · HU JINTIAN
*On screen:* `figures/15_request_refused.png`, `figures/16_figure_check.png` (or clip `../videos/02_guardrail_refusals.webm`)

> “Who is my neighbour really?” is refused before any search runs. For what goes out, quotes are verified, personal data is redacted, and a figure check looks up every number of a cited sentence in its source. On the Sembcorp report it flagged totals the writer calculated itself, and one claim amount found in no archived source, which a human must now verify.


## 8 · Conclusions

### Slide 17: What is new, what was hard

*Presenter:* all members

> To summarise: the workflow mirrors an investigator, with agreed questions, hypothesis testing and a dedicated critic; every citation is a verified excerpt; guardrails sit at each boundary and are measured; and learning is agent-driven but user-governed. The main challenges were keeping long investigations within a small context, stopping agents from citing what sources do not say, reading large PDFs, and prompt injection. Thank you.

### Slide 18: Team contributions

*Presenter:* no narration

_(shown briefly at the end, no narration)_

### Slide 19: Use of AI tools

*Presenter:* no narration

_(shown briefly at the end, no narration)_

## Team contributions (shown on the closing slide, not narrated)

| | Member | Part presented | Main contributions |
|---|---|---|---|
| A | GAO YAOKUN | Testing and evaluation | Offline test suites with a fake LLM and fake web layer; evidence-review scenarios (same-name companies, conflicting originals, missing original); red-team request and injection sets; case metrics (diligence evaluate) |
| B | GU SHUCHENG | Perceive and Reason | Clarify agent and subject scoping; evidence layer with verified quotes; agentic RAG; supervisor's hypothesis-driven rounds and the reviewer as critic; request routing and editor routing |
| C | GUO YUNQI | Action and Learn | Web, PDF, vision and sandbox tools; MCP server and A2A agent; few-shot examples, memory curator and learned lessons; observability (events, tokens, traces) |
| D | HU JINTIAN | AI–human interaction and Responsible AI | Scope and report checkpoints, depth/budget controls, annotation-based revision, case assistant with approvals; request guardrail, web injection firewall, PII redaction, evidence and figure checks |

## Use of AI tools (final slide)

This work used the Claude Opus 5.5 coding assistant (Anthropic). The group members reviewed and checked the work and take responsibility for it.

## Recording checklist (brief §4)

* Every member appears on screen and narrates their own part in their own voice (no synthetic speech).
* One continuous video, at most 12:00; the final slide acknowledges AI tool use.
* Figures in `figures/` are 16:9 crops readable at 1080p; diagrams can be re-rendered from `diagrams/*.html`.
