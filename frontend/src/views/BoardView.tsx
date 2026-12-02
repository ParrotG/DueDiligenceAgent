import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Lightbulb, MessageSquareWarning, Search as SearchIcon, Send, Target, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { useLiveCase } from "@/lib/store";
import type { Claim, TaskRow } from "@/lib/types";
import { CLAIM_STATUS, cn, fmtTime, humanize, QUESTION_STATUS, SEVERITY } from "@/lib/utils";
import { Badge, Button, Card, Empty, ErrorNote, Input, Kv, Spinner, Tip } from "@/components/ui";
import { CiteText, RefList } from "@/components/CiteText";
import { TaskDot } from "./OverviewView";

const KIND_ICON: Record<Claim["kind"], React.ReactNode> = {
  conclusion: <Target className="size-3.5 text-good" />,
  hypothesis: <Lightbulb className="size-3.5 text-warning" />,
  observation: <SearchIcon className="size-3.5 text-accent-2" />,
};

/** The investigation board: agreed questions, the supervisor's claims, reviewer comments, research tasks. */
export function BoardView({ caseId }: { caseId: string }) {
  const board = useQuery({ queryKey: ["board", caseId], queryFn: () => api.board(caseId) });
  const scope = useQuery({ queryKey: ["scope", caseId], queryFn: () => api.scope(caseId) });
  const tasks = useQuery({ queryKey: ["tasks", caseId], queryFn: () => api.tasks(caseId) });
  const live = useLiveCase(caseId);
  if (board.isLoading) return <div className="flex justify-center py-16"><Spinner /></div>;
  const b = board.data;
  const sc = scope.data?.scope;
  const progress = live.events.filter((e) => e.kind === "progress").slice(-3).reverse();
  const claims = b?.claims ?? [];

  return (
    <div className="h-full overflow-y-auto p-4 scroll-thin">
      <div className="mx-auto flex max-w-5xl flex-col gap-4">
        {sc && (
          <Card title="Subject and purpose" actions={<Badge className={scope.data?.confirmed ? "bg-good-soft text-[#08791a]" : ""}>
            {scope.data?.confirmed ? "agreed" : "draft"}</Badge>}>
            <div className="grid gap-x-6 p-3.5 lg:grid-cols-2">
              <div>
                <div className="mb-1 text-[15px] font-semibold">{sc.subject_name}</div>
                <p className="mb-2 text-[13px] leading-relaxed text-ink-2">{sc.summary}</p>
              </div>
              <div>
                <Kv k="Purpose">{sc.purpose}</Kv>
                <Kv k="Jurisdiction">{sc.jurisdiction}{sc.headquarters ? ` · ${sc.headquarters}` : ""}</Kv>
                {sc.related_entities.length > 0 && (
                  <Kv k="Related">{sc.related_entities.map((r) => `${r.name} (${humanize(r.relation)})`).join("; ")}</Kv>
                )}
              </div>
            </div>
          </Card>
        )}

        {(progress.length > 0 || b?.plan) && (
          <Card title={`Progress${b?.round ? ` · supervisor round ${b.round}` : ""}`}>
            <div className="flex flex-col gap-2 p-3.5 text-[13px]">
              {progress.map((e) => (
                <div key={e.id} className="rounded-md bg-accent-soft/50 px-3 py-2">
                  <div className="mb-0.5 text-[11px] text-ink-3">Reviewer · {fmtTime(e.ts)}</div>{e.message}
                </div>
              ))}
              {b?.plan && (
                <details className="text-[12.5px]">
                  <summary className="cursor-pointer text-ink-2">The supervisor's current plan</summary>
                  <div className="mt-1 whitespace-pre-wrap text-ink-2">{b.plan}</div>
                </details>
              )}
            </div>
          </Card>
        )}

        <Card title="Questions">
          {b?.questions.length ? (
            <ul className="divide-y divide-line-2">
              {b.questions.map((q) => (
                <li key={q.id} className="px-3.5 py-2.5 text-[13px]">
                  <div className="flex items-start gap-2">
                    <span className="w-7 shrink-0 text-[12px] text-ink-3">{q.id}</span>
                    <span className="flex-1 font-medium">{q.question}</span>
                    {q.origin === "user" && <Badge>yours</Badge>}
                    <Badge className={QUESTION_STATUS[q.status]?.cls}>{QUESTION_STATUS[q.status]?.label ?? q.status}</Badge>
                  </div>
                  {q.answer && <div className="mt-1 pl-9 text-ink-2"><CiteText text={q.answer} />
                    {q.confidence && <span className="ml-1 text-[11.5px] text-ink-3">({q.confidence} confidence)</span>}</div>}
                  {q.missing && <div className="mt-1 pl-9 text-[12px] text-ink-3">Missing: {q.missing}</div>}
                </li>
              ))}
            </ul>
          ) : <Empty title="No questions yet" className="py-6">Questions are agreed with the clarify agent before the investigation.</Empty>}
        </Card>

        <Card title="Claims">
          {claims.length ? (
            <ul className="divide-y divide-line-2">
              {(["conclusion", "hypothesis", "observation"] as const).flatMap((k) => claims.filter((c) => c.kind === k)).map((c) => (
                <ClaimRow key={c.id} c={c} />
              ))}
            </ul>
          ) : <Empty title="No claims yet" className="py-6">The supervisor records observations, hypotheses and conclusions as evidence arrives.</Empty>}
        </Card>

        {(b?.reviews.length ?? 0) > 0 && (
          <Card title="Reviewer comments">
            <ul className="divide-y divide-line-2">
              {b!.reviews.slice().reverse().map((v) => (
                <li key={v.id} className={cn("px-3.5 py-2.5 text-[13px]", v.status !== "open" && "opacity-70")}>
                  <div className="flex items-start gap-2">
                    <MessageSquareWarning className={cn("mt-0.5 size-3.5 shrink-0", v.blocking ? "text-critical" : "text-ink-3")} />
                    <span className="w-7 shrink-0 text-[12px] text-ink-3">{v.id}</span>
                    <span className="flex-1">{v.comment}</span>
                    {v.blocking && <Badge className="bg-critical-soft text-critical">blocking</Badge>}
                    <Badge>{humanize(v.kind)}{v.target ? ` · ${v.target}` : ""}</Badge>
                    <Badge className={v.status === "open" ? "bg-warning-soft text-[#8a6100]" : ""}>{v.status}</Badge>
                  </div>
                  {v.suggestion && <div className="mt-1 pl-14 text-[12px] text-ink-2">Suggestion: {v.suggestion}</div>}
                  {v.response && <div className="mt-1 pl-14 text-[12px] text-ink-3">Supervisor: {v.response}</div>}
                </li>
              ))}
            </ul>
          </Card>
        )}

        <Card title="Research tasks">
          {live.state?.status === "investigating" && <SupervisorNote caseId={caseId} />}
          {tasks.data?.length ? (
            <ul className="divide-y divide-line-2">{tasks.data.map((t) => <TaskItem key={t.id} t={t} caseId={caseId} />)}</ul>
          ) : <Empty title="No research yet" className="py-6">The supervisor delegates research once the questions are agreed.</Empty>}
        </Card>
      </div>
    </div>
  );
}

