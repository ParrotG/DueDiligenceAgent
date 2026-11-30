import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CirclePause, CirclePlay, CircleStop, Settings, ShieldCheck } from "lucide-react";
import { api } from "@/lib/api";
import { startCase } from "@/lib/live";
import { useLiveCase, useUi } from "@/lib/store";
import { cn, fmtTokens, RISK_STYLE, STATUS_LABEL } from "@/lib/utils";
import { Badge, Button, Tip } from "../ui";

export function TopBar() {
  const caseId = useUi((s) => s.caseId);
  const setSettingsOpen = useUi((s) => s.setSettingsOpen);
  const live = useLiveCase(caseId);
  const st = live.state;
  const qc = useQueryClient();

  const control = useMutation({
    mutationFn: async (action: "start" | "pause" | "cancel") => {
      if (!caseId) return;
      if (action === "start") return startCase(caseId);
      await api.control(caseId, action);
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ["cases"] }),
  });

  const waiting = !!st?.interrupt;
  const done = st?.status === "done";
  const budgetPct = st ? Math.min(100, Math.round((st.total_tokens / Math.max(1, st.budget_tokens)) * 100)) : 0;

  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line bg-panel px-3">
      <div className="flex items-center gap-2 pr-2">
        <ShieldCheck className="size-5 text-accent" strokeWidth={2.2} />
        <span className="text-[14px] font-semibold tracking-tight">DiligenceBrief</span>
      </div>
      <div className="h-5 w-px bg-line" />
      {st && !st.missing ? (
        <div className="flex min-w-0 flex-1 items-center gap-2.5">
          <span className="truncate text-[13.5px] font-medium" title={st.request}>{st.title}</span>
          <StatusChip running={st.running} pausing={st.pausing} waiting={waiting} status={st.status}
                      connection={live.connection} />
          {st.overall_risk && (
            <Badge className={RISK_STYLE[st.overall_risk]?.cls}>Risk: {RISK_STYLE[st.overall_risk]?.label}</Badge>
          )}
          <div className="ml-auto flex items-center gap-3">
            <Tip content={`${st.total_tokens.toLocaleString()} of ${st.budget_tokens.toLocaleString()} tokens (case budget)`}>
              <div className="flex items-center gap-2 text-[12px] text-ink-2">
                <span className="tabular-nums">{fmtTokens(st.total_tokens)} / {fmtTokens(st.budget_tokens)}</span>
                <div className="h-1.5 w-20 overflow-hidden rounded-full bg-line-2">
                  <div className={cn("h-full rounded-full", budgetPct > 85 ? "bg-critical" : "bg-accent-2")}
                       style={{ width: `${budgetPct}%` }} />
                </div>
              </div>
            </Tip>
            {st.running ? (
              <>
                <Tip content="Stop after the current stage (resumable)">
                  <Button size="sm" variant="outline" disabled={st.pausing} loading={control.isPending}
                          onClick={() => control.mutate("pause")}>
                    <CirclePause className="size-3.5" /> {st.pausing ? "Pausing…" : "Pause"}
                  </Button>
                </Tip>
                <Tip content="Abort the running stage now (it restarts on resume)">
                  <Button size="sm" variant="ghost" onClick={() => control.mutate("cancel")}>
                    <CircleStop className="size-3.5" /> Cancel
                  </Button>
                </Tip>
              </>
            ) : !waiting && !done ? (
              <Button size="sm" variant="primary" loading={control.isPending} onClick={() => control.mutate("start")}>
                <CirclePlay className="size-3.5" /> Resume
              </Button>
            ) : null}
          </div>
        </div>
      ) : (
        <div className="flex-1 text-[13px] text-ink-3">No case selected</div>
      )}
      <Tip content="Settings">
        <Button variant="ghost" size="icon" aria-label="Settings" onClick={() => setSettingsOpen(true)}>
          <Settings className="size-4" />
        </Button>
      </Tip>
    </header>
  );
}

export function StatusChip({ running, pausing, waiting, status, connection }: {
  running: boolean; pausing?: boolean; waiting: boolean; status: string; connection?: string;
}) {
  const label = STATUS_LABEL[status] ?? status;
  if (running) {
    return (
      <Badge className="bg-accent-soft text-accent">
        <span className="pulse-dot size-1.5 rounded-full bg-accent-2" />
        {pausing ? "Pausing" : label}
        {connection === "live" && <span className="text-[10px] text-accent-2/70">live</span>}
      </Badge>
    );
  }
  if (waiting) {
    return <Badge className="bg-warning-soft text-[#8a6100]"><span className="size-1.5 rounded-full bg-warning" />Needs review: {label}</Badge>;
  }
  if (status === "done") return <Badge className="bg-good-soft text-[#08791a]">Complete</Badge>;
  return <Badge>Paused · {label}</Badge>;
}
