import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Group, Panel, Separator } from "react-resizable-panels";
import { MainPanel } from "./components/layout/MainPanel";
import { RightPanel } from "./components/layout/RightPanel";
import { Sidebar } from "./components/layout/Sidebar";
import { TopBar } from "./components/layout/TopBar";
import { NewCaseDialog } from "./components/NewCaseDialog";
import { MemoryDialog } from "./components/memory/MemoryDialog";
import { SettingsDialog } from "./components/SettingsDialog";
import { connect } from "./lib/live";
import { useUi } from "./lib/store";

export default function App() {
  const caseId = useUi((s) => s.caseId);
  const qc = useQueryClient();

  useEffect(() => {
    connect(caseId, qc);
  }, [caseId, qc]);

  return (
    <div className="flex h-full flex-col">
      <TopBar />
      <Group orientation="horizontal" className="min-h-0 flex-1">
        <Panel id="left" defaultSize="18%" minSize="12%" maxSize="32%" className="bg-panel">
          <Sidebar />
        </Panel>
        <Separator />
        <Panel id="main" minSize="35%">
          <MainPanel />
        </Panel>
        <Separator />
        <Panel id="right" defaultSize="27%" minSize="18%" maxSize="45%" className="bg-panel">
          <RightPanel />
        </Panel>
      </Group>
      <NewCaseDialog />
      <SettingsDialog />
      <MemoryDialog />
    </div>
  );
}