function ClaimRow({ c }: { c: Claim }) {
  const [open, setOpen] = useState(false);
  return (
    <li className={cn("px-3.5 py-2.5 text-[13px]", c.status === "refuted" && "opacity-60")}>
      <button className="flex w-full items-start gap-2 text-left" onClick={() => setOpen(!open)}>
        <span className="mt-0.5">{KIND_ICON[c.kind]}</span>
        <span className="w-7 shrink-0 text-[12px] text-ink-3">{c.id}</span>
        <span className="flex-1"><CiteText text={c.statement} /></span>
        <Badge className={SEVERITY[c.impact]?.cls}>impact {c.impact}</Badge>
        <Badge className={CLAIM_STATUS[c.status]?.cls}>{CLAIM_STATUS[c.status]?.label ?? c.status}</Badge>
      </button>
      {open && (
        <div className="mt-1.5 flex flex-col gap-1 pl-14 text-[12.5px] text-ink-2">
          <div><span className="font-medium">{c.kind}</span> · {c.confidence} confidence{c.question_ids.length ? ` · ${c.question_ids.join(", ")}` : ""}</div>
          {c.reasoning && <div><span className="font-medium">Reasoning:</span> <CiteText text={c.reasoning} /></div>}
          <div><span className="font-medium">Supports:</span> <RefList refs={c.support} />
            <span className="ml-3 font-medium">Against:</span> <RefList refs={c.counter} /></div>
        </div>
      )}
    </li>
  );
}

