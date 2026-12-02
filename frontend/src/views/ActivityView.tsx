import { Bot, Brain, ChevronRight, Filter, Wrench } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLiveCase, type Lane, type LaneItem } from "@/lib/store";
import type { CaseEvent } from "@/lib/types";
import { cn, fmtTime, humanize } from "@/lib/utils";
import { Badge, Empty, Segmented, Select } from "@/components/ui";

export function ActivityView({ caseId }: { caseId: string }) {
  const live = useLiveCase(caseId);
  const [mode, setMode] = useState<"agents" | "log">("agents");
  const lanes = live.laneOrder.map((id) => live.lanes[id]).filter(Boolean);
  const running = lanes.filter((l) => l.status === "running");
  const finished = lanes.filter((l) => l.status !== "running").reverse();

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-3 border-b border-line-2 bg-panel px-4 py-2">
        <Segmented value={mode} onChange={setMode} options={[
          { value: "agents", label: "Agents", count: lanes.length },
          { value: "log", label: "Event log", count: live.events.length },
        ]} />
        {live.step && <Badge className="bg-accent-soft text-accent">stage: {live.step}</Badge>}
        <span className="ml-auto text-[12px] text-ink-3">
          {live.connection === "live" ? "Streaming live" : live.connection === "connecting" ? "Connecting…" :
            live.connection === "error" ? `Stream error: ${live.error}` : "Not running"}
        </span>
      </div>
      {mode === "agents" ? (
        <div className="min-h-0 flex-1 overflow-y-auto p-4 scroll-thin">
          {!lanes.length && (
            <Empty icon={<Bot className="size-6" />} title="No agent activity in this session">
              Agent runs stream here while the case is running. The event log keeps the full history.
            </Empty>
          )}
          {running.length > 0 && (
            <div className="mb-5 flex flex-col gap-3">
              {running.map((l) => <LaneCard key={l.id} lane={l} />)}
            </div>
          )}
          {finished.length > 0 && (
            <>
              <div className="mb-2 text-[11.5px] font-semibold tracking-wide text-ink-3 uppercase">Finished</div>
              <div className="flex flex-col gap-2">
                {finished.map((l) => <LaneCard key={l.id} lane={l} compact />)}
              </div>
            </>
          )}
        </div>
      ) : (
        <EventLog events={live.events} />
      )}
    </div>
  );
}

function LaneCard({ lane, compact }: { lane: Lane; compact?: boolean }) {
  const [open, setOpen] = useState(!compact);
  const end = useRef<HTMLDivElement>(null);
  const last = lane.items.at(-1);
  useEffect(() => {
    if (open && lane.status === "running") end.current?.scrollIntoView({ block: "nearest" });
  }, [open, lane.status, lane.items.length, last && "text" in last ? last.text.length : 0]);
  const tools = lane.items.filter((i) => i.kind === "tool").length;
  const secs = Math.round(((lane.endedAt ?? Date.now()) - lane.startedAt) / 1000);

  return (
    <div className={cn("rounded-lg border bg-panel", lane.status === "running" ? "border-accent-2/40" : "border-line",
                       lane.status === "error" && "border-critical/40")}>
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 px-3 py-2 text-left">
        <ChevronRight className={cn("size-3.5 text-ink-3 transition-transform", open && "rotate-90")} />
        <span className={cn("size-2 rounded-full", lane.status === "running" ? "pulse-dot bg-accent-2" :
          lane.status === "error" ? "bg-critical" : "bg-good")} />
        <span className="text-[13px] font-semibold">{lane.role}</span>
        {lane.taskId && <Badge>{lane.taskId}</Badge>}
        <span className="text-[12px] text-ink-3">{humanize(lane.stage)}</span>
        <span className="ml-auto flex items-center gap-2 text-[11.5px] text-ink-3 tabular-nums">
          {tools > 0 && <span className="flex items-center gap-0.5"><Wrench className="size-3" />{tools}</span>}
          {lane.model && <span className="hidden truncate sm:inline">{lane.model}</span>}
          <span>{secs}s</span>
        </span>
      </button>
      {open && (
        <div className="max-h-[420px] overflow-y-auto border-t border-line-2 px-3 py-2 scroll-thin">
          {lane.items.length === 0 && <div className="py-1 text-[12px] text-ink-3">Waiting for the model…</div>}
          {lane.items.map((item) => <Item key={item.id} item={item} />)}
          {lane.error && <div className="mt-1 rounded bg-critical-soft px-2 py-1 text-[12px] text-critical">{lane.error}</div>}
          <div ref={end} />
        </div>
      )}
    </div>
  );
}

