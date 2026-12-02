import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useUi } from "@/lib/store";
import { DepthPicker, type DepthValue } from "./DepthPicker";
import { Button, Dialog, ErrorNote, Switch, Textarea } from "./ui";

const EXAMPLES = [
  "Due diligence on Hyflux Ltd, focusing on the 2018 debt restructuring and creditor outcomes",
  "Pre-contract screening of Sembcorp Industries as a potential utilities supplier",
];

export function NewCaseDialog() {
  const open = useUi((s) => s.newCaseOpen);
  const setOpen = useUi((s) => s.setNewCaseOpen);
  const setCase = useUi((s) => s.setCase);
  const setTab = useUi((s) => s.setTab);
  const qc = useQueryClient();
  const [request, setRequest] = useState("");
  const [auto, setAuto] = useState(false);
  const defaults = useQuery({ queryKey: ["depths"], queryFn: api.depths, staleTime: 60_000 });
  const [depth, setDepth] = useState<DepthValue | null>(null);
  useEffect(() => {
    if (!depth && defaults.data) setDepth({ depth: defaults.data.default, budget: defaults.data.token_budget });
  }, [defaults.data, depth]);

  const create = useMutation({
    mutationFn: () => api.createCase(request.trim(), auto, depth?.depth, depth?.budget),
    onSuccess: (c) => {
      qc.invalidateQueries({ queryKey: ["cases"] });
      setCase(c.id);
      setTab("activity");
      setOpen(false);
      setRequest("");
    },
  });
  const outOfScope = create.error instanceof ApiError && create.error.status === 422;  // request rejected by validation

  return (
    <Dialog open={open} onOpenChange={(v) => { setOpen(v); create.reset(); }} title="New investigation"
            description="Name the organisation and what the investigation is for. The clarify agent scopes the subject and proposes the questions to answer."
            footer={<>
              <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
              <Button variant="primary" disabled={request.trim().length < 3} loading={create.isPending}
                      onClick={() => create.mutate()}>Start investigation</Button>
            </>}>
      <div className="flex flex-col gap-3 px-5 py-4">
        <Textarea rows={4} autoFocus value={request} onChange={(e) => setRequest(e.target.value)}
                  placeholder="e.g. Due diligence on <company>, focusing on litigation and ownership"
                  onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) create.mutate(); }} />
        <div className="flex flex-wrap gap-1.5">
          {EXAMPLES.map((x) => (
            <button key={x} onClick={() => setRequest(x)}
                    className="rounded-full border border-line px-2.5 py-1 text-left text-[12px] text-ink-2 hover:border-accent-2 hover:text-accent">
              {x}
            </button>
          ))}
        </div>
        {depth && <DepthPicker value={depth} onChange={setDepth} />}
        <label className="flex items-start gap-3 rounded-md border border-line-2 bg-canvas px-3 py-2.5">
          <Switch checked={auto} onChange={setAuto} label="Run without checkpoints" />
          <span className="text-[12.5px]">
            <span className="font-medium">Run without checkpoints</span>
            <span className="block text-ink-2">Accept the proposed questions and the report without stopping. You can still annotate the final report and request a revision.</span>
          </span>
        </label>
        {outOfScope ? (
          <div className="rounded-md border border-warning/40 bg-warning-soft px-3 py-2 text-[12.5px] text-[#6d4d00]">
            {(create.error as ApiError).message}
          </div>
        ) : <ErrorNote error={create.error} />}
      </div>
    </Dialog>
  );
}
