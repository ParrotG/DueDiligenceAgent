import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ChevronRight, ClipboardCheck, FileCheck2, Plus, Trash2, X } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import { resumeCheckpoint } from "@/lib/live";
import { useUi } from "@/lib/store";
import type { InterruptKind, ResearchBrief, ResearchTask } from "@/lib/types";
import { cn, humanize, SEVERITY } from "@/lib/utils";
import { Badge, Button, ErrorNote, Input, Select, Spinner, Textarea } from "../ui";

const TITLES: Record<InterruptKind, { title: string; icon: React.ReactNode }> = {
  confirm_brief: { title: "Confirm the research brief", icon: <ClipboardCheck className="size-4" /> },
  approve_plan: { title: "Approve the research plan", icon: <ClipboardCheck className="size-4" /> },
  review_report: { title: "Review the report", icon: <FileCheck2 className="size-4" /> },
};

export function CheckpointCard({ caseId, interruptId, kind }: { caseId: string; interruptId: number; kind: InterruptKind }) {
  const pending = useQuery({ queryKey: ["interrupt", caseId, interruptId], queryFn: () => api.interrupt(caseId) });
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const qc = useQueryClient();

  const submit = (payload: Record<string, unknown>, label: string) => {
    setError(null);
    setSent(label);
    resumeCheckpoint(caseId, interruptId, payload)
      .catch((e) => { setError(e); setSent(null); })
      .finally(() => qc.invalidateQueries({ queryKey: ["annotations", caseId] }));
  };

  const t = TITLES[kind];
  return (
    <div className="bg-warning-soft/40 p-3">
      <div className="mb-2 flex items-center gap-2 text-[13.5px] font-semibold text-[#6d4d00]">
        {t.icon}{t.title}
        <Badge className="ml-auto bg-warning-soft text-[#8a6100]">checkpoint</Badge>
      </div>
      {pending.isLoading && <Spinner />}
      {sent ? (
        <div className="flex items-center gap-2 rounded-md bg-panel px-3 py-2 text-[12.5px]">
          <Spinner /> Submitted “{sent}”. The workflow continues — follow it in Activity.
        </div>
      ) : pending.data && (
        <>
          {kind === "confirm_brief" && <BriefReview payload={pending.data.payload} onSubmit={submit} />}
          {kind === "approve_plan" && <PlanReview payload={pending.data.payload} onSubmit={submit} />}
          {kind === "review_report" && <ReportReview caseId={caseId} payload={pending.data.payload} onSubmit={submit} />}
        </>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

type Submit = (payload: Record<string, unknown>, label: string) => void;

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="mb-2 block">
      <span className="mb-0.5 block text-[11.5px] font-medium text-ink-2">{label}</span>
      {children}
    </label>
  );
}

// ------------------------------------------------------------------ brief
function BriefReview({ payload, onSubmit }: { payload: Record<string, any>; onSubmit: Submit }) {
  const original = payload.brief as ResearchBrief;
  const [b, setB] = useState<ResearchBrief>(() => structuredClone(original));
  const [notes, setNotes] = useState("");
  const [edit, setEdit] = useState(false);
  const edited = useMemo(() => JSON.stringify(b) !== JSON.stringify(original), [b, original]);
  const set = <K extends keyof ResearchBrief>(k: K, v: ResearchBrief[K]) => setB((x) => ({ ...x, [k]: v }));

  return (
    <div className="rounded-md bg-panel p-3 text-[12.5px]">
      {b.is_ambiguous && (
        <div className="mb-2 flex gap-2 rounded-md bg-warning-soft px-2.5 py-2 text-[#6d4d00]">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <div>
            <b>Ambiguous subject.</b> Make sure the brief describes the right entity.
            {b.candidates.length > 0 && (
              <ul className="mt-1 list-disc pl-4">{b.candidates.map((c, i) => <li key={i}><b>{c.name}</b>: {c.distinguishing_facts || c.description}</li>)}</ul>
            )}
            {b.clarifying_questions.length > 0 && <div className="mt-1">Questions: {b.clarifying_questions.join(" ")}</div>}
          </div>
        </div>
      )}
      <div className="mb-1 flex items-center gap-2">
        <span className="text-[14px] font-semibold">{b.subject_name}</span>
        <Badge>{b.entity_type}</Badge>
        <button onClick={() => setEdit(!edit)} className="ml-auto text-[12px] text-accent-2 hover:underline">{edit ? "Done editing" : "Edit"}</button>
      </div>
      {!edit ? (
        <>
          <p className="mb-2 text-ink-2">{b.summary}</p>
          <div className="text-[12px] text-ink-2">
            {[b.jurisdiction, b.headquarters, b.industry].filter(Boolean).join(" · ")}
            {b.identifiers.length > 0 && <div>{b.identifiers.map((i) => `${i.scheme}: ${i.value}`).join(" · ")}</div>}
            {b.aliases.length > 0 && <div>Aliases: {b.aliases.map((a) => a.name).join(", ")}</div>}
          </div>
          {b.related_entities.length > 0 && (
            <div className="mt-2">
              <div className="text-[11.5px] font-medium text-ink-2">Related entities in scope</div>
              <ul className="mt-0.5">{b.related_entities.map((r, i) => <li key={i}>• {r.name} <span className="text-ink-3">({humanize(r.relation)})</span></li>)}</ul>
            </div>
          )}
          {b.focus_areas.length > 0 && <div className="mt-2"><span className="font-medium">Focus:</span> {b.focus_areas.join("; ")}</div>}
        </>
      ) : (
        <div className="mt-2">
          <Field label="Legal name"><Input value={b.subject_name} onChange={(e) => set("subject_name", e.target.value)} /></Field>
          <Field label="Summary"><Textarea rows={3} value={b.summary} onChange={(e) => set("summary", e.target.value)} /></Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Jurisdiction"><Input value={b.jurisdiction} onChange={(e) => set("jurisdiction", e.target.value)} /></Field>
            <Field label="Website"><Input value={b.website} onChange={(e) => set("website", e.target.value)} /></Field>
          </div>
          <Field label="Aliases (comma separated)">
            <Input value={b.aliases.map((a) => a.name).join(", ")}
                   onChange={(e) => set("aliases", e.target.value.split(",").map((s) => s.trim()).filter(Boolean)
                     .map((name) => b.aliases.find((a) => a.name === name) ?? { name, kind: "other", note: "added by reviewer" }))} />
          </Field>
          <Field label="Related entities (remove those out of scope)">
            <div className="flex flex-col gap-1">
              {b.related_entities.map((r, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <span className="flex-1">{r.name} <span className="text-ink-3">({humanize(r.relation)})</span></span>
                  <button aria-label="Remove" onClick={() => set("related_entities", b.related_entities.filter((_, j) => j !== i))}
                          className="text-ink-3 hover:text-critical"><X className="size-3.5" /></button>
                </div>
              ))}
            </div>
          </Field>
          <Field label="Focus areas (one per line)">
            <Textarea rows={2} value={b.focus_areas.join("\n")} onChange={(e) => set("focus_areas", e.target.value.split("\n").map((s) => s.trim()).filter(Boolean))} />
          </Field>
          <Field label="Search terms (comma separated)">
            <Input value={b.search_terms.join(", ")} onChange={(e) => set("search_terms", e.target.value.split(",").map((s) => s.trim()).filter(Boolean))} />
          </Field>
        </div>
      )}
      <Textarea rows={2} className="mt-2" value={notes} onChange={(e) => setNotes(e.target.value)}
                placeholder="Notes for the planner, or what the brief got wrong (for “Revise”)" />
      <div className="mt-2 flex flex-wrap justify-end gap-2">
        <Button size="sm" variant="outline" disabled={!notes.trim()} onClick={() => onSubmit({ action: "revise", feedback: notes }, "revise brief")}>
          Revise brief
        </Button>
        <Button size="sm" variant="primary" onClick={() => onSubmit({ action: "confirm", notes, ...(edited ? { brief: b } : {}) },
                                                                     edited ? "confirm edited brief" : "confirm brief")}>
          <CheckCircle2 className="size-3.5" /> {edited ? "Confirm edited brief" : "Confirm"}
        </Button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ plan
function PlanReview({ payload, onSubmit }: { payload: Record<string, any>; onSubmit: Submit }) {
  const original = payload.plan.tasks as ResearchTask[];
  const [tasks, setTasks] = useState<ResearchTask[]>(() => structuredClone(original));
  const [dropped, setDropped] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const edited = JSON.stringify(tasks) !== JSON.stringify(original);
  const update = (id: string, patch: Partial<ResearchTask>) => setTasks((ts) => ts.map((t) => (t.id === id ? { ...t, ...patch } : t)));
  const addTask = () => {
    const n = Math.max(0, ...tasks.map((t) => parseInt(t.id.replace(/\D/g, ""), 10) || 0)) + 1;
    const t: ResearchTask = { id: `T${n}`, title: "New task", dimension: "other", question: "", rationale: "Added by the reviewer",
                              seed_queries: [], success_criteria: "", priority: "medium" };
    setTasks((ts) => [...ts, t]);
    setOpen(t.id);
  };
  const keep = tasks.filter((t) => !dropped.has(t.id));
  const invalid = keep.some((t) => !t.question.trim() || !t.title.trim());

  return (
    <div className="rounded-md bg-panel p-3 text-[12.5px]">
      <p className="mb-2 text-ink-2">{payload.plan.objective}</p>
      <div className="flex flex-col divide-y divide-line-2 rounded-md border border-line-2">
        {tasks.map((t) => (
          <div key={t.id} className={cn(dropped.has(t.id) && "opacity-45")}>
            <div className="flex items-center gap-2 px-2 py-1.5">
              <input type="checkbox" checked={!dropped.has(t.id)} aria-label={`Keep ${t.id}`}
                     onChange={(e) => setDropped((d) => { const n = new Set(d); e.target.checked ? n.delete(t.id) : n.add(t.id); return n; })} />
              <button onClick={() => setOpen(open === t.id ? null : t.id)} className="flex min-w-0 flex-1 items-center gap-1.5 text-left">
                <ChevronRight className={cn("size-3 shrink-0 text-ink-3 transition-transform", open === t.id && "rotate-90")} />
                <span className="text-ink-3">{t.id}</span>
                <span className="truncate font-medium">{t.title}</span>
              </button>
              <Badge className={SEVERITY[t.priority]?.cls}>{t.priority}</Badge>
            </div>
            {open === t.id && (
              <div className="px-3 pb-2">
                <Field label="Title"><Input value={t.title} onChange={(e) => update(t.id, { title: e.target.value })} /></Field>
                <Field label="Question for the researcher">
                  <Textarea rows={3} value={t.question} onChange={(e) => update(t.id, { question: e.target.value })} />
                </Field>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Dimension"><Input value={t.dimension} onChange={(e) => update(t.id, { dimension: e.target.value })} /></Field>
                  <Field label="Priority">
                    <Select value={t.priority} onChange={(e) => update(t.id, { priority: e.target.value as ResearchTask["priority"] })} className="w-full">
                      {["high", "medium", "low"].map((p) => <option key={p}>{p}</option>)}
                    </Select>
                  </Field>
                </div>
                <Field label="Seed queries (one per line)">
                  <Textarea rows={2} value={t.seed_queries.join("\n")}
                            onChange={(e) => update(t.id, { seed_queries: e.target.value.split("\n").map((s) => s.trim()).filter(Boolean) })} />
                </Field>
                {original.every((o) => o.id !== t.id) && (
                  <Button size="sm" variant="ghost" className="text-critical" onClick={() => setTasks((ts) => ts.filter((x) => x.id !== t.id))}>
                    <Trash2 className="size-3.5" /> Remove task
                  </Button>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
      <Button size="sm" variant="ghost" className="mt-1" onClick={addTask}><Plus className="size-3.5" /> Add task</Button>
      <Textarea rows={2} className="mt-2" value={feedback} onChange={(e) => setFeedback(e.target.value)}
                placeholder="Feedback for re-planning (for “Revise”)" />
      <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
        <span className="mr-auto text-[11.5px] text-ink-3">{keep.length} task(s) will run{edited ? " · edited" : ""}</span>
        <Button size="sm" variant="outline" disabled={!feedback.trim()} onClick={() => onSubmit({ action: "revise", feedback }, "revise plan")}>Revise plan</Button>
        <Button size="sm" variant="primary" disabled={!keep.length || invalid}
                onClick={() => onSubmit({ action: "approve", drop_tasks: [...dropped], ...(edited ? { tasks } : {}) }, "approve plan")}>
          <CheckCircle2 className="size-3.5" /> Approve &amp; research
        </Button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ report
function ReportReview({ caseId, payload, onSubmit }: { caseId: string; payload: Record<string, any>; onSubmit: Submit }) {
  const version = payload.version as number;
  const notes = useQuery({ queryKey: ["annotations", caseId, version], queryFn: () => api.annotations(caseId, version) });
  const setTab = useUi((s) => s.setTab);
  const setReportVersion = useUi((s) => s.setReportVersion);
  const [mode, setMode] = useState<"revise" | "figures" | "research" | "rebrief" | null>(null);
  const [text, setText] = useState("");
  const open = (notes.data ?? []).filter((n) => n.status === "open");
  const textNotes = open.filter((n) => n.kind !== "question" && !n.block.startsWith("fig.") && n.kind !== "figure");
  const figNotes = open.filter((n) => n.kind === "figure" || n.block.startsWith("fig."));
  const layout = (payload.layout_review ?? []) as { page: number; verdict: string; notes: string }[];

  const go = () => {
    if (mode === "revise") onSubmit({ action: "revise", instructions: text, annotation_ids: textNotes.map((n) => n.id) }, "revise report");
    if (mode === "figures") onSubmit({ action: "figures", feedback: text, annotation_ids: figNotes.map((n) => n.id) }, "redo figures");
    if (mode === "research") onSubmit({ action: "research", questions: text.split("\n").map((s) => s.trim()).filter(Boolean) }, "more research");
    if (mode === "rebrief") onSubmit({ action: "rebrief", feedback: text }, "back to brief");
  };
  const canGo = mode === "revise" ? !!(text.trim() || textNotes.length) : mode === "figures" ? !!(text.trim() || figNotes.length) : !!text.trim();

  return (
    <div className="rounded-md bg-panel p-3 text-[12.5px]">
      <div className="mb-2 flex items-center gap-2">
        <span className="font-medium">Report v{version}</span>
        <Badge>{payload.figures?.length ?? 0} figures</Badge>
        <button className="ml-auto text-[12px] text-accent-2 hover:underline" onClick={() => { setReportVersion(caseId, version); setTab("report"); }}>
          Open review →
        </button>
      </div>
      <div className="mb-2 grid grid-cols-2 gap-2">
        <div className="rounded-md bg-canvas px-2.5 py-1.5"><div className="text-[18px] font-semibold tabular-nums">{textNotes.length}</div>
          <div className="text-[11.5px] text-ink-3">text annotations</div></div>
        <div className="rounded-md bg-canvas px-2.5 py-1.5"><div className="text-[18px] font-semibold tabular-nums">{figNotes.length}</div>
          <div className="text-[11.5px] text-ink-3">figure annotations</div></div>
      </div>
      {layout.some((l) => l.verdict !== "pass") && (
        <div className="mb-2 rounded-md bg-warning-soft px-2.5 py-1.5 text-[12px] text-[#6d4d00]">
          Layout check flagged page(s) {layout.filter((l) => l.verdict !== "pass").map((l) => l.page).join(", ")}.
        </div>
      )}
      {!mode ? (
        <div className="flex flex-col gap-1.5">
          <Button variant="primary" size="sm" className="justify-center" onClick={() => onSubmit({ action: "accept" }, "accept")}>
            <CheckCircle2 className="size-3.5" /> Accept report
          </Button>
          <div className="grid grid-cols-2 gap-1.5">
            <Button size="sm" variant="outline" className="justify-center" onClick={() => setMode("revise")}>Request revision</Button>
            <Button size="sm" variant="outline" className="justify-center" onClick={() => setMode("figures")}>Redo figures</Button>
            <Button size="sm" variant="outline" className="justify-center" onClick={() => setMode("research")}>More research</Button>
            <Button size="sm" variant="ghost" className="justify-center" onClick={() => setMode("rebrief")}>Back to brief</Button>
          </div>
        </div>
      ) : (
        <div>
          <div className="mb-1 text-[12px] text-ink-2">
            {mode === "revise" && <>The editor receives the {textNotes.length} open annotation(s) with their anchors, plus optional
              general instructions. Local changes are applied directly (figures kept); report-wide changes go to a full rewrite.</>}
            {mode === "figures" && <>The illustrator receives the {figNotes.length} figure annotation(s) plus optional feedback.</>}
            {mode === "research" && <>One research question per line. New tasks are planned, researched and integrated into a new version.</>}
            {mode === "rebrief" && <>Returns to scoping: research is redone. Use when the wrong entity or scope was investigated.</>}
          </div>
          <Textarea autoFocus rows={3} value={text} onChange={(e) => setText(e.target.value)}
                    placeholder={mode === "research" ? "e.g. Who were the largest unsecured creditors?" : "Optional general instructions"} />
          <div className="mt-2 flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => { setMode(null); setText(""); }}>Back</Button>
            <Button size="sm" variant="primary" disabled={!canGo} onClick={go}>Submit</Button>
          </div>
        </div>
      )}
    </div>
  );
}