function Item({ item }: { item: LaneItem }) {
  const [open, setOpen] = useState(false);
  if (item.kind === "tool") {
    let args = item.args;
    try { args = Object.entries(JSON.parse(item.args || "{}")).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", "); }
    catch { /* partial JSON while streaming */ }
    return (
      <div className="my-1 rounded-md bg-canvas text-[12px]">
        <button onClick={() => setOpen(!open)} className="flex w-full items-start gap-1.5 px-2 py-1 text-left">
          <Wrench className={cn("mt-0.5 size-3 shrink-0", item.done ? "text-ink-3" : "pulse-dot text-accent-2")} />
          <span className="font-mono font-medium text-accent">{item.name}</span>
          <span className="line-clamp-1 min-w-0 flex-1 font-mono text-ink-2">{args}</span>
        </button>
        {open && item.result && (
          <pre className="max-h-60 overflow-auto border-t border-line-2 px-2 py-1.5 font-mono text-[11.5px] whitespace-pre-wrap text-ink-2 scroll-thin">
            {item.result}
          </pre>
        )}
      </div>
    );
  }
  if (item.kind === "reasoning") {
    return (
      <div className="my-1 text-[12px] text-ink-3 italic">
        <button onClick={() => setOpen(!open)} className="flex items-center gap-1"><Brain className="size-3" /> reasoning</button>
        {(open || !item.done) && <div className="line-clamp-6 pl-4 whitespace-pre-wrap">{item.text}</div>}
      </div>
    );
  }
  const json = item.text.trimStart().startsWith("{");
  return (
    <div className={cn("my-1 text-[12.5px] whitespace-pre-wrap", json && "font-mono text-[11.5px] text-ink-2")}>
      {json && !open ? (
        <button onClick={() => setOpen(true)} className="text-left">
          <span className="line-clamp-3">{item.text}</span>
          <span className="text-[11px] text-accent-2">structured output · show all</span>
        </button>
      ) : item.text}
    </div>
  );
}

const KIND_STYLE: Record<string, string> = {
  error: "bg-critical-soft text-critical", warning: "bg-warning-soft text-[#8a6100]",
  human: "bg-accent-soft text-accent", interrupt: "bg-warning-soft text-[#8a6100]", stage: "bg-ink text-white",
  report_ready: "bg-good-soft text-[#08791a]", scope_ready: "bg-good-soft text-[#08791a]",
  task_done: "bg-good-soft text-[#08791a]", reference: "bg-good-soft text-[#08791a]",
  supervisor: "bg-accent text-white", progress: "bg-accent-soft text-accent", board: "bg-accent-soft text-accent",
  user_question: "bg-warning-soft text-[#8a6100]", reference_rejected: "bg-warning-soft text-[#8a6100]",
  memory: "bg-[#efe7fb] text-[#6b3fb3]", guardrail: "bg-critical-soft text-critical",
  compaction: "bg-line-2 text-ink-2", task_closed: "bg-line-2 text-ink-2",
};

function EventLog({ events }: { events: CaseEvent[] }) {
  const [kind, setKind] = useState("");
  const [hideTools, setHideTools] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const kinds = useMemo(() => [...new Set(events.map((e) => e.kind))].sort(), [events]);
  const rows = events.filter((e) => (!kind || e.kind === kind) && (!hideTools || kind === "tool_call" || e.kind !== "tool_call"));
  useEffect(() => {
    if (stick.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [rows.length]);
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-line-2 px-4 py-1.5 text-[12px]">
        <Filter className="size-3.5 text-ink-3" />
        <Select value={kind} onChange={(e) => setKind(e.target.value)} className="h-7 text-[12px]">
          <option value="">All kinds</option>
          {kinds.map((k) => <option key={k} value={k}>{k}</option>)}
        </Select>
        <label className="flex items-center gap-1.5 text-ink-2">
          <input type="checkbox" checked={hideTools} onChange={(e) => setHideTools(e.target.checked)} /> hide tool calls
        </label>
        <span className="ml-auto text-ink-3">{rows.length} events</span>
      </div>
      <div ref={box} className="min-h-0 flex-1 overflow-y-auto px-2 py-1 font-mono text-[12px] scroll-thin"
           onScroll={(e) => { const t = e.currentTarget; stick.current = t.scrollHeight - t.scrollTop - t.clientHeight < 40; }}>
        {rows.map((e) => (
          <div key={e.id} className="flex items-start gap-2 rounded px-2 py-0.5 hover:bg-line-2">
            <span className="shrink-0 text-ink-3 tabular-nums">{fmtTime(e.ts)}</span>
            <span className={cn("shrink-0 rounded px-1 text-[11px]", KIND_STYLE[e.kind] ?? "bg-line-2 text-ink-2")}>{e.kind}</span>
            <span className="w-28 shrink-0 truncate text-ink-3" title={e.agent}>{e.agent}</span>
            <span className="min-w-0 flex-1 break-words font-sans text-[12.5px]">{e.message}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
