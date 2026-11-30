import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import type { TaskRow } from "@/lib/types";
import { cn, humanize, SEVERITY } from "@/lib/utils";
import { Badge, Card, Empty, Kv, Spinner } from "@/components/ui";
import { TaskDot } from "./OverviewView";

export function PlanView({ caseId }: { caseId: string }) {
  const brief = useQuery({ queryKey: ["brief", caseId], queryFn: () => api.brief(caseId) });
  const plan = useQuery({ queryKey: ["plan", caseId], queryFn: () => api.plan(caseId) });
  const tasks = useQuery({ queryKey: ["tasks", caseId], queryFn: () => api.tasks(caseId) });
  if (brief.isLoading) return <div className="flex justify-center py-16"><Spinner /></div>;
  const b = brief.data?.brief;

  return (
    <div className="h-full overflow-y-auto p-4 scroll-thin">
      <div className="mx-auto flex max-w-5xl flex-col gap-4">
        <Card title={b ? `Research brief v${brief.data!.version}` : "Research brief"}
              actions={brief.data && <Badge className={brief.data.confirmed ? "bg-good-soft text-[#08791a]" : ""}>
                {brief.data.confirmed ? "confirmed" : "draft"}</Badge>}>
          {b ? (
            <div className="grid gap-x-6 p-3.5 lg:grid-cols-2">
              <div>
                <div className="mb-1 text-[15px] font-semibold">{b.subject_name}</div>
                <p className="mb-2 text-[13px] leading-relaxed text-ink-2">{b.summary}</p>
                <Kv k="Entity type">{b.entity_type}</Kv>
                <Kv k="Jurisdiction">{b.jurisdiction}{b.headquarters ? ` · ${b.headquarters}` : ""}</Kv>
                <Kv k="Industry">{b.industry}</Kv>
                {b.website && <Kv k="Website"><a className="text-accent-2 hover:underline" href={b.website} target="_blank" rel="noreferrer">{b.website}</a></Kv>}
                {b.identifiers.length > 0 && <Kv k="Identifiers">{b.identifiers.map((i) => `${i.scheme}: ${i.value}`).join(" · ")}</Kv>}
                {b.aliases.length > 0 && <Kv k="Aliases">{b.aliases.map((a) => a.name).join(", ")}</Kv>}
              </div>
              <div>
                <Kv k="Purpose">{b.investigation_purpose}</Kv>
                {b.focus_areas.length > 0 && <Kv k="Focus">{b.focus_areas.join("; ")}</Kv>}
                {b.related_entities.length > 0 && (
                  <Kv k="Related">{b.related_entities.map((r) => `${r.name} (${humanize(r.relation)})`).join("; ")}</Kv>
                )}
                {b.initial_red_flags.length > 0 && (
                  <Kv k="Initial flags">
                    <ul className="list-disc pl-4">{b.initial_red_flags.map((x, i) => <li key={i}>{x}</li>)}</ul>
                  </Kv>
                )}
              </div>
            </div>
          ) : <Empty title="The research brief is being prepared" className="py-6" />}
        </Card>

        <Card title={plan.data ? `Research plan v${plan.data.version}` : "Research plan"}
              actions={plan.data && <Badge className={plan.data.approved ? "bg-good-soft text-[#08791a]" : ""}>
                {plan.data.approved ? "approved" : "draft"}</Badge>}>
          {plan.data ? (
            <>
              <p className="border-b border-line-2 px-3.5 py-2.5 text-[13px] text-ink-2">{plan.data.plan.objective}</p>
              {(tasks.data?.length ? tasks.data : plan.data.plan.tasks.map((t) => ({ id: t.id, status: "planned", task: t, result: null, findings: 0, error: null } as TaskRow)))
                .map((t) => <TaskItem key={t.id} t={t} />)}
              {plan.data.plan.out_of_scope.length > 0 && (
                <div className="border-t border-line-2 px-3.5 py-2 text-[12px] text-ink-3">
                  Out of scope: {plan.data.plan.out_of_scope.join("; ")}
                </div>
              )}
            </>
          ) : <Empty title="No plan yet" className="py-6" />}
        </Card>
      </div>
    </div>
  );
}

function TaskItem({ t }: { t: TaskRow }) {
  const [open, setOpen] = useState(false);
  const r = t.result;
  return (
    <div className="border-b border-line-2 last:border-0">
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2.5 px-3.5 py-2 text-left hover:bg-canvas">
        <ChevronRight className={cn("size-3.5 text-ink-3 transition-transform", open && "rotate-90")} />
        <TaskDot status={t.status} />
        <span className="w-7 shrink-0 text-[12px] text-ink-3">{t.id}</span>
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium">{t.task.title}</span>
        <Badge>{humanize(t.task.dimension)}</Badge>
        <Badge className={SEVERITY[t.task.priority]?.cls}>{t.task.priority}</Badge>
        <span className="w-20 text-right text-[12px] text-ink-3">{t.status}{t.findings ? ` · ${t.findings}F` : ""}</span>
      </button>
      {open && (
        <div className="grid gap-x-6 px-10 pb-3 text-[12.5px] lg:grid-cols-2">
          <div>
            <Kv k="Question">{t.task.question}</Kv>
            <Kv k="Rationale">{t.task.rationale}</Kv>
            <Kv k="Done when">{t.task.success_criteria}</Kv>
            <Kv k="Seed queries">{t.task.seed_queries.join(" · ")}</Kv>
          </div>
          <div>
            {t.error && <Kv k="Error"><span className="text-critical">{t.error}</span></Kv>}
            {r && (
              <>
                <Kv k="Answer">{r.answer_summary}</Kv>
                <Kv k="Coverage">{r.coverage_score}/10 · evidence {r.evidence_quality} · {r.rounds} round(s){r.resolved ? "" : " · unresolved"}</Kv>
                {r.gaps.length > 0 && <Kv k="Gaps"><ul className="list-disc pl-4">{r.gaps.map((g, i) => <li key={i}>{g}</li>)}</ul></Kv>}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