/** A note from the user to the supervisor, delivered with its next round. */
function SupervisorNote({ caseId }: { caseId: string }) {
  const [text, setText] = useState("");
  const send = useMutation({ mutationFn: () => api.supervisorNote(caseId, text.trim()), onSuccess: () => setText("") });
  return (
    <div className="border-b border-line-2 px-3.5 py-2">
      <div className="flex items-center gap-1.5">
        <Input value={text} onChange={(e) => setText(e.target.value)} className="h-8 flex-1 text-[12.5px]"
               placeholder="Note to the supervisor, e.g. “focus on the 2022 bond default; skip the ESG questions”"
               onKeyDown={(e) => { if (e.key === "Enter" && text.trim().length > 1) send.mutate(); }} />
        <Button size="sm" variant="outline" disabled={text.trim().length < 2} loading={send.isPending}
                onClick={() => send.mutate()}><Send className="size-3.5" />Send</Button>
      </div>
      {send.isSuccess && <div className="mt-1 text-[11.5px] text-ink-3">Delivered with the supervisor's next round.</div>}
      <ErrorNote error={send.error} />
    </div>
  );
}

function TaskItem({ t, caseId }: { t: TaskRow; caseId: string }) {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const close = useMutation({ mutationFn: () => api.closeTask(caseId, t.id),
                              onSuccess: () => qc.invalidateQueries({ queryKey: ["tasks", caseId] }) });
  const active = t.status === "pending" || t.status === "running";
  const r = t.result;
  return (
    <li className="text-[13px]">
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2.5 px-3.5 py-2 text-left hover:bg-canvas">
        <ChevronRight className={cn("size-3.5 shrink-0 text-ink-3 transition-transform", open && "rotate-90")} />
        <TaskDot status={t.status} />
        <span className="w-8 shrink-0 text-[12px] text-ink-3">{t.id}</span>
        <span className="min-w-0 flex-1 truncate">{t.task.question}</span>
        {t.refs.length > 0 && <Badge>{t.refs.length} ref{t.refs.length === 1 ? "" : "s"}</Badge>}
        {r && <Badge className={SEVERITY[r.confidence]?.cls}>{r.confidence}</Badge>}
        {active && (
          <Tip content="Close this task (its recorded references are kept)">
            <span role="button" aria-label={`Close ${t.id}`} onClick={(e) => { e.stopPropagation(); close.mutate(); }}
                  className="rounded p-0.5 text-ink-3 hover:bg-line-2 hover:text-critical">
              <X className="size-3.5" />
            </span>
          </Tip>
        )}
      </button>
      {open && (
        <div className="flex flex-col gap-1.5 px-3.5 pb-3 pl-14 text-[12.5px]">
          {t.task.guidance && <div className="text-ink-2"><span className="font-medium">Guidance:</span> {t.task.guidance}</div>}
          {t.task.follow_up_of && <div className="text-ink-3">Follow-up of {t.task.follow_up_of}</div>}
          {r ? (
            <>
              <div><CiteText text={r.answer} /></div>
              {r.leads.length > 0 && <div className="text-ink-2"><span className="font-medium">Leads:</span> {r.leads.map((l) => `${l.lead} (${l.why})`).join("; ")}</div>}
              {r.open_issues.length > 0 && <div className="text-ink-2"><span className="font-medium">Open:</span> {r.open_issues.join("; ")}</div>}
              {t.refs.length > 0 && <div><span className="font-medium">References:</span> <RefList refs={t.refs} /></div>}
            </>
          ) : <div className="text-ink-3">{t.error ?? `Status: ${t.status}`}</div>}
        </div>
      )}
    </li>
  );
}
