// Shapes returned by the DiligenceBrief API (backend/src/diligence/api).

export type Level = "high" | "medium" | "low";
export type OverallRisk = "high" | "elevated" | "moderate" | "low" | "insufficient_information";
export type InterruptKind = "confirm_scope" | "review_report";

export interface CaseSummary {
  id: string;
  title: string;
  request: string;
  status: string;
  stage: string;
  created_at: string;
  updated_at: string;
  total_tokens: number;
  running: boolean;
  pausing: boolean;
  pending: InterruptKind | null;
  open_questions: number;          // non-blocking questions of the agents to the user
  memory_pending: number;          // learned lessons of this case waiting for the user's approval
  overall_risk: OverallRisk | null;
  report_version: number | null;
  report_status: string | null;
  archived: boolean;
  options: { auto?: boolean; depth?: string; token_budget?: number };
  budget: BudgetInfo;
  refusal: { category: string; reason: string } | null;   // set when the request guardrail refused the case
}

export interface BudgetInfo {
  used: number;
  budget: number;            // 0 = unlimited
  phase: "ok" | "wrap_up" | "exhausted";
  wrap_up_requested: boolean;
  depth: string;
  estimate: number;          // typical tokens of the depth preset
  stopped_by: "user" | "budget" | null;
}

export interface DepthPresets {
  default: string;
  token_budget: number;
  budget_wrap_up: number;
  presets: Record<string, { estimate_tokens: number; max_research_tasks: number; researcher_max_turns: number }>;
}

export interface StageInfo {
  key: string;
  label: string;
  state: "done" | "current" | "todo";
}

export interface TaskInfo {
  id: string;
  question: string;
  status: string;
  refs: number;
  follow_up_of: string;
}

export interface CaseState extends CaseSummary {
  missing?: boolean;
  case_id: string;
  stages: StageInfo[];
  counts: {
    sources: number;
    references: number;
    excerpts: number;
    questions: number;
    questions_by_status: Record<string, number>;
    claims: number;
    claims_by_status: Record<string, number>;
    reviews_open: number;
    annotations_open: number;
  };
  round: number;
  tasks: TaskInfo[];
  user_questions: UserQuestion[];
  interrupt: { id: number; kind: InterruptKind; actions: string[]; message: string } | null;
  last_outcome: { type: string; message?: string } | null;
}

export interface CaseEvent {
  id: number;
  case_id: string;
  ts: string;
  kind: string;
  message: string;
  stage: string;
  agent: string;
  data: Record<string, unknown>;
}

export interface PendingInterrupt {
  id: number;
  kind: InterruptKind;
  actions: string[];
  message: string;
  payload: Record<string, any>;
}

export interface Alias { name: string; kind: string; note: string }
export interface RelatedEntity { name: string; relation: string; detail: string }
export interface ScopeQuestion { id: string; question: string; why: string }
export interface CaseScope {
  subject_name: string;
  entity_type: string;
  summary: string;
  jurisdiction: string;
  headquarters: string;
  website: string;
  industry: string;
  identifiers: { scheme: string; value: string }[];
  aliases: Alias[];
  related_entities: RelatedEntity[];
  history: { date: string; event: string }[];
  purpose: string;
  key_signals: string[];
  questions: ScopeQuestion[];
  is_ambiguous: boolean;
  candidates: { name: string; description: string; distinguishing_facts: string }[];
  source_ids: string[];
}
export interface ChatTurn { role: "user" | "assistant"; text: string }

// ------------------------------------------------------------------ investigation board
export interface BoardQuestion {
  id: string;
  question: string;
  why: string;
  origin: string;
  status: "open" | "answered" | "partial" | "unverifiable" | "dropped";
  answer: string;
  confidence: string;
  missing: string;
  updated_by: string;
}

export interface Claim {
  id: string;
  kind: "observation" | "hypothesis" | "conclusion";
  statement: string;
  reasoning: string;
  support: number[];
  counter: number[];
  status: "open" | "supported" | "weakened" | "refuted" | "unverifiable";
  confidence: string;
  impact: string;
  question_ids: string[];
  created_by: string;
}

export interface Review {
  id: string;
  round: number;
  target: string;
  kind: string;
  comment: string;
  suggestion: string;
  blocking: boolean;
  status: "open" | "addressed" | "dismissed";
  response: string;
}

export interface UserQuestion {
  id: string;
  question: string;
  default_assumption: string;
  answer: string;
  status: "open" | "answered" | "withdrawn";
  asked_by: string;
  created_at: string;
  answered_at: string;
}

export interface Board {
  questions: BoardQuestion[];
  claims: Claim[];
  reviews: Review[];
  user_questions: UserQuestion[];
  plan: string;
  round: number;
}

export interface TaskRow {
  id: string;
  status: string;
  error: string | null;
  refs: number[];
  task: { id: string; question: string; guidance: string; question_ids: string[]; claim_ids: string[]; follow_up_of: string };
  result: {
    answer: string;
    confidence: Level;
    leads: { lead: string; why: string }[];
    open_issues: string[];
    queries_tried: string[];
  } | null;
  updated_at?: string;
}

