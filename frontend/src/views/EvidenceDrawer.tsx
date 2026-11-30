import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Background, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ExternalLink, Gavel, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useUi, type Focus } from "@/lib/store";
import type { Evidence, Finding, Source } from "@/lib/types";
import { cn, FINDING_STATUS, SEVERITY } from "@/lib/utils";
import { Badge, Button, ErrorNote, Select, Spinner, Textarea } from "@/components/ui";

export function EvidenceDrawer({ caseId, focus }: { caseId: string; focus: Focus }) {
  const openDrawer = useUi((s) => s.openDrawer);
  return (
    <aside className="absolute inset-y-0 right-0 z-20 flex w-[min(520px,92%)] flex-col border-l border-line bg-panel shadow-2xl">
      <div className="flex items-center justify-between border-b border-line-2 px-4 py-2">
        <span className="text-[12px] font-semibold tracking-wide text-ink-2 uppercase">
          {focus.type === "finding" ? "Finding" : "Source"} {focus.id}
        </span>
        <Button variant="ghost" size="icon" aria-label="Close" onClick={() => openDrawer(null)}><X className="size-4" /></Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto scroll-thin">
        {focus.type === "finding" && <FindingDetail caseId={caseId} id={focus.id} />}
        {focus.type === "source" && <SourceDetail caseId={caseId} id={focus.id} quote={focus.quote} />}
      </div>
    </aside>
  );
}

function FindingDetail({ caseId, id }: { caseId: string; id: string }) {
  const findings = useQuery({ queryKey: ["findings", caseId], queryFn: () => api.findings(caseId) });
  const evidence = useQuery({ queryKey: ["evidence", caseId], queryFn: () => api.evidence(caseId) });
  const sources = useQuery({ queryKey: ["sources", caseId], queryFn: () => api.sources(caseId) });
  const datapoints = useQuery({ queryKey: ["datapoints", caseId], queryFn: () => api.datapoints(caseId) });
  const figures = useQuery({ queryKey: ["figures", caseId, "all"], queryFn: () => api.figures(caseId) });
  const openDrawer = useUi((s) => s.openDrawer);
  const f = findings.data?.find((x) => x.id === id);
  if (!f) return <div className="flex justify-center py-12"><Spinner /></div>;
  const evs = (evidence.data ?? []).filter((e) => f.evidence_ids.includes(e.id));
  const srcs = Object.fromEntries((sources.data ?? []).map((s) => [s.id, s]));
  const dps = (datapoints.data ?? []).filter((d) => f.evidence_ids.includes(d.evidence_id));
  const figs = (figures.data ?? []).filter((g) => g.status === "selected" && g.finding_ids.includes(f.id));

  return (
    <div className="flex flex-col gap-3 p-4">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge className={FINDING_STATUS[f.status]?.cls}>{FINDING_STATUS[f.status]?.label ?? f.status}</Badge>
        <Badge className={SEVERITY[f.significance]?.cls}>significance {f.significance}</Badge>
        <Badge>confidence {f.confidence}</Badge>
        <Badge>{f.kind}</Badge>
        {f.risk_flag && <Badge className="bg-critical-soft text-critical">risk flag</Badge>}
        <Badge>task {f.task_id}</Badge>
      </div>
      <p className="text-[14px] leading-relaxed">{f.statement}</p>
      {f.verifier_note && (
        <div className="rounded-md bg-canvas px-3 py-2 text-[12.5px] text-ink-2"><b className="text-ink">Fact-check:</b> {f.verifier_note}</div>
      )}
      <ChainGraph finding={f} evidence={evs} sources={srcs} datapoints={dps.map((d) => d.id)} figures={figs.map((g) => g.id)} />
      <div className="text-[11.5px] font-semibold tracking-wide text-ink-3 uppercase">Verified quotes</div>
      {evs.map((e) => (
        <button key={e.id} onClick={() => openDrawer({ type: "source", id: e.source_id, quote: e.quote })}
                className="rounded-md border border-line px-3 py-2 text-left hover:border-accent-2/60">
          <div className="mb-1 flex items-center gap-1.5 text-[11.5px] text-ink-3">
            <span className="font-medium text-accent">{e.id}</span>·<span className="font-medium">{e.source_id}</span>
            <span className="truncate">{srcs[e.source_id]?.site} · {srcs[e.source_id]?.tier?.replace(/_/g, " ")}</span>
          </div>
          <div className="text-[12.5px] italic">“{e.quote}”</div>
        </button>
      ))}
      <Verdict caseId={caseId} f={f} />
    </div>
  );
}

