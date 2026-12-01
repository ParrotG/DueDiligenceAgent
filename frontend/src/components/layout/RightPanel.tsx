import { useLiveCase, useUi } from "@/lib/store";
import { cn } from "@/lib/utils";
import { AgentQuestionsCard } from "../interrupts/AgentQuestionsCard";
import { CheckpointCard } from "../interrupts/CheckpointCard";
import { CopilotPanel } from "../CopilotPanel";
import { MemoryCard } from "../memory/MemoryCard";

export function RightPanel() {
  const caseId = useUi((s) => s.caseId);
  const live = useLiveCase(caseId);
  if (!caseId) {
    return <div className="flex h-full items-center justify-center px-6 text-center text-[12.5px] text-ink-3">
      Select or create a case to review checkpoints and talk to the case assistant.
    </div>;
  }
  const interrupt = live.state?.interrupt;
  const questions = live.state?.user_questions ?? [];
  const lessons = live.state?.memory_pending ?? 0;
  return (
    <div className="flex h-full flex-col">
      {(interrupt || questions.length > 0 || lessons > 0) && (
        <div className={cn("shrink-0 overflow-y-auto border-b border-line scroll-thin",
                           interrupt?.kind === "confirm_scope" ? "max-h-[85%]" : "max-h-[62%]")}>
          {interrupt && (
            <CheckpointCard key={`${caseId}-${interrupt.id}`} caseId={caseId} interruptId={interrupt.id} kind={interrupt.kind} />
          )}
          {questions.length > 0 && (
            <div className={cn(interrupt && "border-t border-line")}>
              <AgentQuestionsCard caseId={caseId} questions={questions} />
            </div>
          )}
          {lessons > 0 && (
            <div className={cn((interrupt || questions.length > 0) && "border-t border-line")}>
              <MemoryCard caseId={caseId} />
            </div>
          )}
        </div>
      )}
      <div className="min-h-0 flex-1">
        <CopilotPanel key={caseId} caseId={caseId} />
      </div>
    </div>
  );
}
