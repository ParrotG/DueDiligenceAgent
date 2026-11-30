import { useQuery } from "@tanstack/react-query";
import { GitCompare } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Badge, Empty, Select, Spinner, Switch } from "@/components/ui";

export function CompareView({ caseId }: { caseId: string }) {
  const reports = useQuery({ queryKey: ["reports", caseId], queryFn: () => api.reports(caseId) });
  const versions = (reports.data ?? []).filter((r) => r.files.html).map((r) => r.version);
  const [a, setA] = useState<number | undefined>();
  const [b, setB] = useState<number | undefined>();
  const va = a ?? versions.at(-2);
  const vb = b ?? versions.at(-1);
  const [changesOnly, setChangesOnly] = useState(true);
  const diff = useQuery({
    queryKey: ["diff", caseId, va, vb], enabled: va !== undefined && vb !== undefined && va !== vb,
    queryFn: () => api.diff(caseId, va!, vb!),
  });

  if (!reports.isLoading && versions.length < 2) {
    return <Empty icon={<GitCompare className="size-6" />} title="Nothing to compare yet">
      A second report version appears after you request a revision.</Empty>;
  }
  const rows = (diff.data?.blocks ?? []).filter((r) => !changesOnly || r.status !== "same");
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-line-2 bg-panel px-4 py-2 text-[12.5px]">
        <Select value={va ?? ""} onChange={(e) => setA(Number(e.target.value))} className="h-7 text-[12.5px]">
          {versions.map((v) => <option key={v} value={v}>v{v}</option>)}
        </Select>
        <span className="text-ink-3">→</span>
        <Select value={vb ?? ""} onChange={(e) => setB(Number(e.target.value))} className="h-7 text-[12.5px]">
          {versions.map((v) => <option key={v} value={v}>v{v}</option>)}
        </Select>
        {diff.data && (
          <div className="flex gap-1.5">
            <Badge className="bg-warning-soft text-[#8a6100]">{diff.data.stats.changed} changed</Badge>
            <Badge className="bg-good-soft text-[#08791a]">{diff.data.stats.added} added</Badge>
            <Badge className="bg-critical-soft text-critical">{diff.data.stats.removed} removed</Badge>
            <Badge>{diff.data.stats.same} unchanged</Badge>
          </div>
        )}
        <label className="ml-auto flex items-center gap-2 text-ink-2">
          <Switch checked={changesOnly} onChange={setChangesOnly} label="Changes only" /> Changes only
        </label>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 scroll-thin">
        {diff.isLoading && <Spinner />}
        {va === vb && <Empty title="Pick two different versions" />}
        <div className="mx-auto flex max-w-4xl flex-col gap-2">
          {rows.map((r) => (
            <div key={r.block} className={cn("rounded-md border bg-panel px-3 py-2",
                                             r.status === "changed" ? "border-warning/50" : r.status === "added" ? "border-good/40" :
                                               r.status === "removed" ? "border-critical/40" : "border-line-2")}>
              <div className="mb-1 flex items-center gap-1.5 text-[11.5px] text-ink-3">
                <span className="font-medium text-ink-2">{r.section || "—"}</span>
                <span>· {r.block}</span>
                {r.status !== "same" && <Badge className="ml-auto">{r.status}</Badge>}
              </div>
              <p className="text-[13px] leading-relaxed">
                {r.segments.map((s, i) => s.op === "eq" ? <span key={i}>{s.text} </span>
                  : s.op === "del" ? <del key={i} className="bg-critical-soft text-critical decoration-critical/60">{s.text}</del>
                  : <ins key={i} className="bg-good-soft text-[#08791a] no-underline">{s.text} </ins>)}
              </p>
            </div>
          ))}
          {diff.data && !rows.length && <Empty title="No differences" />}
        </div>
      </div>
    </div>
  );
}
