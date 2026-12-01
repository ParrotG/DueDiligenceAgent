import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, Circle, CircleDot, MessageCircleQuestion, RotateCcw } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { retryTasks } from "@/lib/live";
import { useLiveCase, useUi } from "@/lib/store";
import type { UserQuestion } from "@/lib/types";
import { cn, fmtTime, fmtTokens, QUESTION_STATUS, RISK_STYLE } from "@/lib/utils";
import { Badge, Button, Card, Empty, ErrorNote, Input, Spinner, Tip } from "@/components/ui";

const RETRYABLE = ["failed", "partial"];

export function OverviewView({ caseId }: { caseId: string }) {
  const live = useLiveCase(caseId);
  const st = live.state;
  const setTab = useUi((s) => s.setTab);
  const reports = useQuery({ queryKey: ["reports", caseId], queryFn: () => api.reports(caseId) });
  const latest = reports.data?.at(-1);
  const report = useQuery({
    queryKey: ["blocks", caseId, latest?.version], enabled: !!latest?.files.html,
    queryFn: () => api.blocks(caseId, latest!.version),
  });
  const usage = useQuery({ queryKey: ["usage", caseId], queryFn: () => api.usage(caseId) });
  const qc = useQueryClient();
  const retry = useMutation({
    mutationFn: () => retryTasks(caseId),
    onSettled: () => { qc.invalidateQueries({ queryKey: ["cases"] }); qc.invalidateQueries({ queryKey: ["tasks", caseId] }); },
  });
  if (!st) return <div className="flex justify-center py-16"><Spinner /></div>;

  const risks = Object.entries(report.data ?? {}).filter(([k]) => k.startsWith("risk.")).slice(0, 6);
  const qbs = st.counts.questions_by_status;
  const progress = live.events.filter((e) => e.kind === "progress" || e.kind === "supervisor").slice(-4).reverse();
  const budgetShare = st.token_budget ? Math.min(1, st.total_tokens / st.token_budget) : 0;
  return (
    <div className="h-full overflow-y-auto p-4 scroll-thin">
      <div className="mx-auto flex max-w-5xl flex-col gap-4">
        <Card>
          <div className="px-4 pt-3.5 pb-1 text-[12.5px] text-ink-2">{st.request}</div>
          <Stepper stages={st.stages} running={st.running} />
          {st.last_outcome?.type === "error" && (
            <div className="mx-4 mb-3 flex items-start gap-2 rounded-md bg-critical-soft px-3 py-2 text-[12.5px] text-critical">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>Last run failed: {st.last_outcome.message}. Fix the cause (see Activity) and press Resume.</span>
            </div>
          )}
        </Card>

        {st.user_questions.length > 0 && (
          <Card title="The agents ask you" className="border-warning/50">
            <ul className="divide-y divide-line-2">
              {st.user_questions.map((u) => <UserQuestionItem key={u.id} caseId={caseId} u={u} />)}
            </ul>
          </Card>
        )}

        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat label="Questions" value={st.counts.questions} onClick={() => setTab("board")}
                sub={<div className="flex flex-wrap gap-1">
                  {Object.entries(qbs).map(([k, v]) => (
                    <Badge key={k} className={QUESTION_STATUS[k]?.cls}>{v} {QUESTION_STATUS[k]?.label ?? k}</Badge>
                  ))}
                </div>} />
          <Stat label="Claims" value={st.counts.claims} onClick={() => setTab("board")}
                sub={st.counts.reviews_open ? <span className="text-[11.5px] text-[#8a6100]">{st.counts.reviews_open} open review comment(s)</span> : undefined} />
          <Stat label="References" value={st.counts.references} onClick={() => setTab("references")}
                sub={<span className="text-[11.5px] text-ink-3">{st.counts.excerpts} excerpts · {st.counts.sources} sources archived</span>} />
          <Stat label="Tokens used" value={fmtTokens(st.total_tokens)}
                sub={st.token_budget ? (
                  <div className="w-full">
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-line-2">
                      <div className={cn("h-full rounded-full", budgetShare >= 1 ? "bg-critical" : budgetShare >= 0.8 ? "bg-warning" : "bg-accent-2")}
                           style={{ width: `${Math.round(budgetShare * 100)}%` }} />
                    </div>
                    <span className="text-[11.5px] text-ink-3">of {fmtTokens(st.token_budget)} reference budget</span>
                  </div>
                ) : <span className="text-[11.5px] text-ink-3">live · all agents</span>} />
        </div>

        {progress.length > 0 && (
          <Card title="Progress">
            <ul className="flex flex-col gap-1.5 p-3.5 text-[13px]">
              {progress.map((e) => (
                <li key={e.id} className={cn("rounded-md px-3 py-2", e.kind === "progress" ? "bg-accent-soft/50" : "bg-canvas")}>
                  <div className="mb-0.5 text-[11px] text-ink-3">{e.kind === "progress" ? "Reviewer" : "Supervisor"} · {fmtTime(e.ts)}</div>
                  {e.message}
                </li>
              ))}
            </ul>
          </Card>
        )}

        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Research tasks" actions={
            <div className="flex items-center gap-2">
              {!st.running && st.tasks.some((t) => RETRYABLE.includes(t.status)) && (
                <Tip content="Run failed and partial tasks again (archived sources and references are reused)">
                  <Button size="sm" variant="outline" loading={retry.isPending} onClick={() => retry.mutate()}>
                    <RotateCcw className="size-3.5" /> Retry failed tasks
                  </Button>
                </Tip>
              )}
              <button className="text-[12px] text-accent-2 hover:underline" onClick={() => setTab("board")}>Board →</button>
            </div>}>
            {retry.isError && <div className="px-3.5 pt-2"><ErrorNote error={retry.error} /></div>}
            {st.tasks.length ? (
              <ul className="divide-y divide-line-2">
                {st.tasks.map((t) => (
                  <li key={t.id} className="flex items-center gap-2.5 px-3.5 py-2 text-[13px]">
                    <TaskDot status={t.status} />
                    <span className="w-8 shrink-0 text-[12px] text-ink-3">{t.id}</span>
                    <span className="min-w-0 flex-1 truncate">{t.question}</span>
                    {t.refs > 0 && <Badge>{t.refs} ref{t.refs === 1 ? "" : "s"}</Badge>}
                  </li>
                ))}
              </ul>
            ) : <Empty title="No research yet" className="py-6">The supervisor delegates research once the questions are agreed.</Empty>}
          </Card>

          <Card title={latest ? `Report v${latest.version}` : "Report"}
                actions={latest && <button className="text-[12px] text-accent-2 hover:underline" onClick={() => setTab("report")}>Open →</button>}>
            {latest ? (
              <div className="flex flex-col gap-2 p-3.5">
                <div className="flex items-center gap-2">
                  <Badge className={RISK_STYLE[latest.overall_risk]?.cls}>Overall risk: {RISK_STYLE[latest.overall_risk]?.label}</Badge>
                  <Badge>{latest.status}</Badge>
                  {st.counts.annotations_open > 0 && <Badge className="bg-warning-soft text-[#8a6100]">{st.counts.annotations_open} open annotations</Badge>}
                </div>
                <div className="text-[13px] font-medium">{latest.title}</div>
                {risks.length > 0 && (
                  <ul className="flex flex-col gap-1.5 text-[12.5px]">
                    {risks.map(([k, text]) => (
                      <li key={k} className="line-clamp-2 border-l-2 border-serious pl-2 text-ink-2">{text}</li>
                    ))}
                  </ul>
                )}
              </div>
            ) : <Empty title="No report yet" className="py-6">The report is written once the supervisor and the reviewer consider the investigation complete.</Empty>}
          </Card>
        </div>

        {usage.data && usage.data.by_agent.length > 0 && (
          <Card title="Token use by agent">
            <table className="w-full text-[12.5px]">
              <thead className="text-left text-ink-3">
                <tr><th className="px-3.5 py-1.5 font-medium">Agent</th><th className="font-medium">Runs</th><th className="font-medium">Requests</th>
                  <th className="font-medium">Input</th><th className="font-medium">Output</th><th className="font-medium">Total</th><th className="pr-3.5 font-medium">Time</th></tr>
              </thead>
              <tbody className="tabular-nums">
                {usage.data.by_agent.map((a) => (
                  <tr key={a.agent} className="border-t border-line-2">
                    <td className="px-3.5 py-1.5 font-medium">{a.agent}{a.failures ? <span className="ml-1 text-critical">({a.failures} failed)</span> : null}</td>
                    <td>{a.runs}</td><td>{a.requests}</td><td>{fmtTokens(a.input_tokens)}</td><td>{fmtTokens(a.output_tokens)}</td>
                    <td className="font-medium">{fmtTokens(a.total_tokens)}</td><td className="pr-3.5">{Math.round(a.duration_ms / 1000)}s</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}
      </div>
    </div>
  );
}

function Stepper({ stages, running }: { stages: { key: string; label: string; state: string }[]; running: boolean }) {
  return (
    <ol className="flex items-center gap-1 overflow-x-auto px-4 pt-2 pb-3.5">
      {stages.map((s, i) => (
        <li key={s.key} className="flex items-center gap-1">
          <span className={cn("flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-medium whitespace-nowrap",
                              s.state === "done" && "bg-good-soft text-[#08791a]",
                              s.state === "current" && "bg-accent-soft text-accent ring-1 ring-accent-2/30",
                              s.state === "todo" && "text-ink-3")}>
            {s.state === "done" ? <Check className="size-3" /> : s.state === "current" ?
              <CircleDot className={cn("size-3", running && "pulse-dot")} /> : <Circle className="size-3" />}
            {s.label}
          </span>
          {i < stages.length - 1 && <span className="h-px w-3 bg-line" />}
        </li>
      ))}
    </ol>
  );
}

function Stat({ label, value, sub, onClick }: { label: string; value: React.ReactNode; sub?: React.ReactNode; onClick?: () => void }) {
  return (
    <button onClick={onClick} disabled={!onClick}
            className="flex flex-col items-start gap-1 rounded-lg border border-line bg-panel px-3.5 py-3 text-left enabled:hover:border-accent-2/50">
      <span className="text-[11.5px] font-medium tracking-wide text-ink-3 uppercase">{label}</span>
      <span className="text-[22px] font-semibold tabular-nums leading-none">{value}</span>
      {sub}
    </button>
  );
}

function UserQuestionItem({ caseId, u }: { caseId: string; u: UserQuestion }) {
  const [answer, setAnswer] = useState("");
  const qc = useQueryClient();
  const send = useMutation({
    mutationFn: () => api.answerUserQuestion(caseId, u.id, answer.trim()),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["case", caseId] }); qc.invalidateQueries({ queryKey: ["board", caseId] }); },
  });
  return (
    <li className="flex flex-col gap-1.5 px-3.5 py-2.5 text-[13px]">
      <div className="flex items-start gap-2">
        <MessageCircleQuestion className="mt-0.5 size-4 shrink-0 text-warning" />
        <div className="flex-1">
          <div className="font-medium">{u.question}</div>
          <div className="text-[12px] text-ink-3">Until you answer, the agents assume: {u.default_assumption || "–"}</div>
        </div>
      </div>
      {send.isSuccess ? <div className="pl-6 text-[12px] text-good">Answer sent; the supervisor receives it in its next round.</div> : (
        <form className="flex gap-1.5 pl-6" onSubmit={(e) => { e.preventDefault(); if (answer.trim()) send.mutate(); }}>
          <Input value={answer} onChange={(e) => setAnswer(e.target.value)} placeholder="Your answer" className="h-7 flex-1 text-[12.5px]" />
          <Button size="sm" variant="primary" type="submit" disabled={!answer.trim()} loading={send.isPending}>Answer</Button>
        </form>
      )}
      <ErrorNote error={send.error} />
    </li>
  );
}

export function TaskDot({ status }: { status: string }) {
  const cls = status === "done" ? "bg-good" : status === "running" ? "pulse-dot bg-accent-2" : status === "failed" ? "bg-critical"
    : status === "partial" ? "bg-warning" : status === "cancelled" ? "bg-ink-3" : "bg-[#cfd3da]";
  return <span className={cn("size-2 shrink-0 rounded-full", cls)} title={status} />;
}
