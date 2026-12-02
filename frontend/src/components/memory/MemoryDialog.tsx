import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, Download, Plus, Search, Upload } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import type { Lesson } from "@/lib/types";
import { cn, fmtDate } from "@/lib/utils";
import { Badge, Button, Dialog, Empty, ErrorNote, Input, Segmented, Select, Spinner, Textarea } from "../ui";
import { LessonItem, ROLE_LABEL, RolePicker, RoleChips, useCaseTitles } from "./LessonItem";

type View = "lessons" | "nominations";
type StatusFilter = "active" | "waiting" | "inactive" | "all";

/** Everything the agents learned (and what you told them), with your controls over it. */
export function MemoryDialog() {
  const open = useUi((s) => s.memoryOpen);
  const setOpen = useUi((s) => s.setMemoryOpen);
  const caseId = useUi((s) => s.caseId);
  const [view, setView] = useState<View>("lessons");
  const [scope, setScope] = useState<"all" | "global" | "case">("all");
  const [role, setRole] = useState("");
  const [status, setStatus] = useState<StatusFilter>("active");
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  const titles = useCaseTitles();
  const lessons = useQuery({ queryKey: ["memory", "all"], queryFn: () => api.lessons(), enabled: open,
                             refetchInterval: open ? 8000 : false });
  const notes = useQuery({ queryKey: ["memory", "notes", caseId ?? "all"], queryFn: () => api.lessonNotes(caseId ?? undefined),
                           enabled: open && view === "nominations", refetchInterval: open ? 8000 : false });

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (lessons.data ?? []).filter((l) => {
      if (scope === "global" && l.scope !== "global") return false;
      if (scope === "case" && !(l.scope === "case" && l.case_id === caseId)) return false;
      if (role && !l.roles.includes(role)) return false;
      const waiting = l.status === "proposed" || !!l.proposal;
      if (status === "active" && l.status !== "active") return false;
      if (status === "waiting" && !waiting) return false;
      if (status === "inactive" && !(l.status === "retired" || l.status === "rejected")) return false;
      return !q || `${l.text} ${l.when} ${l.why}`.toLowerCase().includes(q);
    }).sort((a, b) => Number(!!b.proposal || b.status === "proposed") - Number(!!a.proposal || a.status === "proposed"));
  }, [lessons.data, scope, role, status, query, caseId]);
  const waitingCount = (lessons.data ?? []).filter((l) => l.status === "proposed" || l.proposal).length;

  return (
    <Dialog open={open} onOpenChange={setOpen} className="w-[min(900px,96vw)]"
            title={<span className="flex items-center gap-2"><Brain className="size-4 text-[#6b3fb3]" />Memory</span>}
            description="What the agents learned from earlier work and from your feedback. Each agent reads the lessons for its role at the start of every run. Lessons for all investigations that the agents inferred only apply after you approve them.">
      <div className="flex min-h-[480px] flex-col">
        <div className="flex flex-wrap items-center gap-2 border-b border-line-2 px-4 py-2.5">
          <Segmented value={view} onChange={setView} options={[
            { value: "lessons", label: "Lessons", count: lessons.data?.length },
            { value: "nominations", label: caseId ? "Noted in this case" : "Noted by agents" },
          ]} />
          {view === "lessons" && <>
            <Select value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)} className="h-7 w-auto text-[12px]">
              <option value="active">In use</option>
              <option value="waiting">Waiting for you ({waitingCount})</option>
              <option value="inactive">Retired / rejected</option>
              <option value="all">All</option>
            </Select>
            <Select value={scope} onChange={(e) => setScope(e.target.value as typeof scope)} className="h-7 w-auto text-[12px]">
              <option value="all">Any scope</option>
              <option value="global">All investigations</option>
              {caseId && <option value="case">This case only</option>}
            </Select>
            <Select value={role} onChange={(e) => setRole(e.target.value)} className="h-7 w-auto text-[12px]">
              <option value="">Any role</option>
              {Object.entries(ROLE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </Select>
            <div className="relative min-w-36 flex-1">
              <Search className="pointer-events-none absolute top-2 left-2 size-3.5 text-ink-3" />
              <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search" className="h-7 pl-7 text-[12px]" />
            </div>
            <Button size="sm" variant="primary" onClick={() => setAdding((v) => !v)}><Plus className="size-3.5" />Add</Button>
            <TransferButtons />
          </>}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto bg-canvas p-4 scroll-thin">
          {view === "lessons" ? (
            <div className="flex flex-col gap-2">
              {adding && <AddForm caseId={caseId} onDone={() => setAdding(false)} />}
              {lessons.isLoading && <Spinner />}
              <ErrorNote error={lessons.error} />
              {lessons.data && !rows.length && (
                <Empty icon={<Brain className="size-6" />} title="Nothing here yet">
                  The agents note lessons while they work (for example when you ask for a change in a revision); the
                  curator files them here. You can also add your own.
                </Empty>
              )}
              {rows.map((l) => <LessonItem key={l.id} l={l} caseId={caseId} titles={titles} />)}
            </div>
          ) : (
            <NotesList notes={notes.data} loading={notes.isLoading} error={notes.error} />
          )}
        </div>
      </div>
    </Dialog>
  );
}

