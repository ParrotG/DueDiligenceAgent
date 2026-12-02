import type {
  Annotation, AnnotationKind, Board, CaseEvent, CaseScope, CaseState, CaseSummary, ChatTurn, DepthPresets, DiffResult,
  Figure,
  Lesson, LessonNote, PendingInterrupt, Reference, ReportVersion, SettingsView, Source, SystemCheck, TaskRow, Usage,
  UserQuestion,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: unknown) {
    super(message);
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: body !== undefined ? { "content-type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let detail: any = undefined;
    try { detail = (await r.json()).detail; } catch { /* not JSON */ }
    const message = typeof detail === "string" ? detail : detail?.message ?? `${r.status} ${r.statusText}`;
    throw new ApiError(r.status, message, detail);
  }
  if (r.status === 204) return undefined as T;
  const type = r.headers.get("content-type") ?? "";
  return (type.includes("json") ? r.json() : r.text()) as Promise<T>;
}

const c = (id: string) => `/api/cases/${encodeURIComponent(id)}`;

export const api = {
  cases: (archived = false) => req<CaseSummary[]>("GET", `/api/cases?archived=${archived}`),
  createCase: (request: string, auto: boolean, depth?: string, token_budget?: number) =>
    req<CaseSummary>("POST", "/api/cases", { request, auto, depth, token_budget }),
  depths: () => req<DepthPresets>("GET", "/api/depths"),
  caseState: (id: string) => req<CaseState>("GET", c(id)),
  patchCase: (id: string, body: { title?: string; archived?: boolean; auto?: boolean; depth?: string;
                                   token_budget?: number }) =>
    req<CaseSummary>("PATCH", c(id), body),
  deleteCase: (id: string) => req<void>("DELETE", c(id)),
  control: (id: string, action: "start" | "pause" | "cancel" | "retry_tasks" | "wrap_up") =>
    req<CaseState>("POST", `${c(id)}/control`, { action }),
  supervisorNote: (id: string, text: string) => req<{ ok: boolean }>("POST", `${c(id)}/supervisor_note`, { text }),
  closeTask: (id: string, taskId: string) => req<{ ok: boolean }>("POST", `${c(id)}/tasks/${taskId}/close`),
  events: (id: string, after = 0) => req<CaseEvent[]>("GET", `${c(id)}/events?after=${after}&limit=5000`),
  interrupt: (id: string) => req<PendingInterrupt | null>("GET", `${c(id)}/interrupt`),
  usage: (id: string) => req<Usage>("GET", `${c(id)}/usage`),
  scope: (id: string) => req<{ version: number; confirmed: boolean; scope: CaseScope | null; conversation: ChatTurn[] }>(
    "GET", `${c(id)}/scope`),
  board: (id: string) => req<Board>("GET", `${c(id)}/board`),
  answerUserQuestion: (id: string, qid: string, answer: string) =>
    req<UserQuestion>("POST", `${c(id)}/user_questions/${qid}`, { answer }),
  tasks: (id: string) => req<TaskRow[]>("GET", `${c(id)}/tasks`),
  sources: (id: string) => req<Source[]>("GET", `${c(id)}/sources`),
  sourceText: (id: string, sid: string) => req<string>("GET", `${c(id)}/sources/${sid}/text`),
  references: (id: string) => req<Reference[]>("GET", `${c(id)}/references`),
  reference: (id: string, n: number) => req<Reference>("GET", `${c(id)}/references/${n}`),
  figures: (id: string, version?: number) =>
    req<Figure[]>("GET", `${c(id)}/figures${version !== undefined ? `?version=${version}` : ""}`),
  reports: (id: string) => req<ReportVersion[]>("GET", `${c(id)}/reports`),
  blocks: (id: string, v: number) => req<Record<string, string>>("GET", `${c(id)}/reports/${v}/blocks`),
  republish: (id: string, v: number) => req<{ files: Record<string, string> }>("POST", `${c(id)}/reports/${v}/publish`),
  diff: (id: string, a: number, b: number) => req<DiffResult>("GET", `${c(id)}/reports/diff?a=${a}&b=${b}`),
  annotations: (id: string, version?: number) =>
    req<Annotation[]>("GET", `${c(id)}/annotations${version !== undefined ? `?version=${version}` : ""}`),
  addAnnotation: (id: string, body: { report_version: number; block: string; quote: string; prefix: string;
                                       suffix: string; kind: AnnotationKind; comment: string }) =>
    req<Annotation>("POST", `${c(id)}/annotations`, body),
  patchAnnotation: (id: string, nid: string, body: Partial<Pick<Annotation, "comment" | "kind" | "status">>) =>
    req<Annotation>("PATCH", `${c(id)}/annotations/${nid}`, body),
  deleteAnnotation: (id: string, nid: string) => req<void>("DELETE", `${c(id)}/annotations/${nid}`),
  chat: (id: string) => req<any[]>("GET", `${c(id)}/chat`),
  clearChat: (id: string) => req<void>("DELETE", `${c(id)}/chat`),
  settings: () => req<SettingsView>("GET", "/api/settings"),
  saveSettings: (changes: Record<string, unknown>, reset: string[] = []) =>
    req<SettingsView>("PUT", "/api/settings", { changes, reset }),
  check: (probe = false) => req<SystemCheck>("GET", `/api/system/check?probe=${probe}`),
  // memory (learned lessons / preferences)
  lessons: (caseId?: string) =>
    req<Lesson[]>("GET", `/api/memory${caseId ? `?case_id=${encodeURIComponent(caseId)}` : ""}`),
  lesson: (lid: string) => req<Lesson>("GET", `/api/memory/${lid}`),
  lessonsPending: (caseId: string) => req<Lesson[]>("GET", `/api/memory/pending?case_id=${encodeURIComponent(caseId)}`),
  lessonNotes: (caseId?: string) =>
    req<LessonNote[]>("GET", `/api/memory/notes${caseId ? `?case_id=${encodeURIComponent(caseId)}` : ""}`),
  addLesson: (body: { text: string; kind: string; roles: string[]; scope: string; case_id?: string | null;
                      when?: string; why?: string; example_before?: string; example_after?: string }) =>
    req<Lesson>("POST", "/api/memory", body),
  patchLesson: (lid: string, body: Partial<Pick<Lesson, "text" | "kind" | "roles" | "scope" | "case_id" | "when" |
                                                       "why" | "status" | "example_before" | "example_after">>) =>
    req<Lesson>("PATCH", `/api/memory/${lid}`, body),
  decideLesson: (lid: string, approve: boolean) => req<Lesson>("POST", `/api/memory/${lid}/decision`, { approve }),
  deleteLesson: (lid: string) => req<{ ok: boolean }>("DELETE", `/api/memory/${lid}`),
  exportLessons: () => req<unknown[]>("GET", "/api/memory/export"),
  importLessons: (items: unknown[]) => req<{ imported: number }>("POST", "/api/memory/import", items),
};

export const fileUrl = (caseId: string, rel: string, download = false) =>
  `${c(caseId)}/files/${rel}${download ? "?download=true" : ""}`;
