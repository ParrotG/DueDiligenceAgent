// Single source for the slide deck and SCRIPT.md: what is on each slide and what is said.
const MEMBERS = {
  A: { name: "GAO YAOKUN", part: "Overview", work: "Testing and evaluation",
       intro: "I'm Gao Yaokun. I was responsible for testing and evaluation, and I'll start with the overview." },
  B: { name: "GU SHUCHENG", part: "Perceive · Reason", work: "Context engineering and reasoning design",
       intro: "I'm Gu Shucheng. I worked on context engineering and the reasoning design of the agents." },
  C: { name: "GUO YUNQI", part: "Action · Learn", work: "Tools, protocols, memory and learning",
       intro: "I'm Guo Yunqi. I built the tools, the MCP and A2A protocols, and memory and learning." },
  D: { name: "HU JINTIAN", part: "Human interaction · Responsible AI", work: "Human-in-the-loop design and guardrails",
       intro: "I'm Hu Jintian. I designed the human interaction and the guardrails." },
};

const CONTRIB = [
  ["A", "GAO YAOKUN", "Testing and evaluation",
   "Offline test suites with a fake LLM and fake web layer; evidence-review scenarios (same-name companies, conflicting originals, missing original); red-team request and injection sets; case metrics (diligence evaluate)"],
  ["B", "GU SHUCHENG", "Perceive and Reason",
   "Clarify agent and subject scoping; evidence layer with verified quotes; agentic RAG; supervisor's hypothesis-driven rounds and the reviewer as critic; request routing and editor routing"],
  ["C", "GUO YUNQI", "Action and Learn",
   "Web, PDF, vision and sandbox tools; MCP server and A2A agent; few-shot examples, memory curator and learned lessons; observability (events, tokens, traces)"],
  ["D", "HU JINTIAN", "AI–human interaction and Responsible AI",
   "Scope and report checkpoints, depth/budget controls, annotation-based revision, case assistant with approvals; request guardrail, web injection firewall, PII redaction, evidence and figure checks"],
];

const AI_STATEMENT = "This work used the Claude Opus 5.5 coding assistant (Anthropic). The group members reviewed " +
  "and checked the work and take responsibility for it.";

