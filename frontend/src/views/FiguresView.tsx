import { useQuery } from "@tanstack/react-query";
import { ImageOff, MessageSquarePlus } from "lucide-react";
import { useState } from "react";
import { api, fileUrl } from "@/lib/api";
import { useUi } from "@/lib/store";
import { cn, humanize } from "@/lib/utils";
import { Badge, Button, Empty, Segmented, Select, Spinner } from "@/components/ui";

export function FiguresView({ caseId }: { caseId: string }) {
  const reports = useQuery({ queryKey: ["reports", caseId], queryFn: () => api.reports(caseId) });
  const versions = reports.data?.map((r) => r.version) ?? [];
  const [picked, setPicked] = useState<number | undefined>();
  const version = picked ?? versions.at(-1);
  const [filter, setFilter] = useState<"selected" | "all">("selected");
  const figures = useQuery({
    queryKey: ["figures", caseId, version], enabled: version !== undefined, queryFn: () => api.figures(caseId, version),
  });
  const setTab = useUi((s) => s.setTab);
  const setFocus = useUi((s) => s.setFocus);
  const rows = (figures.data ?? []).filter((f) => filter === "all" || f.status === "selected")
    .sort((a, b) => (a.status === "selected" ? 0 : 1) - (b.status === "selected" ? 0 : 1) || a.order - b.order);

  if (!reports.isLoading && !versions.length) {
    return <Empty icon={<ImageOff className="size-6" />} title="No figures yet">Figures are drawn after the report is written.</Empty>;
  }
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-line-2 bg-panel px-4 py-2">
        <Select value={version ?? ""} onChange={(e) => setPicked(Number(e.target.value))} className="h-7 text-[12.5px]">
          {versions.map((v) => <option key={v} value={v}>Report v{v}</option>)}
        </Select>
        <Segmented value={filter} onChange={setFilter} options={[
          { value: "selected", label: "In report", count: figures.data?.filter((f) => f.status === "selected").length },
          { value: "all", label: "All drafts", count: figures.data?.length },
        ]} />
        <span className="ml-auto text-[12px] text-ink-3">Figure feedback goes through report annotations (kind “figure”).</span>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 scroll-thin">
        {figures.isLoading && <Spinner />}
        <div className="grid gap-4 lg:grid-cols-2">
          {rows.map((f) => (
            <figure key={f.id} className={cn("flex flex-col overflow-hidden rounded-lg border bg-panel",
                                              f.status === "selected" ? "border-line" : "border-dashed border-line opacity-80")}>
              <div className="flex items-center gap-1.5 border-b border-line-2 px-3 py-1.5 text-[12px]">
                <span className="font-semibold text-accent">{f.id}</span>
                <Badge>{humanize(f.kind)}</Badge>
                <Badge className={f.status === "selected" ? "bg-good-soft text-[#08791a]" : f.status === "rejected" ? "bg-critical-soft text-critical" : ""}>
                  {f.status}
                </Badge>
                {f.origin !== "generated" && <Badge>{f.origin}</Badge>}
                <span className="ml-auto truncate text-ink-3" title={f.section}>{f.section && `→ ${f.section}`}</span>
              </div>
              <a href={fileUrl(caseId, f.path)} target="_blank" rel="noreferrer" className="flex min-h-40 items-center justify-center bg-white p-2">
                <img src={fileUrl(caseId, f.path)} alt={f.alt_text || f.title} loading="lazy" className="max-h-80 max-w-full object-contain" />
              </a>
              <figcaption className="flex flex-col gap-1 border-t border-line-2 px-3 py-2 text-[12.5px]">
                <div className="font-medium">{f.title}</div>
                {f.caption && <div className="text-ink-2">{f.caption}</div>}
                {f.review && <div className="line-clamp-4 rounded bg-canvas px-2 py-1 text-[12px] text-ink-2"><b>Review:</b> {f.review}</div>}
                <div className="flex items-center gap-2 text-[11.5px] text-ink-3">
                  {[...f.datapoint_ids, ...f.finding_ids].slice(0, 8).join(" ")}
                  {f.status === "selected" && (
                    <Button size="sm" variant="ghost" className="ml-auto" onClick={() => { setFocus({ type: "figure", id: f.id }); setTab("report"); }}>
                      <MessageSquarePlus className="size-3.5" /> Annotate in report
                    </Button>
                  )}
                </div>
              </figcaption>
            </figure>
          ))}
        </div>
      </div>
    </div>
  );
}
