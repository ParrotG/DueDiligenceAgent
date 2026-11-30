/**
 * Workflow connection: attaches to `POST /api/agui/workflow` with the official AG-UI client.
 *
 * One AG-UI run per attachment. While the case's background run is active the stream carries
 * stage steps, sub-agent windows (text / reasoning / tool calls) and persisted case events; it
 * ends with RUN_FINISHED (interrupt = a workflow checkpoint) when the background run stops.
 * The background run never depends on this connection.
 */
import { HttpAgent } from "@ag-ui/client";
import type { BaseEvent } from "@ag-ui/core";
import type { QueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { useLive, type Lane, type LaneItem, type LiveCase } from "./store";
import type { CaseEvent, CaseState } from "./types";

const MAX_LANES = 80;
const MAX_EVENTS = 4000;
const MAX_TEXT = 12000;

type AnyEvent = BaseEvent & Record<string, any>;

function patchLane(c: LiveCase, laneId: string | undefined, fn: (l: Lane) => Lane): LiveCase {
  if (!laneId || !c.lanes[laneId]) return c;
  return { ...c, lanes: { ...c.lanes, [laneId]: fn(c.lanes[laneId]) } };
}

function patchItem(l: Lane, id: string, fn: (i: LaneItem) => LaneItem): Lane {
  const idx = l.items.findIndex((i) => i.id === id);
  if (idx < 0) return l;
  const items = l.items.slice();
  items[idx] = fn(items[idx]);
  return { ...l, items };
}

function addEvents(c: LiveCase, rows: CaseEvent[]): LiveCase {
  if (!rows.length) return c;
  const seen = new Set(c.events.map((e) => e.id));
  const fresh = rows.filter((r) => !seen.has(r.id));
  if (!fresh.length) return c;
  const events = [...c.events, ...fresh].sort((a, b) => a.id - b.id).slice(-MAX_EVENTS);
  return { ...c, events, lastSeq: Math.max(c.lastSeq, ...fresh.map((r) => r.id)) };
}

/** Reduce one AG-UI event into the live case state. */
export function reduce(c: LiveCase, ev: AnyEvent): LiveCase {
  const sub: string | undefined = ev.subagentRunId;
  switch (ev.type) {
    case "STATE_SNAPSHOT":
      return { ...c, state: ev.snapshot as CaseState };
    case "STATE_DELTA": {
      if (!c.state) return c;
      const next: Record<string, unknown> = { ...c.state };
      for (const op of (ev.delta ?? []) as { op: string; path: string; value?: unknown }[]) {
        const key = op.path.split("/")[1];
        if (key && !op.path.slice(1).includes("/") && (op.op === "replace" || op.op === "add")) next[key] = op.value;
      }
      return { ...c, state: next as unknown as CaseState };
    }
    case "STEP_STARTED":
      return sub ? c : { ...c, step: ev.stepName };
    case "STEP_FINISHED":
      return sub ? c : { ...c, step: c.step === ev.stepName ? null : c.step };
    case "CUSTOM":
      if (ev.name === "case_event") return addEvents(c, [ev.value as CaseEvent]);
      return c;
    case "SUBAGENT_STARTED": {
      if (c.lanes[ev.subagentRunId]) return c;
      const meta = ev.metadata ?? {};
      const lane: Lane = {
        id: ev.subagentRunId, name: ev.name, role: meta.role ?? ev.name, taskId: meta.task_id ?? null,
        stage: meta.stage ?? ev.description ?? "", model: meta.model ?? "", status: "running",
        startedAt: ev.timestamp ?? Date.now(), items: [],
      };
      const laneOrder = [...c.laneOrder, lane.id];
      const lanes = { ...c.lanes, [lane.id]: lane };
      while (laneOrder.length > MAX_LANES) {
        const drop = laneOrder.findIndex((id) => lanes[id]?.status !== "running");
        if (drop < 0) break;
        delete lanes[laneOrder[drop]];
        laneOrder.splice(drop, 1);
      }
      return { ...c, lanes, laneOrder };
    }
    case "SUBAGENT_FINISHED":
      return patchLane(c, ev.subagentRunId, (l) => ({
        ...l, status: "done", endedAt: Date.now(), result: typeof ev.result === "string" ? ev.result : l.result,
        items: l.items.map((i) => (i.done ? i : { ...i, done: true })),
      }));
    case "SUBAGENT_ERROR":
      return patchLane(c, ev.subagentRunId, (l) => ({ ...l, status: "error", endedAt: Date.now(), error: ev.message }));
    case "TEXT_MESSAGE_START":
      return patchLane(c, sub, (l) => ({ ...l, items: [...l.items, { kind: "text", id: ev.messageId, text: "", done: false }] }));
    case "TEXT_MESSAGE_CONTENT":
      return patchLane(c, sub, (l) => patchItem(l, ev.messageId, (i) =>
        ({ ...i, text: ((i as any).text + ev.delta).slice(-MAX_TEXT) } as LaneItem)));
    case "TEXT_MESSAGE_END":
      return patchLane(c, sub, (l) => patchItem(l, ev.messageId, (i) => ({ ...i, done: true })));
    case "REASONING_MESSAGE_START":
      return patchLane(c, sub, (l) => ({ ...l, items: [...l.items, { kind: "reasoning", id: ev.messageId, text: "", done: false }] }));
    case "REASONING_MESSAGE_CONTENT":
      return patchLane(c, sub, (l) => patchItem(l, ev.messageId, (i) =>
        ({ ...i, text: ((i as any).text + ev.delta).slice(-MAX_TEXT) } as LaneItem)));
    case "REASONING_MESSAGE_END":
      return patchLane(c, sub, (l) => patchItem(l, ev.messageId, (i) => ({ ...i, done: true })));
    case "TOOL_CALL_START":
      return patchLane(c, sub, (l) => ({
        ...l, items: [...l.items, { kind: "tool", id: ev.toolCallId, name: ev.toolCallName, args: "", done: false }],
      }));
    case "TOOL_CALL_ARGS":
      return patchLane(c, sub, (l) => patchItem(l, ev.toolCallId, (i) =>
        ({ ...i, args: ((i as any).args + ev.delta).slice(0, MAX_TEXT) } as LaneItem)));
    case "TOOL_CALL_END":
      return patchLane(c, sub, (l) => patchItem(l, ev.toolCallId, (i) => ({ ...i, done: true })));
    case "TOOL_CALL_RESULT":
      return patchLane(c, sub, (l) => patchItem(l, ev.toolCallId, (i) =>
        ({ ...i, result: String(ev.content ?? "").slice(0, MAX_TEXT), done: true } as LaneItem)));
    default:
      return c;
  }
}

/** Query keys that change while a case runs (invalidated in batches). */
const LIVE_KEYS = ["cases", "case", "tasks", "findings", "evidence", "sources", "datapoints", "figures", "reports",
                   "brief", "plan", "interrupt", "usage", "annotations"];

class Connection {
  attached = false;
  closed = false;
  private agent: HttpAgent | null = null;
  private poll: ReturnType<typeof setInterval> | null = null;
  private flush: ReturnType<typeof setTimeout> | null = null;
  private pending: AnyEvent[] = [];
  private invalidateTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(public caseId: string, private qc: QueryClient) {}

  async open() {
    const id = this.caseId;
    const live = useLive.getState();
    if (!live.cases[id]?.events.length) {
      try {
        const [rows, state] = await Promise.all([api.events(id), api.caseState(id)]);
        live.update(id, (c) => ({ ...addEvents(c, rows), state }));
      } catch (e) {
        live.update(id, (c) => ({ ...c, connection: "error", error: String(e) }));
      }
    }
    if (this.closed) return;
    this.attach();
    this.poll = setInterval(() => this.check(), 4000);
  }

  close() {
    this.closed = true;
    if (this.poll) clearInterval(this.poll);
    this.agent?.abortRun();
    this.agent = null;
  }

  private async check() {
    if (this.attached || this.closed) return;
    try {
      const state = await api.caseState(this.caseId);
      useLive.getState().update(this.caseId, (c) => ({ ...c, state }));
      if (state.running) this.attach();
    } catch { /* offline: retry on the next tick */ }
  }

  /** Attach to the case stream; optional resume answer / start command. */
  async attach(params: { resume?: { interruptId: string; status: "resolved" | "cancelled"; payload?: unknown }[];
                         command?: "start" } = {}): Promise<{ ok: boolean; error?: string }> {
    if (this.closed) return { ok: false };
    if (this.attached && !params.resume && !params.command) return { ok: true };
    if (this.attached) this.agent?.abortRun();
    const id = this.caseId;
    const live = useLive.getState();
    const lastSeq = live.get(id).lastSeq;
    const agent = new HttpAgent({ url: "/api/agui/workflow", threadId: id });
    this.agent = agent;
    this.attached = true;
    live.update(id, (c) => ({ ...c, connection: "connecting", error: null }));
    let error: string | undefined;
    try {
      await agent.runAgent(
        { forwardedProps: { after_seq: lastSeq, ...(params.command ? { command: params.command } : {}) },
          resume: params.resume as any },
        {
          onEvent: ({ event }) => this.push(event as AnyEvent),
          onRunStartedEvent: () => { useLive.getState().update(id, (c) => ({ ...c, connection: "live" })); },
          onRunErrorEvent: ({ event }) => { error = (event as any).message; },
        },
      );
    } catch (e: any) {
      if (e?.name !== "AbortError") error = error ?? String(e?.message ?? e);
    }
    this.drain();
    if (this.agent === agent) {
      this.attached = false;
      this.agent = null;
    }
    useLive.getState().update(id, (c) => ({ ...c, connection: error ? "error" : "idle", error: error ?? null }));
    this.invalidate(true);
    // The stream ends when the run stops; if the case is still running (e.g. reconnect), re-attach.
    const state = useLive.getState().get(id).state;
    if (!this.closed && !error && state?.running) setTimeout(() => this.attach(), 500);
    return { ok: !error, error };
  }

  private push(ev: AnyEvent) {
    this.pending.push(ev);
    if (!this.flush) this.flush = setTimeout(() => this.drain(), 60);
    if (ev.type === "STATE_SNAPSHOT" || (ev.type === "CUSTOM" && ev.name === "case_event")) this.invalidate();
  }

  private drain() {
    if (this.flush) clearTimeout(this.flush);
    this.flush = null;
    const batch = this.pending;
    this.pending = [];
    if (!batch.length) return;
    useLive.getState().update(this.caseId, (c) => batch.reduce(reduce, c));
  }

  private invalidate(now = false) {
    const run = () => {
      this.invalidateTimer = null;
      for (const key of LIVE_KEYS) {
        this.qc.invalidateQueries({ queryKey: key === "cases" ? ["cases"] : [key, this.caseId] });
      }
    };
    if (now) {
      if (this.invalidateTimer) clearTimeout(this.invalidateTimer);
      run();
    } else if (!this.invalidateTimer) {
      this.invalidateTimer = setTimeout(run, 2500);
    }
  }
}

let current: Connection | null = null;

export function connect(caseId: string | null, qc: QueryClient) {
  if (current?.caseId === caseId && !current.closed) return current;
  current?.close();
  current = null;
  if (!caseId) return null;
  current = new Connection(caseId, qc);
  void current.open();
  return current;
}

export function connection(): Connection | null {
  return current;
}

/** Answer the open workflow checkpoint (AG-UI resume) and follow the run. */
export async function resumeCheckpoint(caseId: string, interruptId: number | string, payload: Record<string, unknown>) {
  const conn = current?.caseId === caseId ? current : null;
  if (!conn) throw new Error("not connected to this case");
  const res = await conn.attach({ resume: [{ interruptId: String(interruptId), status: "resolved", payload }] });
  if (!res.ok && res.error) throw new Error(res.error);
}

/** Re-queue failed / partial / skipped research tasks and follow the resumed run. */
export async function retryTasks(caseId: string) {
  await api.control(caseId, "retry_tasks");
  const conn = current?.caseId === caseId ? current : null;
  if (conn) void conn.attach();
}

export async function startCase(caseId: string) {
  const conn = current?.caseId === caseId ? current : null;
  if (!conn) throw new Error("not connected to this case");
  const res = await conn.attach({ command: "start" });
  if (!res.ok && res.error) throw new Error(res.error);
}