function NotesList({ notes, loading, error }: { notes?: import("@/lib/types").LessonNote[]; loading: boolean; error: unknown }) {
  if (loading) return <Spinner />;
  if (error) return <ErrorNote error={error} />;
  if (!notes?.length) {
    return <Empty icon={<Brain className="size-6" />} title="No nominations yet">
      Agents call note_lesson when they notice something worth keeping; the memory curator reviews each one.
    </Empty>;
  }
  return (
    <div className="flex flex-col gap-1.5">
      {[...notes].reverse().map((n) => (
        <div key={n.id} className="rounded-md border border-line bg-panel px-3 py-2 text-[12.5px]">
          <div className="mb-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-ink-3">
            <span>#{n.id}</span><span className="font-medium text-ink-2">{n.by}</span>
            <Badge className="bg-line-2 text-ink-2">{n.kind}</Badge>
            <span>{n.applies_to === "any_case" ? "suggested for all investigations" : "for this case"}</span>
            <RoleChips roles={n.roles} />
            <span className="ml-auto">{fmtDate(n.created_at)}</span>
          </div>
          <div>{n.text}</div>
          {n.why && <div className="text-[12px] text-ink-3">{n.why}</div>}
          <div className={cn("mt-1 text-[12px]", n.status === "failed" ? "text-critical" : n.status === "pending" ? "text-ink-3" : "text-[#6b3fb3]")}>
            {n.status === "pending" ? "Waiting for the curator…" : `Curator: ${n.outcome}`}
          </div>
        </div>
      ))}
    </div>
  );
}

function AddForm({ caseId, onDone }: { caseId: string | null; onDone: () => void }) {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [when, setWhen] = useState("");
  const [roles, setRoles] = useState<string[]>([]);
  const [kind, setKind] = useState<Lesson["kind"]>("preference");
  const [scope, setScope] = useState<"global" | "case">("global");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const add = useMutation({
    mutationFn: () => api.addLesson({ text: text.trim(), when: when.trim(), roles, kind, scope,
                                      case_id: scope === "case" ? caseId : null,
                                      example_before: before.trim(), example_after: after.trim() }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["memory"] }); onDone(); },
  });
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-accent/40 bg-panel p-3">
      <div className="text-[12.5px] font-medium">Tell the agents something to remember</div>
      <Textarea rows={2} value={text} onChange={(e) => setText(e.target.value)}
                placeholder="One instruction, e.g. “Put financial figures over several years in a table.”" />
      <Input value={when} onChange={(e) => setWhen(e.target.value)} placeholder="When it applies (empty = always)" />
      <div className="text-[11.5px] text-ink-3">Which agents should follow it?</div>
      <RolePicker roles={roles} onChange={setRoles} />
      <details className="text-[12px]">
        <summary className="cursor-pointer text-ink-3">Add a worked example (optional): the agents see it as an example</summary>
        <div className="mt-1 flex flex-col gap-1">
          <Textarea rows={2} value={before} onChange={(e) => setBefore(e.target.value)} placeholder="Instead of … (before)" />
          <Textarea rows={2} value={after} onChange={(e) => setAfter(e.target.value)} placeholder="… write (after)" />
        </div>
      </details>
      <div className="flex items-center gap-1.5">
        <Select value={kind} onChange={(e) => setKind(e.target.value as Lesson["kind"])} className="h-7 w-32 text-[12px]">
          <option value="preference">preference</option><option value="lesson">lesson</option>
        </Select>
        <Select value={scope} onChange={(e) => setScope(e.target.value as "global" | "case")} className="h-7 w-auto text-[12px]">
          <option value="global">All investigations</option>
          {caseId && <option value="case">This case only</option>}
        </Select>
        <span className="flex-1" />
        <Button size="sm" variant="ghost" onClick={onDone}>Cancel</Button>
        <Button size="sm" variant="primary" loading={add.isPending} disabled={text.trim().length < 3 || !roles.length}
                onClick={() => add.mutate()}>Add</Button>
      </div>
      <ErrorNote error={add.error} />
    </div>
  );
}

function TransferButtons() {
  const qc = useQueryClient();
  const file = useRef<HTMLInputElement>(null);
  const exp = useMutation({
    mutationFn: api.exportLessons,
    onSuccess: (items) => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(items, null, 2)], { type: "application/json" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: "diligencebrief_memory.json" });
      a.click();
      URL.revokeObjectURL(url);
    },
  });
  const imp = useMutation({
    mutationFn: async (f: File) => api.importLessons(JSON.parse(await f.text())),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["memory"] }),
  });
  return (
    <>
      <Button size="sm" variant="ghost" title="Export as JSON" onClick={() => exp.mutate()}><Download className="size-3.5" /></Button>
      <Button size="sm" variant="ghost" title="Import JSON" loading={imp.isPending} onClick={() => file.current?.click()}>
        <Upload className="size-3.5" />
      </Button>
      <input ref={file} type="file" accept="application/json" className="hidden"
             onChange={(e) => { const f = e.target.files?.[0]; if (f) imp.mutate(f); e.target.value = ""; }} />
      {imp.error ? <ErrorNote error={imp.error} /> : null}
    </>
  );
}