function ChainGraph({ finding, evidence, sources, datapoints, figures }: {
  finding: Finding; evidence: Evidence[]; sources: Record<string, Source>; datapoints: string[]; figures: string[];
}) {
  const { nodes, edges } = useMemo(() => {
    const nodes: Node[] = [];
    const edges: Edge[] = [];
    const style = (bg: string, fg = "#191919") => ({ background: bg, color: fg, border: "1px solid #d5d9e0", borderRadius: 6,
                                                   fontSize: 11, padding: "3px 6px", width: "auto" });
    const srcIds = [...new Set(evidence.map((e) => e.source_id))];
    const rows = Math.max(evidence.length, srcIds.length, 1);
    nodes.push({ id: finding.id, position: { x: 0, y: (rows - 1) * 22 }, data: { label: finding.id },
                 style: style("#0e3d7e", "#fff") });
    evidence.forEach((e, i) => {
      nodes.push({ id: e.id, position: { x: 110, y: i * 44 }, data: { label: e.id }, style: style("#eaf2fd") });
      edges.push({ id: `${finding.id}-${e.id}`, source: finding.id, target: e.id });
      edges.push({ id: `${e.id}-${e.source_id}`, source: e.id, target: e.source_id });
    });
    srcIds.forEach((s, i) => nodes.push({ id: s, position: { x: 220, y: i * 44 }, data: { label: `${s} ${sources[s]?.site ?? ""}`.trim() },
                                           style: style("#f6f8fb") }));
    [...datapoints, ...figures].forEach((x, i) => {
      nodes.push({ id: x, position: { x: -110, y: i * 44 }, data: { label: x }, style: style(x.startsWith("G") ? "#e7f7ea" : "#fff7e0") });
      edges.push({ id: `${x}-${finding.id}`, source: x, target: finding.id });
    });
    return { nodes, edges };
  }, [finding, evidence, sources, datapoints, figures]);
  const height = Math.min(220, Math.max(90, Math.max(evidence.length, datapoints.length + figures.length) * 44 + 30));
  return (
    <div className="rounded-md border border-line" style={{ height }}>
      <ReactFlow nodes={nodes} edges={edges} fitView fitViewOptions={{ padding: 0.3, maxZoom: 1 }} maxZoom={1.2} proOptions={{ hideAttribution: true }}
                 nodesDraggable={false} nodesConnectable={false} zoomOnScroll={false} panOnDrag={false} preventScrolling={false}>
        <Background gap={16} size={0.6} color="#e4e6ea" />
      </ReactFlow>
    </div>
  );
}

function Verdict({ caseId, f }: { caseId: string; f: Finding }) {
  const [status, setStatus] = useState(f.status === "pending" ? "supported" : f.status);
  const [note, setNote] = useState("");
  const qc = useQueryClient();
  const judge = useMutation({
    mutationFn: () => api.judgeFinding(caseId, f.id, status, note),
    onSuccess: () => { setNote(""); qc.invalidateQueries({ queryKey: ["findings", caseId] }); },
  });
  return (
    <div className="mt-1 rounded-md border border-line-2 bg-canvas p-3">
      <div className="mb-2 flex items-center gap-1.5 text-[12.5px] font-medium"><Gavel className="size-3.5" /> Reviewer verdict</div>
      <div className="flex gap-2">
        <Select value={status} onChange={(e) => setStatus(e.target.value)} className="h-7 text-[12.5px]">
          {["supported", "partial", "unsupported", "contradicted"].map((s) => <option key={s} value={s}>{s}</option>)}
        </Select>
        <Button size="sm" variant="outline" loading={judge.isPending} onClick={() => judge.mutate()}>Apply</Button>
      </div>
      <Textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} className="mt-2 text-[12.5px]"
                placeholder="Why (optional). Unsupported / contradicted findings are excluded from the next report version." />
      <ErrorNote error={judge.error} />
    </div>
  );
}