// ------------------------------------------------------------------ library
export interface Source {
  id: string;
  url: string;
  final_url: string;
  title: string;
  site: string;
  published: string | null;
  fetched_at: string;
  method: string;
  tier: string;
  chars: number;
  author: string;
  pages: number;
  links: number;
  added_by: string;
  flags: string;             // guardrail findings, e.g. "injection: override x1"
  ref: number | null;
}

export interface Excerpt {
  text: string;
  kind: "quote" | "summary";
  start: number | null;
  end: number | null;
  page: number | null;
  note: string;
  added_by: string;
}

export interface Reference {
  n: number;
  source_id: string;
  excerpts: Excerpt[];
  assessments: { text: string; reliability: string; primary: boolean | null; by: string; task_id: string }[];
  source: Source | null;
  apa: string;
  reliability: string;
}

export interface Figure {
  id: string;
  kind: string;
  title: string;
  caption: string;
  alt_text: string;
  refs: number[];
  asset_id: string;
  path: string;
  width: number;
  height: number;
  status: "draft" | "selected" | "rejected";
  order: number;
  section: string;
  review: string;
  report_version: number;
  origin: string;
  created_by: string;
}

export interface ReportVersion {
  version: number;
  status: string;
  created_at: string;
  title: string;
  overall_risk: OverallRisk;
  files: Record<string, string>;
  layout_review: { page: number; verdict: string; notes: string }[];
  annotations: number;
}

export type AnnotationKind = "factual_error" | "wording" | "missing" | "remove" | "figure" | "question" | "other";

export interface Annotation {
  id: string;
  case_id: string;
  report_version: number;
  block: string;
  section: string;
  quote: string;
  prefix: string;
  suffix: string;
  kind: AnnotationKind;
  comment: string;
  status: "open" | "submitted" | "resolved" | "orphaned";
  submitted_in: number | null;
  created_at: string;
  updated_at: string;
}

export interface DiffResult {
  a: number;
  b: number;
  stats: Record<"same" | "changed" | "added" | "removed", number>;
  blocks: {
    block: string;
    section: string;
    status: "same" | "changed" | "added" | "removed";
    segments: { op: "eq" | "ins" | "del"; text: string }[];
  }[];
}

export interface SettingField {
  path: string;
  label: string;
  help: string;
  type: "enum" | "multi" | "list" | "bool" | "int" | "float" | "string";
  options?: string[];
  nullable?: boolean;
  value: any;
  overridden: boolean;
}

export interface SettingsView {
  groups: { name: string; fields: SettingField[] }[];
  secrets: { llm_api_key: boolean; vision_api_key: boolean };
  overrides_file: string;
}

export interface SystemCheck {
  llm: { api: string; model: string; base_url: string; api_key: boolean; structured_output: string;
         probe?: { ok: boolean; answer: string } };
  vision: { mode: string; model: string; effective: string; probe?: { ok: boolean; answer: string } };
  tools: { graphviz: boolean; pdf: boolean; pdf_detail: string; icons: boolean; sandbox: string };
  running_cases: string[];
}

export interface Usage {
  total_tokens: number;
  by_agent: { agent: string; runs: number; requests: number; input_tokens: number; output_tokens: number;
              total_tokens: number; duration_ms: number; failures: number }[];
  by_model: { agent: string; model: string }[];
}

// ------------------------------------------------------------------ memory
export const MEMORY_ROLES = ["clarify", "supervisor", "researcher", "reviewer", "synthesizer", "editor", "illustrator",
                             "copilot"] as const;
export type MemoryRole = (typeof MEMORY_ROLES)[number];

export interface LessonEvidence { case_id: string; by: string; note: string; quote: string; at: string }

export interface LessonProposal {
  action: "promote" | "update" | "retire";
  text: string;
  when: string;
  roles: string[];
  kind: string;
  reason: string;
  created_at: string;
}

export interface Lesson {
  id: string;
  kind: "preference" | "lesson";
  scope: "case" | "global";
  case_id: string | null;
  roles: string[];
  text: string;
  when: string;
  why: string;
  example_before: string;    // worked example (few-shot) shown to the agents
  example_after: string;
  origin: "user" | "inferred";
  status: "proposed" | "active" | "rejected" | "retired";
  evidence: LessonEvidence[];
  proposal: LessonProposal | null;
  uses: number;
  last_used: string;
  created_at: string;
  updated_at: string;
  cases: string[];
  history?: { ts: string; actor: string; action: string; data: unknown }[];
}

export interface LessonNote {
  id: number;
  case_id: string;
  by: string;
  kind: "preference" | "lesson";
  text: string;
  why: string;
  roles: string[];
  applies_to: "this_case" | "any_case";
  user_quote: string;
  status: "pending" | "done" | "failed";
  outcome: string;
  lesson_id: string;
  created_at: string;
}
