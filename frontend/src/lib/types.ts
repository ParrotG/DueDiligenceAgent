// Shapes returned by the DiligenceBrief API (backend/src/diligence/api).

export type Level = "high" | "medium" | "low";
export type OverallRisk = "high" | "elevated" | "moderate" | "low" | "insufficient_information";
export type InterruptKind = "confirm_brief" | "approve_plan" | "review_report";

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
  overall_risk: OverallRisk | null;
  report_version: number | null;
  report_status: string | null;
  archived: boolean;
  options: { auto?: boolean };
}

export interface StageInfo {
  key: string;
  label: string;
  state: "done" | "current" | "todo";
}

export interface TaskInfo {
  id: string;
  title: string;
  dimension: string;
  status: string;
  priority: Level;
}

export interface CaseState extends CaseSummary {
  missing?: boolean;
  case_id: string;
  stages: StageInfo[];
  counts: {
    sources: number;
    evidence: number;
    findings: number;
    findings_by_status: Record<string, number>;
    datapoints: number;
    annotations_open: number;
  };
  tasks: TaskInfo[];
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
export interface ResearchBrief {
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
  key_features: string[];
  initial_red_flags: string[];
  investigation_purpose: string;
  focus_areas: string[];
  proposed_topics: string[];
  search_terms: string[];
  is_ambiguous: boolean;
  candidates: { name: string; description: string; distinguishing_facts: string }[];
  clarifying_questions: string[];
  source_ids: string[];
}

export interface ResearchTask {
  id: string;
  title: string;
  dimension: string;
  question: string;
  rationale: string;
  seed_queries: string[];
  success_criteria: string;
  priority: Level;
}

export interface ResearchPlan {
  objective: string;
  tasks: ResearchTask[];
  out_of_scope: string[];
}

export interface TaskRow {
  id: string;
  status: string;
  error: string | null;
  task: ResearchTask;
  result: {
    answer_summary: string;
    finding_ids: string[];
    gaps: string[];
    resolved: boolean;
    coverage_score: number;
    evidence_quality: string;
    rounds: number;
  } | null;
  findings: number;
  updated_at?: string;
}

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
  added_by: string;
  evidence_count: number;
}

export interface Evidence {
  id: string;
  source_id: string;
  quote: string;
  char_start: number | null;
  char_end: number | null;
  note: string;
  task_id: string | null;
  created_by: string;
}

export interface Finding {
  id: string;
  task_id: string;
  statement: string;
  kind: "fact" | "allegation" | "assessment";
  significance: Level;
  risk_flag: boolean;
  confidence: Level;
  evidence_ids: string[];
  status: string;
  verifier_note: string;
}

export interface Datapoint {
  id: string;
  metric: string;
  value: number;
  unit: string;
  period: string;
  entity: string;
  evidence_id: string;
  note: string;
}

export interface Figure {
  id: string;
  kind: string;
  title: string;
  caption: string;
  alt_text: string;
  finding_ids: string[];
  datapoint_ids: string[];
  source_ids: string[];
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

// ------------------------------------------------------------------ learn stage
export type LearningKind = "preference" | "tactic" | "exemplar";
export type LearningStatus = "proposed" | "approved" | "rejected" | "disabled";

export interface Learning {
  id: number;
  kind: LearningKind;
  scope: string;                 // agent role or "global"
  title: string;
  content: string;               // lesson text, or JSON {input, output} for exemplars
  rationale: string;
  status: LearningStatus;
  source_case_id: string | null;
  uses: number;
  created_at: string;
  decided_at: string | null;
}

export interface LearnResult {
  proposed: number[];
  exemplar: number | null;
  screened_out: string[];
  signals: number;
}
