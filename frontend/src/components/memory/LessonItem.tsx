import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, Globe2, History, Pencil, RotateCcw, Trash2, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { MEMORY_ROLES, type Lesson } from "@/lib/types";
import { cn, fmtDate } from "@/lib/utils";
import { Badge, Button, ErrorNote, Input, Select, Textarea } from "../ui";

export const ROLE_LABEL: Record<string, string> = {
  clarify: "clarify", supervisor: "supervisor", researcher: "research", reviewer: "reviewer",
  synthesizer: "writer", editor: "editor", illustrator: "illustrator", copilot: "assistant",
};

export function useCaseTitles(): Record<string, string> {
  const cases = useQuery({ queryKey: ["cases", false], queryFn: () => api.cases(false) });
  return Object.fromEntries((cases.data ?? []).map((c) => [c.id, c.title]));
}

export function scopeLabel(l: Lesson, caseId: string | null, titles: Record<string, string>): string {
  if (l.scope === "global") return "All investigations";
  if (l.case_id === caseId) return "This case only";
  return `Case: ${titles[l.case_id ?? ""] ?? l.case_id}`;
}

/** What the pending proposal asks the user to decide, in plain words. */
export function proposalText(l: Lesson): string {
  const p = l.proposal;
  if (!p) return l.status === "proposed" ? "Waiting for your approval before the agents use it." : "";
  if (p.action === "promote") return "Proposed: use it in all investigations, not only this case.";
  if (p.action === "retire") return `Proposed: retire it${p.reason ? ` (${p.reason})` : ""}.`;
  return "Proposed change:";
}

export function RoleChips({ roles }: { roles: string[] }) {
  return <>{roles.map((r) => (
    <span key={r} className="rounded bg-line-2 px-1 text-[10.5px] text-ink-2">{ROLE_LABEL[r] ?? r}</span>
  ))}</>;
}

function useInvalidate() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["memory"] });
    qc.invalidateQueries({ queryKey: ["cases"] });
    qc.invalidateQueries({ queryKey: ["case"] });
  };
}

export function ProposalBox({ l }: { l: Lesson }) {
  const invalidate = useInvalidate();
  const decide = useMutation({ mutationFn: (approve: boolean) => api.decideLesson(l.id, approve), onSuccess: invalidate });
  const p = l.proposal;
  if (!p && l.status !== "proposed") return null;
  return (
    <div className="mt-1.5 rounded-md border border-[#d9c8f3] bg-[#f6f1fd] px-2.5 py-2 text-[12px]">
      <div className="text-[#5b3596]">{proposalText(l)}</div>
      {p?.action === "update" && (
        <div className="mt-1 text-ink">
          {p.text}{p.when && <span className="text-ink-3"> — when: {p.when}</span>}
          <div className="mt-0.5 flex flex-wrap gap-1"><RoleChips roles={p.roles} /></div>
        </div>
      )}
      {p?.reason && p.action !== "retire" && <div className="mt-0.5 text-ink-3">Why: {p.reason}</div>}
      <div className="mt-1.5 flex gap-1.5">
        <Button size="sm" variant="primary" loading={decide.isPending && decide.variables} onClick={() => decide.mutate(true)}>
          <Check className="size-3.5" />Approve
        </Button>
        <Button size="sm" variant="outline" loading={decide.isPending && !decide.variables} onClick={() => decide.mutate(false)}>
          <X className="size-3.5" />Reject
        </Button>
      </div>
      <ErrorNote error={decide.error} />
    </div>
  );
}