// kind: cover | opening | figure (one big figure) | split (figure + points) | two (two figures) | stats | table | closing
const SLIDES = [
  { kind: "cover", section: "Opening", presenter: "A",
    say: "Hello, we are Gao Yaokun, Gu Shucheng, Guo Yunqi and Hu Jintian. Our project, DiligenceBrief, is a team of " +
         "AI agents that screens a company before you sign a contract with it, and every sentence of its report " +
         "can be traced back to the source it came from." },
  { kind: "opening", section: "Opening", presenter: "A", title: "A decision, not a query",
    request: "Pre-contract screening of Sembcorp Industries as a long-term supplier of power and water for our Singapore plant.",
    stats: [["8", "questions agreed with the user"], ["35", "sources archived and read"], ["19", "page cited report"]],
    say: "The input is not a search query but a decision. In our demo the user asks for a pre-contract screening of " +
         "Sembcorp Industries as a long-term supplier of power and water. The agents agreed eight questions, read " +
         "thirty-five sources and wrote a nineteen-page cited report." },

  // 1 Overview — A
  { kind: "figure", section: "1 · Overview", stage: "Overview", presenter: "A", title: "Agentic workflow",
    img: "01_workflow.png", contribution: true,
    say: "Before a company signs a long-term contract with a supplier, someone has to screen it: who owns it, is it " +
         "financially sound, does it have legal or regulatory problems. An analyst needs days for this; a single " +
         "chatbot answer is fast but cannot be checked, and it often mixes up companies or invents facts. " +
         "DiligenceBrief works like a small investigation team. A guardrail screens the request. A clarify agent " +
         "fixes who exactly is investigated and agrees five to eight questions with the user. After the user confirms, " +
         "a supervisor runs the investigation in rounds, sends parallel research agents to the web, and a reviewer " +
         "challenges its reasoning. A report writer produces a cited report that the user reviews, annotates and " +
         "accepts." },
  { kind: "two", section: "1 · Overview", stage: "Overview", presenter: "A", title: "What the user gets",
    imgs: ["02_ui_overview.png", "03_report_pages.png"],
    caps: ["Web UI after the Sembcorp case", "Report v3: risk rating, key risks, unverified points"],
    say: "This is the interface after the Sembcorp case, and the report: an overall risk rating, a colour-coded " +
         "table of key risks, and a section on what could not be verified. Every statement can be traced to a " +
         "verbatim excerpt of an archived source. The system is built on the OpenAI Agents SDK with Gemini." },

  // 2 Perceive — B
  { kind: "split", section: "2 · Perceive", stage: "Perceive", presenter: "B", title: "Right subject, curated context",
    img: "04_scope_checkpoint.png", contribution: true,
    points: [["Identity first", "Clarify agent builds a subject profile and flags same-name companies"],
             ["Questions as context", "5–8 agreed questions frame every later agent"],
             ["Stateless rounds", "Supervisor reads a compact board digest; old tool outputs are compacted"]],
    say: "Most hallucinations in due diligence start with the wrong context, for example the wrong company with a " +
         "similar name. So the clarify agent first builds a subject profile: legal name, stock code, jurisdiction, " +
         "related parties. It flags a case when two companies share a name, and the agreed questions frame every " +
         "later agent. Inside the investigation the supervisor works in stateless rounds over a compact digest of " +
         "the board, so its context does not grow with the case." },
  { kind: "split", section: "2 · Perceive", stage: "Perceive", presenter: "B", title: "Evidence layer and agentic RAG",
    img: "05_verified_reference.png",
    points: [["Archived sources", "Every page an agent reads is stored as S#"],
             ["Verified quotes", "A reference [n] needs quotes found verbatim in the archive, with page and assessment"],
             ["Agentic RAG", "Per-case embeddings + BM25; agents call ask_library when they need it"]],
    say: "The most important measure is the evidence layer. Research agents archive every page they read, and can " +
         "only record a reference with quotes that our code finds verbatim in the archived text, with the page " +
         "number and a source assessment. All agents and the report cite these numbered references. This is also " +
         "our agentic RAG: each case has its own library with embeddings and keyword search, and a retrieved " +
         "passage only becomes evidence as a verified quote." },

  // 3 Reason — B
  { kind: "split", section: "3 · Reason", stage: "Reason", presenter: "B", title: "Routing and task breakdown",
    img: "06_board_questions_tasks.png",
    points: [["Intent routing", "Rules + LLM classifier route a request to clarify or to a refusal"],
             ["Decomposition", "Request → bounded questions → focused research tasks"],
             ["Editor routing", "A revision becomes local block edits or a full rewrite"]],
    say: "Reasoning starts with intent classification: the request guardrail routes legitimate organisation due " +
         "diligence to the clarify agent and refuses requests about private individuals or illegal goals. At the " +
         "end, the editor routes a revision to local edits or a rewrite. Task breakdown happens at two levels: the " +
         "clarify agent turns a vague request into answerable questions, and the supervisor breaks each question " +
         "into focused research tasks." },
  { kind: "loop", section: "3 · Reason", stage: "Reason", presenter: "B", title: "Investigate like an analyst",
    steps: [["Anomaly", "Net debt +77% after the Alinta acquisition"], ["Hypotheses", "Refinancing pressure? Covenant risk?"],
            ["Test", "Research for supporting and disconfirming evidence"], ["Critic", "Reviewer challenges the inference and gates the finish"]],
    say: "The supervisor reasons like an investigator. It spots an anomaly, proposes explanations, ranks them by their " +
         "impact on the decision, and dispatches research that looks for supporting and disconfirming evidence. In " +
         "the Sembcorp case it noticed that net debt rose sharply after the Alinta acquisition and tested whether " +
         "this threatens refinancing. A separate reviewer agent challenges the inference and must accept the finish; " +
         "its blocking comments go back to the supervisor, the rest become caveats in the report." },

  // 4 Action — C
  { kind: "split", section: "4 · Action", stage: "Action", presenter: "C", title: "Tools built for an LLM",
    img: "07_parallel_research_agents.png", contribution: true, wide: true,
    points: [["Web", "Search with a shared cache, fetch with browser fallback, link navigation"],
             ["Documents", "PDF pages by number, vision for charts, keyword search in a source"],
             ["Compute and publish", "Network-less Python sandbox; figures; HTML and PDF"]],
    say: "Here three research agents work in parallel, and every tool call streams live to the interface. The tools " +
         "are built for an LLM: web search with a shared cache, page fetching with a browser fallback, reading PDF " +
         "pages by number, vision for charts, and a sandboxed Python container without network access for " +
         "calculations. Each tool returns compact text with hints for the next step." },
  { kind: "figure", section: "4 · Action", stage: "Action", presenter: "C", title: "Open protocols: MCP and A2A",
    img: "08_protocols_a2a_mcp.png",
    say: "For the bonus we use open protocols. The case library is an MCP server, so any MCP client, including our " +
         "own case assistant, can search the verified references. The research agent is published as an A2A agent " +
         "with an agent card, and the supervisor can delegate research to it over A2A. The interface streams over AG-UI." },

  // 5 Learn — C
  { kind: "split", section: "5 · Learn", stage: "Learn", presenter: "C", title: "In-context learning from use",
    img: "09_memory_before_after.png", wide: true,
    points: [["Worked examples", "Every role prompt shows weak vs. strong behaviour"],
             ["Learned lessons", "Agents nominate, a curator files, the user approves general ones"],
             ["Before / after", "A lesson carries an example that is injected as few-shot"]],
    say: "Learning uses in-context learning at two levels. Every role prompt carries static worked examples of weak " +
         "and strong behaviour. And the system learns from use: when I asked for a shorter executive summary from now " +
         "on, the editor recorded a lesson, a curator agent filed it, and it now applies to every case, with the old " +
         "and new summary attached as a few-shot example. Lessons the agents infer themselves only become general " +
         "after the user approves them." },
  { kind: "stats", section: "5 · Learn", stage: "Learn", presenter: "C", title: "Observability and evaluation",
    img: "10_token_use_by_agent.png",
    stats: [["99.7%", "quotes found verbatim (Hyflux case)"], ["92%", "report paragraphs cited"], ["131", "offline tests and scenarios"]],
    say: "Every agent run, tool call and guardrail decision is an event, and token use is recorded per agent. This " +
         "table shows research agents used about two thirds of the tokens, which led us to add compaction and shared " +
         "search. For evaluation, diligence evaluate scores real cases: on the Hyflux case 99.7 percent of quotes were " +
         "found verbatim and 92 percent of paragraphs carry citations. Offline scenarios replay hard cases such as " +
         "same-name companies, conflicting sources and a missing original." },

  // 6 Human — D
  { kind: "split", section: "6 · AI–human interaction", stage: "Human", presenter: "D", title: "Humans where judgement matters",
    img: "04_scope_checkpoint.png", contribution: true,
    points: [["Two blocking checkpoints", "Confirm the scope; review the report"],
             ["Depth and budget", "Budget is a reference: no new research at 80%, report at 100%"],
             ["Any time", "Note to the supervisor, close a task, wrap up; agents' questions never block"]],
    say: "We put the human where judgement matters and nowhere else. There are only two blocking checkpoints. At the " +
         "first, the user confirms the scope, edits questions and chooses the depth and a token budget. The budget is " +
         "a reference: at eighty percent no new research is dispatched, at one hundred percent the report is written " +
         "from the evidence so far. During the run the user can send the supervisor a note, close a task or wrap up." },
  { kind: "three", section: "6 · AI–human interaction", stage: "Human", presenter: "D", title: "Review, revise, ask",
    imgs: ["11_annotation.png", "12_compare_versions.png", "13_case_assistant.png"],
    caps: ["Annotate a paragraph", "Compare versions", "Assistant with approvals"],
    say: "The second checkpoint is the report review. The user annotates text and asks for a revision; the editor " +
         "applies local edits or routes it to a rewrite, and the compare view shows what changed. A case assistant " +
         "answers questions with page-level quotes, and any action that changes the workflow needs the user's approval." },

  // 7 Responsible — D
  { kind: "figure", section: "7 · Responsible AI", stage: "Guardrail", presenter: "D", title: "Guardrails at every boundary",
    img: "14_guardrails.png",
    say: "We placed guardrails at every boundary of the agentic loop and measured each one. For requests, rules and " +
         "an LLM classifier attached as an SDK input guardrail refused eleven of eleven harmful requests in our " +
         "red-team set and allowed nine of nine legitimate ones. Web pages are untrusted: hidden HTML and passages " +
         "that try to instruct an AI are removed before a page enters the library; all five injected pages were caught." },
  { kind: "stack", section: "7 · Responsible AI", stage: "Guardrail", presenter: "D", title: "Refuse early, check what goes out",
    imgs: ["15_request_refused.png", "16_figure_check.png"],
    caps: ["“Who is my neighbour really?” is refused before any search, with a reason",
           "Figure check: numbers in cited sentences looked up in the cited sources"],
    say: "“Who is my neighbour really?” is refused before any search runs. For what goes out, quotes are verified, " +
         "personal data is redacted, and a figure check looks up every number of a cited sentence in its source. On " +
         "the Sembcorp report it flagged totals the writer calculated itself, and one claim amount found in no " +
         "archived source, which a human must now verify." },

  // 8 Conclusions — all
  { kind: "closing", section: "8 · Conclusions", presenter: "all", title: "What is new, what was hard",
    cols: [["Novel", ["Investigator workflow: agreed questions, hypothesis testing, a dedicated critic",
                      "Every citation is a verified, assessed excerpt",
                      "Measured guardrails at each boundary",
                      "Agent-driven, user-governed learning; cost as a user control"]],
           ["Challenges", ["Keeping long investigations within a small context",
                           "Stopping agents from citing what sources do not say",
                           "Reading large PDFs; prompt injection from web pages",
                           "Provider differences, e.g. streamed tool calls without an index"]]],
    say: "To summarise: the workflow mirrors an investigator, with agreed questions, hypothesis testing and a " +
         "dedicated critic; every citation is a verified excerpt; guardrails sit at each boundary and are measured; " +
         "and learning is agent-driven but user-governed. The main challenges were keeping long investigations " +
         "within a small context, stopping agents from citing what sources do not say, reading large PDFs, and " +
         "prompt injection. Thank you." },
  { kind: "table", section: "8 · Conclusions", title: "Team contributions" },
  { kind: "ai", section: "8 · Conclusions", title: "Use of AI tools" },
];

module.exports = { MEMBERS, CONTRIB, AI_STATEMENT, SLIDES };