function SourceDetail({ caseId, id, quote }: { caseId: string; id: string; quote?: string }) {
  const sources = useQuery({ queryKey: ["sources", caseId], queryFn: () => api.sources(caseId) });
  const evidence = useQuery({ queryKey: ["evidence", caseId], queryFn: () => api.evidence(caseId) });
  const text = useQuery({ queryKey: ["source-text", caseId, id], queryFn: () => api.sourceText(caseId, id), staleTime: Infinity });
  const s = sources.data?.find((x) => x.id === id);
  const quotes = (evidence.data ?? []).filter((e) => e.source_id === id);
  const target = useRef<HTMLElement | null>(null);
  const parts = useMemo(() => highlight(text.data ?? "", quotes, quote), [text.data, quotes, quote]);

  useEffect(() => {
    const el = document.querySelector<HTMLElement>("[data-target-quote='1']") ?? document.querySelector<HTMLElement>("mark.src-hit");
    target.current = el;
    el?.scrollIntoView({ block: "center" });
  }, [parts]);

  if (!s) return <div className="flex justify-center py-12"><Spinner /></div>;
  return (
    <div className="flex flex-col gap-2 p-4">
      <div className="text-[14px] font-medium leading-snug">{s.title || s.final_url}</div>
      <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink-2">
        <Badge>{s.tier.replace(/_/g, " ")}</Badge><span>{s.site}</span>
        {s.published && <span>· published {s.published.slice(0, 10)}</span>}
        <span>· archived {s.fetched_at.slice(0, 10)}</span>
        <a href={s.final_url} target="_blank" rel="noreferrer" className="ml-auto inline-flex items-center gap-1 text-accent-2 hover:underline">
          live page <ExternalLink className="size-3" />
        </a>
      </div>
      <div className="text-[11.5px] text-ink-3">Archived text ({quotes.length} verified quote{quotes.length === 1 ? "" : "s"} highlighted). Treat as untrusted third-party content.</div>
      {text.isLoading ? <Spinner /> : (
        <div className="rounded-md border border-line-2 bg-canvas px-3 py-2 text-[12.5px] leading-relaxed whitespace-pre-wrap">
          {parts.map((p, i) => p.hit ? (
            <mark key={i} className={cn("src-hit", p.target && "ring-2 ring-warning")} data-target-quote={p.target ? "1" : undefined}
                  title={p.ids.join(", ")}>{p.text}</mark>
          ) : <span key={i}>{p.text}</span>)}
        </div>
      )}
    </div>
  );
}

function norm(s: string) {
  return s.replace(/\s+/g, " ").trim();
}

/** Split the archived text into plain / highlighted spans for the evidence quotes (whitespace-insensitive). */
function highlight(text: string, quotes: Evidence[], target?: string) {
  if (!text) return [];
  const ranges: { start: number; end: number; id: string; target: boolean }[] = [];
  // map normalised offsets back to the original text
  const map: number[] = [];
  let flat = "";
  let prevSpace = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (/\s/.test(ch)) {
      if (!prevSpace && flat.length) { flat += " "; map.push(i); }
      prevSpace = true;
    } else {
      flat += ch; map.push(i); prevSpace = false;
    }
  }
  const lower = flat.toLowerCase();
  for (const q of quotes) {
    const nq = norm(q.quote).toLowerCase();
    if (!nq) continue;
    const at = lower.indexOf(nq);
    if (at < 0) continue;
    ranges.push({ start: map[at], end: map[at + nq.length - 1] + 1, id: q.id, target: !!target && norm(target).toLowerCase() === nq });
  }
  ranges.sort((a, b) => a.start - b.start);
  const out: { text: string; hit: boolean; ids: string[]; target: boolean }[] = [];
  let pos = 0;
  for (const r of ranges) {
    if (r.start < pos) continue;
    if (r.start > pos) out.push({ text: text.slice(pos, r.start), hit: false, ids: [], target: false });
    out.push({ text: text.slice(r.start, r.end), hit: true, ids: [r.id], target: r.target });
    pos = r.end;
  }
  if (pos < text.length) out.push({ text: text.slice(pos), hit: false, ids: [], target: false });
  return out;
}
