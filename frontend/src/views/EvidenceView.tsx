import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Flag, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import { cn, FINDING_STATUS, SEVERITY } from "@/lib/utils";
import { Badge, Empty, Input, Segmented, Select, Spinner } from "@/components/ui";

type Sub = "findings" | "evidence" | "sources" | "datapoints";

export function EvidenceView({ caseId }: { caseId: string }) {
  const [sub, setSub] = useState<Sub>("findings");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const findings = useQuery({ queryKey: ["findings", caseId], queryFn: () => api.findings(caseId) });
  const evidence = useQuery({ queryKey: ["evidence", caseId], queryFn: () => api.evidence(caseId) });
  const sources = useQuery({ queryKey: ["sources", caseId], queryFn: () => api.sources(caseId) });
  const datapoints = useQuery({ queryKey: ["datapoints", caseId], queryFn: () => api.datapoints(caseId) });
  const openDrawer = useUi((s) => s.openDrawer);
  const drawer = useUi((s) => s.drawer);
  const needle = q.trim().toLowerCase();
  const has = (...xs: (string | null | undefined)[]) => !needle || xs.some((x) => x?.toLowerCase().includes(needle));

  const srcById = useMemo(() => Object.fromEntries((sources.data ?? []).map((s) => [s.id, s])), [sources.data]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-line-2 bg-panel px-4 py-2">
        <Segmented value={sub} onChange={(v) => { setSub(v); setStatus(""); }} options={[
          { value: "findings", label: "Findings", count: findings.data?.length },
          { value: "evidence", label: "Quotes", count: evidence.data?.length },
          { value: "sources", label: "Sources", count: sources.data?.length },
          { value: "datapoints", label: "Data", count: datapoints.data?.length },
        ]} />
        <div className="relative ml-auto w-64">
          <Search className="pointer-events-none absolute top-2 left-2.5 size-3.5 text-ink-3" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" className="h-7 pl-7 text-[12.5px]" />
        </div>
        {sub === "findings" && (
          <Select value={status} onChange={(e) => setStatus(e.target.value)} className="h-7 text-[12.5px]">
            <option value="">All statuses</option>
            {Object.entries(FINDING_STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
            <option value="risk">Risk-flagged</option>
          </Select>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-auto scroll-thin">
        {findings.isLoading && <div className="flex justify-center py-12"><Spinner /></div>}

        {sub === "findings" && findings.data && (
          findings.data.length ? (
            <table className="w-full text-[12.5px]">
              <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
                <tr><th className="w-14 px-4 py-1.5 font-medium">ID</th><th className="font-medium">Statement</th>
                  <th className="w-24 font-medium">Status</th><th className="w-20 font-medium">Significance</th>
                  <th className="w-14 font-medium">Task</th><th className="w-20 pr-4 font-medium">Evidence</th></tr>
              </thead>
              <tbody>
                {findings.data.filter((f) => has(f.id, f.statement) &&
                  (!status || (status === "risk" ? f.risk_flag : f.status === status))).map((f) => (
                  <tr key={f.id} onClick={() => openDrawer({ type: "finding", id: f.id })}
                      className={cn("cursor-pointer border-t border-line-2 align-top hover:bg-accent-soft/50",
                                    drawer?.type === "finding" && drawer.id === f.id && "bg-accent-soft")}>
                    <td className="px-4 py-2 font-medium text-accent">{f.id}</td>
                    <td className="py-2 pr-3">
                      <span className="line-clamp-3">{f.statement}</span>
                      <span className="text-[11px] text-ink-3">{f.kind}{f.risk_flag && <Flag className="ml-1 inline size-3 text-critical" />}</span>
                    </td>
                    <td className="py-2"><Badge className={FINDING_STATUS[f.status]?.cls}>{FINDING_STATUS[f.status]?.label ?? f.status}</Badge></td>
                    <td className="py-2"><Badge className={SEVERITY[f.significance]?.cls}>{f.significance}</Badge></td>
                    <td className="py-2 text-ink-3">{f.task_id}</td>
                    <td className="py-2 pr-4 text-ink-2">{f.evidence_ids.join(" ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty title="No findings yet">Findings appear as researchers record verified evidence.</Empty>
        )}

        {sub === "evidence" && evidence.data && (
          <table className="w-full text-[12.5px]">
            <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
              <tr><th className="w-14 px-4 py-1.5 font-medium">ID</th><th className="font-medium">Verbatim quote</th>
                <th className="w-48 font-medium">Source</th><th className="w-14 pr-4 font-medium">Task</th></tr>
            </thead>
            <tbody>
              {evidence.data.filter((e) => has(e.id, e.quote, e.source_id, srcById[e.source_id]?.site)).map((e) => (
                <tr key={e.id} onClick={() => openDrawer({ type: "source", id: e.source_id, quote: e.quote })}
                    className="cursor-pointer border-t border-line-2 align-top hover:bg-accent-soft/50">
                  <td className="px-4 py-2 font-medium text-accent">{e.id}</td>
                  <td className="py-2 pr-3"><span className="line-clamp-3 italic">“{e.quote}”</span></td>
                  <td className="py-2 pr-2 text-ink-2"><span className="font-medium">{e.source_id}</span> {srcById[e.source_id]?.site}</td>
                  <td className="py-2 pr-4 text-ink-3">{e.task_id}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {sub === "sources" && sources.data && (
          <table className="w-full text-[12.5px]">
            <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
              <tr><th className="w-14 px-4 py-1.5 font-medium">ID</th><th className="font-medium">Title</th>
                <th className="w-32 font-medium">Tier</th><th className="w-24 font-medium">Published</th>
                <th className="w-16 font-medium">Quotes</th><th className="w-10 pr-4" /></tr>
            </thead>
            <tbody>
              {sources.data.filter((s) => has(s.id, s.title, s.site, s.final_url)).map((s) => (
                <tr key={s.id} onClick={() => openDrawer({ type: "source", id: s.id })}
                    className="cursor-pointer border-t border-line-2 align-top hover:bg-accent-soft/50">
                  <td className="px-4 py-2 font-medium text-accent">{s.id}</td>
                  <td className="py-2 pr-3"><div className="line-clamp-2">{s.title || s.final_url}</div>
                    <div className="text-[11.5px] text-ink-3">{s.site} · {s.method} · {Math.round(s.chars / 1000)}k chars</div></td>
                  <td className="py-2"><Badge>{s.tier.replace(/_/g, " ")}</Badge></td>
                  <td className="py-2 text-ink-2">{s.published?.slice(0, 10) ?? "–"}</td>
                  <td className="py-2 tabular-nums">{s.evidence_count}</td>
                  <td className="py-2 pr-4">
                    <a href={s.final_url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}
                       className="text-ink-3 hover:text-accent" title="Open the live page"><ExternalLink className="size-3.5" /></a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {sub === "datapoints" && datapoints.data && (
          datapoints.data.length ? (
            <table className="w-full text-[12.5px]">
              <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
                <tr><th className="w-14 px-4 py-1.5 font-medium">ID</th><th className="font-medium">Metric</th>
                  <th className="font-medium">Period</th><th className="text-right font-medium">Value</th>
                  <th className="w-20 pl-4 font-medium">Unit</th><th className="w-20 pr-4 font-medium">Evidence</th></tr>
              </thead>
              <tbody className="tabular-nums">
                {datapoints.data.filter((d) => has(d.id, d.metric, d.entity, d.period)).map((d) => (
                  <tr key={d.id} className="border-t border-line-2">
                    <td className="px-4 py-1.5 font-medium text-accent">{d.id}</td>
                    <td>{d.metric}{d.entity && <span className="text-ink-3"> · {d.entity}</span>}</td>
                    <td>{d.period}</td>
                    <td className="text-right">{d.value.toLocaleString()}</td>
                    <td className="pl-4 text-ink-2">{d.unit}</td>
                    <td className="pr-4"><button className="text-accent-2 hover:underline" onClick={() => {
                      const ev = evidence.data?.find((e) => e.id === d.evidence_id);
                      if (ev) openDrawer({ type: "source", id: ev.source_id, quote: ev.quote });
                    }}>{d.evidence_id}</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty title="No quantitative datapoints">Researchers record figures (revenue, debt…) only when the number appears verbatim in a quote.</Empty>
        )}
      </div>
    </div>
  );
}
