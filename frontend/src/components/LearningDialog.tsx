/**
 * Learning inbox (Learn stage). Lessons drafted from reviewer feedback and from the run's weak spots wait
 * here until a human approves them; only approved items are added to agent prompts. Exemplars are
 * reviewer-approved plans reused as few-shot examples.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpenCheck, Check, Pencil, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import type { Learning, LearningStatus } from "@/lib/types";
import { Badge, Button, Dialog, Empty, ErrorNote, Segmented, Spinner, Textarea } from "./ui";

type Filter = "proposed" | "approved" | "all";

const KIND_LABEL: Record<Learning["kind"], { label: string; cls: string; help: string }> = {
  preference: { label: "Preference", cls: "bg-accent-soft text-accent", help: "from reviewer feedback" },
  tactic: { label: "Tactic", cls: "bg-warning-soft text-[#8a6100]", help: "from the process retrospective" },
  exemplar: { label: "Example", cls: "bg-good-soft text-[#08791a]", help: "approved plan used as a few-shot example" },
};
const STATUS_CLS: Record<LearningStatus, string> = {
  proposed: "bg-warning-soft text-[#8a6100]", approved: "bg-good-soft text-[#08791a]",
  rejected: "bg-line-2 text-ink-3", disabled: "bg-line-2 text-ink-3",
};

export function LearningDialog() {
  const open = useUi((s) => s.learningOpen);
  const setOpen = useUi((s) => s.setLearningOpen);
  const caseId = useUi((s) => s.caseId);
  const [filter, setFilter] = useState<Filter>("proposed");
  const qc = useQueryClient();
  const items = useQuery({ queryKey: ["learnings"], queryFn: () => api.learnings(), enabled: open });

  const learn = useMutation({
    mutationFn: () => api.learnCase(caseId!),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["learnings"] }); setFilter("proposed"); },
  });

  const all = items.data ?? [];
  const shown = filter === "all" ? all : all.filter((l) => l.status === filter);
  const count = (s: LearningStatus) => all.filter((l) => l.status === s).length;

  return (
    <Dialog open={open} onOpenChange={setOpen} title="Learning inbox" className="w-[min(820px,96vw)]"
            description="Lessons the system drew from earlier cases. Only approved items are added to agent prompts."
            footer={<>
              <ErrorNote error={learn.error} />
              {learn.data && (
                <span className="mr-auto self-center text-[12px] text-ink-2">
                  {learn.data.signals} signal(s) · {learn.data.proposed.length} proposed
                  {learn.data.exemplar ? " · plan saved as example" : ""}
                  {learn.data.screened_out.length ? ` · ${learn.data.screened_out.length} screened out` : ""}
                </span>
              )}
              <Button variant="outline" disabled={!caseId} loading={learn.isPending} onClick={() => learn.mutate()}>
                <Sparkles className="size-3.5" /> Learn from this case
              </Button>
            </>}>
      <div className="flex flex-col gap-3 p-4">
        <Segmented value={filter} onChange={setFilter} className="self-start" options={[
          { value: "proposed", label: "Awaiting review", count: count("proposed") },
          { value: "approved", label: "Active", count: count("approved") },
          { value: "all", label: "All", count: all.length },
        ]} />
        {items.isLoading && <Spinner />}
        <ErrorNote error={items.error} />
        {!items.isLoading && shown.length === 0 && (
          <Empty icon={<BookOpenCheck className="size-6" />} title="Nothing here yet">
            Lessons are drafted when a report is accepted, or with “Learn from this case”.
          </Empty>
        )}
        {shown.map((item) => <LearningCard key={item.id} item={item} />)}
      </div>
    </Dialog>
  );
}

function LearningCard({ item }: { item: Learning }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.content);
  const decide = useMutation({
    mutationFn: (action: "approve" | "reject" | "disable") =>
      api.decideLearning(item.id, action, editing && text !== item.content ? text : undefined),
    onSuccess: () => { setEditing(false); qc.invalidateQueries({ queryKey: ["learnings"] }); },
  });
  const kind = KIND_LABEL[item.kind];

  return (
    <article className="rounded-lg border border-line bg-panel px-3.5 py-3">
      <header className="mb-1.5 flex flex-wrap items-center gap-1.5">
        <Badge className={kind.cls} title={kind.help}>{kind.label}</Badge>
        <Badge title="agent role whose prompt receives it">→ {item.scope}</Badge>
        <Badge className={STATUS_CLS[item.status]}>{item.status}</Badge>
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium">{item.title}</span>
        <span className="text-[11.5px] text-ink-3 tabular-nums">#{item.id} · used {item.uses}×</span>
      </header>
      {editing ? (
        <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} className="text-[13px]" />
      ) : item.kind === "exemplar" ? (
        <ExemplarPreview content={item.content} />
      ) : (
        <p className="text-[13px] leading-relaxed">{item.content}</p>
      )}
      <p className="mt-1.5 text-[11.5px] text-ink-3">
        Why: {item.rationale || "—"}{item.source_case_id && <> · from case <code>{item.source_case_id}</code></>}
      </p>
      <ErrorNote error={decide.error} />
      <footer className="mt-2 flex justify-end gap-1.5">
        {item.status === "proposed" && item.kind !== "exemplar" && !editing && (
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}><Pencil className="size-3.5" /> Edit</Button>
        )}
        {item.status === "proposed" && (
          <Button size="sm" variant="ghost" loading={decide.isPending} onClick={() => decide.mutate("reject")}>
            <X className="size-3.5" /> Reject
          </Button>
        )}
        {(item.status === "proposed" || item.status === "disabled") && (
          <Button size="sm" variant="primary" loading={decide.isPending} onClick={() => decide.mutate("approve")}>
            <Check className="size-3.5" /> {editing ? "Save & approve" : "Approve"}
          </Button>
        )}
        {item.status === "approved" && (
          <Button size="sm" variant="outline" loading={decide.isPending} onClick={() => decide.mutate("disable")}>
            Disable
          </Button>
        )}
      </footer>
    </article>
  );
}

/** Exemplars are stored as JSON {input: case profile, output: approved tasks}. */
function ExemplarPreview({ content }: { content: string }) {
  let data: { input?: Record<string, unknown>; output?: { title: string; dimension: string; priority: string }[] };
  try { data = JSON.parse(content); } catch { return <pre className="text-[12px]">{content}</pre>; }
  return (
    <div className="text-[12.5px]">
      <div className="text-ink-2">{Object.values(data.input ?? {}).filter((v) => v && String(v)).map(String).join(" · ")}</div>
      <ul className="mt-1 list-disc pl-5">
        {(data.output ?? []).map((t, i) => (
          <li key={i}>{t.title} <span className="text-ink-3">({t.dimension}, {t.priority})</span></li>
        ))}
      </ul>
    </div>
  );
}
