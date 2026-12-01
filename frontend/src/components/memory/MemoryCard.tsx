import { useQuery } from "@tanstack/react-query";
import { Brain } from "lucide-react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import { Badge, Button } from "../ui";
import { ProposalBox, RoleChips, scopeLabel, useCaseTitles } from "./LessonItem";

/** Right panel: lessons of this case that wait for the user's decision (does not block the run). */
export function MemoryCard({ caseId }: { caseId: string }) {
  const setMemoryOpen = useUi((s) => s.setMemoryOpen);
  const titles = useCaseTitles();
  const pending = useQuery({ queryKey: ["memory", caseId, "pending"], queryFn: () => api.lessonsPending(caseId) });
  const rows = pending.data ?? [];
  if (!rows.length) return null;
  return (
    <div className="bg-[#f6f1fd]/60 p-3">
      <div className="mb-2 flex items-center gap-2 text-[13.5px] font-semibold text-[#5b3596]">
        <Brain className="size-4" />Learned in this case
        <Badge className="ml-auto bg-[#efe7fb] text-[#6b3fb3]">does not block</Badge>
      </div>
      <div className="flex flex-col gap-2">
        {rows.map((l) => (
          <div key={l.id} className="rounded-md bg-panel p-2.5 text-[12.5px]">
            <div className="mb-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-ink-3">
              <span>{l.id}</span><span>{l.kind}</span><span>·</span><span>{scopeLabel(l, caseId, titles)}</span>
              <RoleChips roles={l.roles} />
            </div>
            <div className="font-medium">{l.text}</div>
            {l.why && <div className="text-[12px] text-ink-3">{l.why}</div>}
            <ProposalBox l={l} />
          </div>
        ))}
      </div>
      <Button size="sm" variant="ghost" className="mt-1.5" onClick={() => setMemoryOpen(true)}>Open memory</Button>
    </div>
  );
}
