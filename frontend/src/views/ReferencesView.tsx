import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Search } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import { cn, RELIABILITY } from "@/lib/utils";
import { Badge, Empty, Input, Segmented, Select, Spinner } from "@/components/ui";

type Sub = "references" | "sources";

/** The case's reference library ([n] with excerpts and assessments) and all archived sources. */
export function ReferencesView({ caseId }: { caseId: string }) {
  const [sub, setSub] = useState<Sub>("references");
  const [q, setQ] = useState("");
  const [rel, setRel] = useState("");
  const refs = useQuery({ queryKey: ["references", caseId], queryFn: () => api.references(caseId) });
  const sources = useQuery({ queryKey: ["sources", caseId], queryFn: () => api.sources(caseId) });
  const openDrawer = useUi((s) => s.openDrawer);
  const drawer = useUi((s) => s.drawer);
  const needle = q.trim().toLowerCase();
  const has = (...xs: (string | null | undefined)[]) => !needle || xs.some((x) => x?.toLowerCase().includes(needle));

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-line-2 bg-panel px-4 py-2">
        <Segmented value={sub} onChange={(v) => setSub(v)} options={[
          { value: "references", label: "References", count: refs.data?.length },
          { value: "sources", label: "Archived sources", count: sources.data?.length },
        ]} />
        <div className="relative ml-auto w-64">
          <Search className="pointer-events-none absolute top-2 left-2.5 size-3.5 text-ink-3" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" className="h-7 pl-7 text-[12.5px]" />
        </div>
        {sub === "references" && (
          <Select value={rel} onChange={(e) => setRel(e.target.value)} className="h-7 text-[12.5px]">
            <option value="">Any reliability</option>
            {Object.entries(RELIABILITY).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </Select>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-auto scroll-thin">
        {refs.isLoading && <div className="flex justify-center py-12"><Spinner /></div>}

        {sub === "references" && refs.data && (
          refs.data.length ? (
            <table className="w-full text-[12.5px]">
              <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
                <tr><th className="w-12 px-4 py-1.5 font-medium">#</th><th className="font-medium">Source and key excerpt</th>
                  <th className="w-36 font-medium">Reliability</th><th className="w-20 pr-4 font-medium">Excerpts</th></tr>
              </thead>
              <tbody>
                {refs.data.filter((r) => has(String(r.n), r.source?.title, r.source?.site, ...r.excerpts.map((e) => e.text),
                                              ...r.assessments.map((a) => a.text)) && (!rel || r.reliability === rel)).map((r) => {
                  const primary = r.assessments.map((a) => a.primary).filter((x) => x !== null).at(-1);
                  return (
                    <tr key={r.n} onClick={() => openDrawer({ type: "reference", n: r.n })}
                        className={cn("cursor-pointer border-t border-line-2 align-top hover:bg-accent-soft/50",
                                      drawer?.type === "reference" && drawer.n === r.n && "bg-accent-soft")}>
                      <td className="px-4 py-2 font-medium text-accent">[{r.n}]</td>
                      <td className="py-2 pr-3">
                        <div className="font-medium">{r.source?.title || r.source?.final_url}</div>
                        <div className="text-[11.5px] text-ink-3">
                          {r.source?.site} · {r.source?.tier.replace(/_/g, " ")} · {r.source?.published?.slice(0, 10) || "undated"}
                          {primary !== undefined && ` · ${primary ? "primary" : "secondary"}`}
                        </div>
                        {r.excerpts[0] && <div className="mt-0.5 line-clamp-2 text-ink-2 italic">“{r.excerpts[0].text}”</div>}
                      </td>
                      <td className="py-2"><Badge className={RELIABILITY[r.reliability]?.cls}>{RELIABILITY[r.reliability]?.label ?? r.reliability}</Badge></td>
                      <td className="py-2 pr-4 tabular-nums">{r.excerpts.length}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : <Empty title="No references yet">Research agents record the relevant passages of the sources they read, with an assessment of each source.</Empty>
        )}

        {sub === "sources" && sources.data && (
          <table className="w-full text-[12.5px]">
            <thead className="sticky top-0 z-10 bg-canvas text-left text-[11.5px] text-ink-3">
              <tr><th className="w-14 px-4 py-1.5 font-medium">ID</th><th className="font-medium">Title</th>
                <th className="w-32 font-medium">Tier</th><th className="w-24 font-medium">Published</th>
                <th className="w-14 font-medium">Cited</th><th className="w-10 pr-4" /></tr>
            </thead>
            <tbody>
              {sources.data.filter((s) => has(s.id, s.title, s.site, s.final_url)).map((s) => (
                <tr key={s.id} onClick={() => openDrawer({ type: "source", id: s.id })}
                    className="cursor-pointer border-t border-line-2 align-top hover:bg-accent-soft/50">
                  <td className="px-4 py-2 font-medium text-accent">{s.id}</td>
                  <td className="py-2 pr-3"><div className="line-clamp-2">{s.title || s.final_url}</div>
                    <div className="text-[11.5px] text-ink-3">{s.site} · {s.method}{s.pages ? ` · ${s.pages} pages` : ""}
                      {s.links ? ` · ${s.links} links` : ""} · {Math.round(s.chars / 1000)}k chars</div></td>
                  <td className="py-2"><Badge>{s.tier.replace(/_/g, " ")}</Badge>
                    {s.flags && <div className="mt-1"><Badge className="bg-critical-soft text-critical" title={`Guardrail: ${s.flags}`}>injection removed</Badge></div>}</td>
                  <td className="py-2 text-ink-2">{s.published?.slice(0, 10) ?? "–"}</td>
                  <td className="py-2 text-accent">{s.ref ? `[${s.ref}]` : ""}</td>
                  <td className="py-2 pr-4">
                    <a href={s.final_url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}
                       className="text-ink-3 hover:text-accent" title="Open the live page"><ExternalLink className="size-3.5" /></a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