export function LessonItem({ l, caseId, titles }: { l: Lesson; caseId: string | null; titles: Record<string, string> }) {
  const [editing, setEditing] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const invalidate = useInvalidate();
  const patch = useMutation({ mutationFn: (body: Parameters<typeof api.patchLesson>[1]) => api.patchLesson(l.id, body),
                              onSuccess: () => { invalidate(); setEditing(false); } });
  const del = useMutation({ mutationFn: () => api.deleteLesson(l.id), onSuccess: invalidate });
  const inactive = l.status === "retired" || l.status === "rejected";
  const quote = l.evidence.find((e) => e.quote)?.quote;
  const homeCase = l.case_id ?? l.cases[0] ?? caseId;

  return (
    <div className={cn("rounded-lg border border-line bg-panel p-3", inactive && "opacity-60")}>
      <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="font-medium text-ink-3">{l.id}</span>
        <Badge className={l.kind === "preference" ? "bg-accent-soft text-accent" : "bg-line-2 text-ink-2"}>{l.kind}</Badge>
        <Badge className={l.scope === "global" ? "bg-good-soft text-[#08791a]" : "bg-warning-soft text-[#8a6100]"}>
          {l.scope === "global" && <Globe2 className="size-3" />}{scopeLabel(l, caseId, titles)}
        </Badge>
        <span className="text-ink-3">{l.origin === "user" ? "from you" : "learned by the agents"}</span>
        {inactive && <Badge className="bg-line-2 text-ink-2">{l.status}</Badge>}
        <span className="ml-auto text-ink-3" title={l.last_used ? `last used ${fmtDate(l.last_used)}` : "not used yet"}>
          used {l.uses}×
        </span>
      </div>

      {editing ? (
        <EditForm l={l} saving={patch.isPending} onCancel={() => setEditing(false)} onSave={(body) => patch.mutate(body)} />
      ) : (
        <>
          <div className="text-[13px] leading-snug">{l.text}</div>
          {l.when && <div className="mt-0.5 text-[12px] text-ink-2">When: {l.when}</div>}
          {l.example_after && (
            <div className="mt-1 rounded-md bg-canvas px-2 py-1.5 text-[12px]">
              <span className="text-[11px] font-medium text-ink-3">Worked example (shown to the agents)</span>
              {l.example_before && <div className="text-ink-3 line-through decoration-ink-3/40">{l.example_before}</div>}
              <div className="text-ink">{l.example_after}</div>
            </div>
          )}
          <div className="mt-1 flex flex-wrap items-center gap-1"><span className="text-[11px] text-ink-3">For</span><RoleChips roles={l.roles} /></div>
          {(l.why || quote) && (
            <div className="mt-1 text-[12px] text-ink-3">
              {l.why}{quote && <span> — you wrote: “{quote}”</span>}
            </div>
          )}
        </>
      )}
      <ProposalBox l={l} />
      <ErrorNote error={patch.error ?? del.error} />

      {!editing && (
        <div className="mt-2 flex flex-wrap items-center gap-1 text-[12px]">
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}><Pencil className="size-3.5" />Edit</Button>
          {!inactive && (l.scope === "global" ? (
            homeCase && <Button size="sm" variant="ghost" onClick={() => patch.mutate({ scope: "case", case_id: homeCase })}>
              Only for {homeCase === caseId ? "this case" : "its case"}
            </Button>
          ) : (
            <Button size="sm" variant="ghost" onClick={() => patch.mutate({ scope: "global" })}>
              <Globe2 className="size-3.5" />Use in all investigations
            </Button>
          ))}
          {l.status === "active" && <Button size="sm" variant="ghost" onClick={() => patch.mutate({ status: "retired" })}>Retire</Button>}
          {inactive && <Button size="sm" variant="ghost" onClick={() => patch.mutate({ status: "active" })}>
            <RotateCcw className="size-3.5" />Restore
          </Button>}
          <Button size="sm" variant="ghost" onClick={() => setShowHistory((v) => !v)}>
            <History className="size-3.5" />History{showHistory ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
          </Button>
          <span className="ml-auto">
            {confirmDelete ? (
              <Button size="sm" variant="danger" loading={del.isPending} onClick={() => del.mutate()}>Delete permanently</Button>
            ) : (
              <Button size="sm" variant="ghost" aria-label="Delete" onClick={() => setConfirmDelete(true)}>
                <Trash2 className="size-3.5" />
              </Button>
            )}
          </span>
        </div>
      )}
      {showHistory && <LessonHistory l={l} titles={titles} />}
    </div>
  );
}

