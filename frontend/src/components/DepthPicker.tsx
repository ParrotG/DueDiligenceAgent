import { useQuery } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { api } from "@/lib/api";
import { cn, fmtTokens } from "@/lib/utils";
import { Input } from "./ui";

const DEPTH_HELP: Record<string, string> = {
  quick: "a first screening",
  standard: "balanced",
  deep: "thorough, more tasks and reviews",
};

export interface DepthValue {
  depth: string;
  budget: number;      // tokens, 0 = unlimited
}

/** Investigation depth preset + token budget, with the preset's typical token use. */
export function DepthPicker({ value, onChange, compact = false }: {
  value: DepthValue; onChange: (v: DepthValue) => void; compact?: boolean;
}) {
  const depths = useQuery({ queryKey: ["depths"], queryFn: api.depths, staleTime: 60_000 });
  const presets = depths.data?.presets ?? {};
  const names = Object.keys(presets).length ? Object.keys(presets) : ["quick", "standard", "deep"];
  const millions = value.budget ? +(value.budget / 1_000_000).toFixed(2) : 0;
  return (
    <div className={cn("flex flex-col gap-2 rounded-md border border-line-2 bg-canvas px-3 py-2.5", compact && "py-2")}>
      <div className="flex items-center gap-1.5 text-[12.5px] font-medium">
        <Gauge className="size-3.5 text-ink-3" /> Depth and budget
      </div>
      <div className="flex flex-wrap gap-1.5">
        {names.map((name) => {
          const p = presets[name];
          const on = value.depth === name;
          return (
            <button key={name} type="button" onClick={() => onChange({ ...value, depth: name })}
                    className={cn("rounded-md border px-2.5 py-1.5 text-left text-[12px]",
                                  on ? "border-accent bg-accent-soft text-accent" : "border-line text-ink-2 hover:bg-line-2")}>
              <span className="font-medium capitalize">{name}</span>
              <span className="block text-[11px] text-ink-3">
                {DEPTH_HELP[name] ?? ""}{p ? ` · ~${p.max_research_tasks} tasks · ~${fmtTokens(p.estimate_tokens)}` : ""}
              </span>
            </button>
          );
        })}
      </div>
      <label className="flex items-center gap-2 text-[12px] text-ink-2">
        Token budget
        <Input type="number" min={0} step={0.5} value={millions} className="h-7 w-24 text-[12px]"
               onChange={(e) => onChange({ ...value, budget: Math.max(0, Math.round(Number(e.target.value || 0) * 1_000_000)) })} />
        <span className="text-ink-3">million tokens{value.budget ? "" : " (0 = unlimited)"}</span>
      </label>
      {!compact && (
        <span className="text-[11.5px] text-ink-3">
          With a budget, no new research is dispatched at {Math.round((depths.data?.budget_wrap_up ?? 0.8) * 100)} % and
          the report is written from the evidence gathered when it is used up. The budget is a reference that steers
          the research, not an exact cap: the report and later revisions still run. You can also wrap up at any time.
        </span>
      )}
    </div>
  );
}
