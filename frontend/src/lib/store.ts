import { create } from "zustand";
import type { CaseEvent, CaseState } from "./types";

export type MainTab = "overview" | "activity" | "board" | "references" | "figures" | "report" | "compare";

/** Something the reviewer is looking at; shown in the evidence drawer and passed to the assistant. */
export type Focus =
  | { type: "reference"; n: number }
  | { type: "source"; id: string; quote?: string }
  | { type: "claim"; id: string }
  | { type: "block"; id: string; version: number; text: string; section?: string }
  | { type: "annotation"; id: string }
  | { type: "figure"; id: string };

interface UiState {
  caseId: string | null;
  tab: MainTab;
  focus: Focus | null;
  drawer: Focus | null;          // reference drawer (reference / source)
  settingsOpen: boolean;
  memoryOpen: boolean;
  newCaseOpen: boolean;
  reportVersion: Record<string, number | undefined>;
  setCase: (id: string | null) => void;
  setTab: (tab: MainTab) => void;
  setFocus: (f: Focus | null) => void;
  openDrawer: (f: Focus | null) => void;
  setSettingsOpen: (v: boolean) => void;
  setMemoryOpen: (v: boolean) => void;
  setNewCaseOpen: (v: boolean) => void;
  setReportVersion: (caseId: string, v: number | undefined) => void;
}

export const useUi = create<UiState>((set) => ({
  caseId: localStorage.getItem("db.case") || null,
  tab: (["overview", "activity", "board", "references", "figures", "report", "compare"]
    .includes(localStorage.getItem("db.tab") ?? "") ? localStorage.getItem("db.tab") as MainTab : "overview"),
  focus: null,
  drawer: null,
  settingsOpen: false,
  memoryOpen: false,
  newCaseOpen: false,
  reportVersion: {},
  setCase: (id) => {
    if (id) localStorage.setItem("db.case", id);
    else localStorage.removeItem("db.case");
    set({ caseId: id, focus: null, drawer: null });
  },
  setTab: (tab) => {
    localStorage.setItem("db.tab", tab);
    set({ tab });
  },
  setFocus: (focus) => set({ focus }),
  openDrawer: (drawer) => set({ drawer, focus: drawer ?? null }),
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),
  setMemoryOpen: (memoryOpen) => set({ memoryOpen }),
  setNewCaseOpen: (newCaseOpen) => set({ newCaseOpen }),
  setReportVersion: (caseId, v) => set((s) => ({ reportVersion: { ...s.reportVersion, [caseId]: v } })),
}));

// ------------------------------------------------------------------ live workflow state

export type LaneItem =
  | { kind: "text"; id: string; text: string; done: boolean }
  | { kind: "reasoning"; id: string; text: string; done: boolean }
  | { kind: "tool"; id: string; name: string; args: string; result?: string; done: boolean };

export interface Lane {
  id: string;
  name: string;
  role: string;
  taskId: string | null;
  stage: string;
  model: string;
  status: "running" | "done" | "error";
  startedAt: number;
  endedAt?: number;
  items: LaneItem[];
  result?: string;
  error?: string;
}

export interface LiveCase {
  state: CaseState | null;
  events: CaseEvent[];
  lastSeq: number;
  lanes: Record<string, Lane>;
  laneOrder: string[];
  step: string | null;
  connection: "idle" | "connecting" | "live" | "error";
  error: string | null;
}

const empty = (): LiveCase => ({
  state: null, events: [], lastSeq: 0, lanes: {}, laneOrder: [], step: null, connection: "idle", error: null,
});

interface LiveStore {
  cases: Record<string, LiveCase>;
  get: (id: string) => LiveCase;
  update: (id: string, fn: (c: LiveCase) => LiveCase) => void;
  reset: (id: string) => void;
}

export const useLive = create<LiveStore>((set, getState) => ({
  cases: {},
  get: (id) => getState().cases[id] ?? empty(),
  update: (id, fn) => set((s) => ({ cases: { ...s.cases, [id]: fn(s.cases[id] ?? empty()) } })),
  reset: (id) => set((s) => ({ cases: { ...s.cases, [id]: empty() } })),
}));

export function useLiveCase(id: string | null): LiveCase {
  return useLive((s) => (id ? s.cases[id] : undefined)) ?? EMPTY;
}
const EMPTY = empty();
