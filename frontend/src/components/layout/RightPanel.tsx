import { useLiveCase, useUi } from "@/lib/store";
import { cn } from "@/lib/utils";
import { CheckpointCard } from "../interrupts/CheckpointCard";
import { CopilotPanel } from "../CopilotPanel";

export function RightPanel() {
  const caseId = useUi((s) => s.caseId);
  const live = useLiveCase(caseId);
  if (!caseId) {
    return <div className="flex h-full items-center justify-center px-6 text-center text-[12.5px] text-ink-3">
      Select or create a case to review checkpoints and talk to the case assistant.
    </div>;
  }
  const interrupt = live.state?.interrupt;
  return (
    <div className="flex h-full flex-col">
      {interrupt && (
        <div className={cn("shrink-0 overflow-y-auto border-b border-line scroll-thin",
                           interrupt.kind === "confirm_scope" ? "max-h-[85%]" : "max-h-[62%]")}>
          <CheckpointCard key={`${caseId}-${interrupt.id}`} caseId={caseId} interruptId={interrupt.id} kind={interrupt.kind} />
        </div>
      )}
      <div className="min-h-0 flex-1">
        <CopilotPanel key={caseId} caseId={caseId} />
      </div>
    </div>
  );
}
