import { Activity, FileSearch, FileText, GitCompare, Image, LayoutDashboard, ListChecks, ShieldCheck } from "lucide-react";
import type { ReactNode } from "react";
import { useLiveCase, useUi, type MainTab } from "@/lib/store";
import { cn } from "@/lib/utils";
import { ActivityView } from "@/views/ActivityView";
import { CompareView } from "@/views/CompareView";
import { EvidenceDrawer } from "@/views/EvidenceDrawer";
import { EvidenceView } from "@/views/EvidenceView";
import { FiguresView } from "@/views/FiguresView";
import { OverviewView } from "@/views/OverviewView";
import { PlanView } from "@/views/PlanView";
import { ReportView } from "@/views/ReportView";
import { Button, Empty } from "../ui";

const TABS: { key: MainTab; label: string; icon: ReactNode }[] = [
  { key: "overview", label: "Overview", icon: <LayoutDashboard className="size-3.5" /> },
  { key: "activity", label: "Activity", icon: <Activity className="size-3.5" /> },
  { key: "plan", label: "Plan", icon: <ListChecks className="size-3.5" /> },
  { key: "evidence", label: "Evidence", icon: <FileSearch className="size-3.5" /> },
  { key: "figures", label: "Figures", icon: <Image className="size-3.5" /> },
  { key: "report", label: "Report", icon: <FileText className="size-3.5" /> },
  { key: "compare", label: "Compare", icon: <GitCompare className="size-3.5" /> },
];

export function MainPanel() {
  const caseId = useUi((s) => s.caseId);
  const tab = useUi((s) => s.tab);
  const setTab = useUi((s) => s.setTab);
  const drawer = useUi((s) => s.drawer);
  const setNewCaseOpen = useUi((s) => s.setNewCaseOpen);
  const live = useLiveCase(caseId);
  const lanesRunning = Object.values(live.lanes).filter((l) => l.status === "running").length;

  if (!caseId) {
    return (
      <div className="flex h-full items-center justify-center">
        <Empty icon={<ShieldCheck className="size-9 text-accent" strokeWidth={1.6} />} title="Preliminary due diligence, evidence first">
          <p className="mb-3">Agents scope the subject, research public sources, fact-check every finding against archived quotes
            and draft a report you review and annotate.</p>
          <Button variant="primary" onClick={() => setNewCaseOpen(true)}>Start a new investigation</Button>
        </Empty>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <nav className="flex shrink-0 items-center gap-0.5 border-b border-line bg-panel px-2">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => setTab(t.key)}
                  className={cn("relative flex items-center gap-1.5 px-3 py-2.5 text-[13px] font-medium transition-colors",
                                tab === t.key ? "text-accent" : "text-ink-2 hover:text-ink")}>
            {t.icon}{t.label}
            {t.key === "activity" && lanesRunning > 0 && (
              <span className="rounded-full bg-accent-2 px-1.5 text-[10.5px] text-white tabular-nums">{lanesRunning}</span>
            )}
            {t.key === "report" && live.state?.interrupt?.kind === "review_report" && (
              <span className="size-1.5 rounded-full bg-warning" />
            )}
            {tab === t.key && <span className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-accent" />}
          </button>
        ))}
      </nav>
      <div className="relative min-h-0 flex-1">
        <div className="h-full overflow-hidden">
          {tab === "overview" && <OverviewView caseId={caseId} />}
          {tab === "activity" && <ActivityView caseId={caseId} />}
          {tab === "plan" && <PlanView caseId={caseId} />}
          {tab === "evidence" && <EvidenceView caseId={caseId} />}
          {tab === "figures" && <FiguresView caseId={caseId} />}
          {tab === "report" && <ReportView caseId={caseId} />}
          {tab === "compare" && <CompareView caseId={caseId} />}
        </div>
        {drawer && <EvidenceDrawer caseId={caseId} focus={drawer} />}
      </div>
    </div>
  );
}
