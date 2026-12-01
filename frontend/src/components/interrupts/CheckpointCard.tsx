import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Bot, CheckCircle2, FileCheck2, MessagesSquare, Plus, User, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { resumeCheckpoint } from "@/lib/live";
import { useUi } from "@/lib/store";
import type { CaseScope, ChatTurn, InterruptKind } from "@/lib/types";
import { cn, humanize } from "@/lib/utils";
import { Badge, Button, ErrorNote, Input, Spinner, Textarea } from "../ui";

const TITLES: Record<InterruptKind, { title: string; icon: React.ReactNode }> = {
  supply_source: { title: "Supply a readable original", icon: <AlertTriangle className="size-4" /> },
  confirm_scope: { title: "Agree on the investigation", icon: <MessagesSquare className="size-4" /> },
  review_report: { title: "Review the report", icon: <FileCheck2 className="size-4" /> },
};

export function CheckpointCard({ caseId, interruptId, kind }: { caseId: string; interruptId: number; kind: InterruptKind }) {
  const pending = useQuery({ queryKey: ["interrupt", caseId, interruptId], queryFn: () => api.interrupt(caseId) });
  const [url, setUrl] = useState("");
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
          {kind === "supply_source" && (
            <form className="space-y-2" onSubmit={(e) => {
              e.preventDefault();
              submit({ action: "supply", url: url.trim() }, "replacement source");
            }}>
              <p>{pending.data.payload.message}</p>
              {pending.data.payload.detail && <p>{pending.data.payload.detail}</p>}
              <Input type="url" required aria-label="Replacement source URL" placeholder="https://"
                     value={url} onChange={(e) => setUrl(e.target.value)} />
              <Button type="submit" disabled={!url.trim()}>Check source and continue</Button>
            </form>
          )}
          {kind === "confirm_scope" && <ScopeReview payload={pending.data.payload} onSubmit={submit} />}
          {kind === "review_report" && <ReportReview caseId={caseId} payload={pending.data.payload} onSubmit={submit} />}
        </>
      )}
      <ErrorNote error={error} />
    </div>
  );
}

type Submit = (payload: Record<string, unknown>, label: string) => void;

// ------------------------------------------------------------------ scope (clarify dialogue)
interface EditableQuestion { question: string; why: string; selected: boolean; own?: boolean }