function LessonHistory({ l, titles }: { l: Lesson; titles: Record<string, string> }) {
  const detail = useQuery({ queryKey: ["memory", "lesson", l.id, l.updated_at], queryFn: () => api.lesson(l.id) });
  return (
    <div className="mt-2 rounded-md bg-canvas px-2.5 py-2 text-[11.5px] text-ink-2">
      {l.evidence.map((e, i) => (
        <div key={i} className="mb-0.5">
          <span className="text-ink-3">{fmtDate(e.at)} · {e.by}{e.case_id ? ` · ${titles[e.case_id] ?? e.case_id}` : ""}:</span> {e.note}
          {e.quote && <span className="italic"> “{e.quote}”</span>}
        </div>
      ))}
      <div className="mt-1 border-t border-line-2 pt-1">
        {(detail.data?.history ?? []).map((h, i) => (
          <div key={i}><span className="text-ink-3">{fmtDate(h.ts)}</span> {h.actor}: {h.action}</div>
        ))}
      </div>
    </div>
  );
}

function EditForm({ l, saving, onSave, onCancel }: {
  l: Pick<Lesson, "text" | "when" | "roles" | "kind" | "example_before" | "example_after">; saving: boolean;
  onSave: (body: { text: string; when: string; roles: string[]; kind: Lesson["kind"]; example_before: string;
                   example_after: string }) => void; onCancel: () => void;
}) {
  const [text, setText] = useState(l.text);
  const [when, setWhen] = useState(l.when);
  const [roles, setRoles] = useState<string[]>(l.roles);
  const [kind, setKind] = useState<Lesson["kind"]>(l.kind);
  const [before, setBefore] = useState(l.example_before ?? "");
  const [after, setAfter] = useState(l.example_after ?? "");
  return (
    <div className="flex flex-col gap-1.5">
      <Textarea rows={2} value={text} onChange={(e) => setText(e.target.value)} />
      <Input value={when} onChange={(e) => setWhen(e.target.value)} placeholder="When it applies (empty = always)" />
      <RolePicker roles={roles} onChange={setRoles} />
      <details className="text-[12px]" open={!!(before || after)}>
        <summary className="cursor-pointer text-ink-3">Worked example (optional, shown to the agents)</summary>
        <div className="mt-1 flex flex-col gap-1">
          <Textarea rows={2} value={before} onChange={(e) => setBefore(e.target.value)} placeholder="Instead of … (before)" />
          <Textarea rows={2} value={after} onChange={(e) => setAfter(e.target.value)} placeholder="… write (after)" />
        </div>
      </details>
      <div className="flex items-center gap-1.5">
        <Select value={kind} onChange={(e) => setKind(e.target.value as Lesson["kind"])} className="h-7 w-32 text-[12px]">
          <option value="preference">preference</option><option value="lesson">lesson</option>
        </Select>
        <span className="flex-1" />
        <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
        <Button size="sm" variant="primary" loading={saving} disabled={text.trim().length < 3 || !roles.length}
                onClick={() => onSave({ text: text.trim(), when: when.trim(), roles, kind,
                                         example_before: before.trim(), example_after: after.trim() })}>Save</Button>
      </div>
    </div>
  );
}

export function RolePicker({ roles, onChange }: { roles: string[]; onChange: (r: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-1">
      {MEMORY_ROLES.map((r) => {
        const on = roles.includes(r);
        return (
          <button key={r} type="button" onClick={() => onChange(on ? roles.filter((x) => x !== r) : [...roles, r])}
                  className={cn("rounded-full border px-2 py-0.5 text-[11.5px]",
                                on ? "border-accent bg-accent-soft text-accent" : "border-line text-ink-2 hover:bg-line-2")}>
            {ROLE_LABEL[r]}
          </button>
        );
      })}
    </div>
  );
}