function ScopeReview({ payload, onSubmit }: { payload: Record<string, any>; onSubmit: Submit }) {
  const scope = payload.scope as CaseScope;
  const conversation = (payload.conversation ?? []) as ChatTurn[];
  const [qs, setQs] = useState<EditableQuestion[]>(() => scope.questions.map((q) => ({ question: q.question, why: q.why, selected: true })));
  const [reply, setReply] = useState("");
  const [purpose, setPurpose] = useState(scope.purpose);
  const [notes, setNotes] = useState("");
  const update = (i: number, patch: Partial<EditableQuestion>) => setQs((xs) => xs.map((q, j) => (j === i ? { ...q, ...patch } : q)));
  const chosen = qs.filter((q) => q.selected && q.question.trim());

  return (
    <div className="flex flex-col gap-2 text-[12.5px]">
      <div className="flex max-h-64 flex-col gap-1.5 overflow-y-auto rounded-md bg-panel p-2.5 scroll-thin">
        {conversation.map((m, i) => (
          <div key={i} className={cn("flex gap-2", m.role === "user" && "flex-row-reverse")}>
            <span className={cn("mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full",
                                m.role === "user" ? "bg-accent text-white" : "bg-accent-soft text-accent")}>
              {m.role === "user" ? <User className="size-3" /> : <Bot className="size-3" />}
            </span>
            <div className={cn("max-w-[85%] rounded-lg px-2.5 py-1.5 whitespace-pre-wrap",
                               m.role === "user" ? "bg-accent-soft" : "bg-canvas")}>{m.text}</div>
          </div>
        ))}
      </div>
      <div className="flex gap-1.5">
        <Textarea rows={2} value={reply} onChange={(e) => setReply(e.target.value)} className="flex-1"
                  placeholder="Reply to the clarify agent (purpose, which entity, what matters to you…)" />
        <Button size="sm" variant="outline" disabled={!reply.trim()} className="self-end"
                onClick={() => onSubmit({ action: "reply", text: reply }, "reply")}>Reply</Button>
      </div>

      <div className="rounded-md bg-panel p-3">
        {scope.is_ambiguous && (
          <div className="mb-2 flex gap-2 rounded-md bg-warning-soft px-2.5 py-2 text-[#6d4d00]">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <div><b>Ambiguous subject.</b> Reply above if this is not the entity you mean.
              {scope.candidates.length > 0 && (
                <ul className="mt-1 list-disc pl-4">{scope.candidates.map((c, i) => <li key={i}><b>{c.name}</b>: {c.distinguishing_facts || c.description}</li>)}</ul>
              )}
            </div>
          </div>
        )}
        <div className="mb-1 flex items-center gap-2">
          <span className="text-[14px] font-semibold">{scope.subject_name || "(subject not identified yet)"}</span>
          {scope.entity_type && <Badge>{scope.entity_type}</Badge>}
        </div>
        <p className="mb-1.5 text-ink-2">{scope.summary}</p>
        <div className="text-[12px] text-ink-2">
          {[scope.jurisdiction, scope.headquarters, scope.industry].filter(Boolean).join(" · ")}
          {scope.identifiers.length > 0 && <div>{scope.identifiers.map((i) => `${i.scheme}: ${i.value}`).join(" · ")}</div>}
          {scope.related_entities.length > 0 && (
            <div>Related: {scope.related_entities.slice(0, 6).map((r) => `${r.name} (${humanize(r.relation)})`).join("; ")}</div>
          )}
        </div>
        {scope.key_signals.length > 0 && (
          <div className="mt-1.5 text-[12px]"><span className="font-medium">Signals noted (unverified):</span> {scope.key_signals.join("; ")}</div>
        )}
        <label className="mt-2 block">
          <span className="mb-0.5 block text-[11.5px] font-medium text-ink-2">Purpose</span>
          <Input value={purpose} onChange={(e) => setPurpose(e.target.value)} />
        </label>

        <div className="mt-3 mb-1 text-[11.5px] font-medium text-ink-2">Questions the investigation should answer</div>
        <div className="flex flex-col gap-1.5">
          {qs.map((q, i) => (
            <div key={i} className={cn("flex items-start gap-2 rounded-md border border-line-2 px-2 py-1.5", !q.selected && "opacity-50")}>
              <input type="checkbox" className="mt-1" checked={q.selected} aria-label={`Include question ${i + 1}`}
                     onChange={(e) => update(i, { selected: e.target.checked })} />
              <div className="min-w-0 flex-1">
                <Textarea rows={2} value={q.question} onChange={(e) => update(i, { question: e.target.value })}
                          className="min-h-0 border-transparent bg-transparent px-1 py-0.5 text-[12.5px] hover:border-line focus:border-line" />
                {q.why && <div className="px-1 text-[11.5px] text-ink-3">{q.why}</div>}
              </div>
              {q.own && <button aria-label="Remove" onClick={() => setQs((xs) => xs.filter((_, j) => j !== i))}
                                className="mt-1 text-ink-3 hover:text-critical"><X className="size-3.5" /></button>}
            </div>
          ))}
        </div>
        <Button size="sm" variant="ghost" className="mt-1"
                onClick={() => setQs((xs) => [...xs, { question: "", why: "", selected: true, own: true }])}>
          <Plus className="size-3.5" /> Add a question
        </Button>

        <label className="mt-2 block">
          <span className="mb-0.5 block text-[11.5px] font-medium text-ink-2">Notes for the investigators (optional)</span>
          <Input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="e.g. focus on 2019 onwards" />
        </label>
        <div className="mt-2.5 flex items-center justify-end gap-2">
          <span className="mr-auto text-[11.5px] text-ink-3">
            {chosen.length} question(s)
          </span>
          <Button size="sm" variant="primary" disabled={!chosen.length}
                  onClick={() => onSubmit({
                    action: "confirm", purpose, notes,
                    questions: chosen.map((q) => ({ question: q.question.trim(), why: q.why })),
                  }, "start the investigation")}>
            <CheckCircle2 className="size-3.5" /> Start investigation
          </Button>
        </div>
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
  const [mode, setMode] = useState<"revise" | "figures" | "research" | null>(null);
  const [text, setText] = useState("");
  const open = (notes.data ?? []).filter((n) => n.status === "open");
  const textNotes = open.filter((n) => n.kind !== "question" && !n.block.startsWith("fig.") && n.kind !== "figure");
  const figNotes = open.filter((n) => n.kind === "figure" || n.block.startsWith("fig."));
  const layout = (payload.layout_review ?? []) as { page: number; verdict: string; notes: string }[];
  const renderIssues = (payload.render_issues ?? []) as { block: string; problem: string }[];

  const go = () => {
    if (mode === "revise") {
      const instructions = text.trim() || (!textNotes.length && renderIssues.length ? "Fix the formatting problems listed by the render check." : text);
      onSubmit({ action: "revise", instructions, annotation_ids: textNotes.map((n) => n.id) }, "revise report");
    }
    if (mode === "figures") onSubmit({ action: "figures", feedback: text, annotation_ids: figNotes.map((n) => n.id) }, "redo figures");
    if (mode === "research") onSubmit({ action: "research", questions: text.split("\n").map((s) => s.trim()).filter(Boolean) }, "more research");
  };
  const canGo = mode === "revise" ? !!(text.trim() || textNotes.length || renderIssues.length) : mode === "figures" ? !!(text.trim() || figNotes.length) : !!text.trim();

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
      {renderIssues.length > 0 && (
        <div className="mb-2 rounded-md bg-warning-soft px-2.5 py-1.5 text-[12px] text-[#6d4d00]">
          <div className="font-medium">Render check: {renderIssues.length} formatting problem(s) left</div>
          <ul className="mt-0.5 list-disc pl-4">
            {renderIssues.slice(0, 5).map((r, i) => <li key={i}><span className="font-mono">{r.block}</span>: {r.problem}</li>)}
          </ul>
          <div className="mt-0.5">“Request revision” sends them to the editor.</div>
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
            <Button size="sm" variant="outline" className="col-span-2 justify-center" onClick={() => setMode("research")}>More research</Button>
          </div>
        </div>
      ) : (
        <div>
          <div className="mb-1 text-[12px] text-ink-2">
            {mode === "revise" && <>The editor receives the {textNotes.length} open annotation(s) with their anchors, plus optional
              general instructions. Local changes are applied directly (figures kept); report-wide changes go to a full rewrite.</>}
            {mode === "figures" && <>The illustrator receives the {figNotes.length} figure annotation(s) plus optional feedback.</>}
            {mode === "research" && <>One question per line. They go on the investigation board; the supervisor researches them and the report is rewritten.</>}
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
