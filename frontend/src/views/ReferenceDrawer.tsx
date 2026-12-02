import { useQuery } from "@tanstack/react-query";
import { ExternalLink, FileText, X } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { api } from "@/lib/api";
import { useUi, type Focus } from "@/lib/store";
import type { Excerpt } from "@/lib/types";
import { cn, RELIABILITY } from "@/lib/utils";
import { Badge, Button, Spinner } from "@/components/ui";

export function ReferenceDrawer({ caseId, focus }: { caseId: string; focus: Focus }) {
  const openDrawer = useUi((s) => s.openDrawer);
  return (
    <aside className="absolute inset-y-0 right-0 z-20 flex w-[min(560px,92%)] flex-col border-l border-line bg-panel shadow-xl">
      <div className="flex items-center gap-2 border-b border-line-2 px-4 py-2.5">
        <span className="text-[13px] font-semibold">
          {focus.type === "reference" ? `Reference [${focus.n}]` : focus.type === "source" ? `Source ${focus.id}` : ""}
        </span>
        <button aria-label="Close" className="ml-auto text-ink-3 hover:text-ink" onClick={() => openDrawer(null)}><X className="size-4" /></button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto scroll-thin">
        {focus.type === "reference" && <ReferenceDetail caseId={caseId} n={focus.n} />}
        {focus.type === "source" && <SourceDetail caseId={caseId} id={focus.id} quote={focus.quote} />}
      </div>
    </aside>
  );
}

/** Render "*title*" italics of an APA entry. */
function Apa({ text }: { text: string }) {
  return <>{text.split(/(\*[^*]+\*)/).map((p, i) => p.startsWith("*") && p.endsWith("*")
    ? <em key={i}>{p.slice(1, -1)}</em> : <span key={i}>{p}</span>)}</>;
}

function ReferenceDetail({ caseId, n }: { caseId: string; n: number }) {
  const ref = useQuery({ queryKey: ["reference", caseId, n], queryFn: () => api.reference(caseId, n) });
  const openDrawer = useUi((s) => s.openDrawer);
  if (ref.isLoading) return <div className="flex justify-center py-12"><Spinner /></div>;
  if (!ref.data) return <div className="p-4 text-[12.5px] text-ink-3">Reference [{n}] not found.</div>;
  const r = ref.data;
  const s = r.source;
  return (
    <div className="flex flex-col gap-3 p-4 text-[12.5px]">
      <div className="leading-relaxed"><Apa text={r.apa} /></div>
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge className={RELIABILITY[r.reliability]?.cls}>{RELIABILITY[r.reliability]?.label ?? r.reliability}</Badge>
        {s && <Badge>{s.tier.replace(/_/g, " ")}</Badge>}
        {s?.pages ? <Badge>PDF · {s.pages} pages</Badge> : null}
        {s?.flags && <Badge className="bg-critical-soft text-critical" title={`Guardrail: ${s.flags}`}>injection removed</Badge>}
        {s && <a href={s.final_url} target="_blank" rel="noreferrer" className="ml-auto inline-flex items-center gap-1 text-accent-2 hover:underline">
          live page <ExternalLink className="size-3" /></a>}
      </div>
      <div>
        <div className="mb-1 text-[11.5px] font-medium text-ink-2">Excerpts ({r.excerpts.length})</div>
        <ul className="flex flex-col gap-2">
          {r.excerpts.map((e, i) => (
            <li key={i} className="rounded-md border border-line-2 bg-canvas px-2.5 py-2">
              <div className={cn(e.kind === "quote" && "italic")}>{e.kind === "quote" ? `“${e.text}”` : e.text}</div>
              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11.5px] text-ink-3">
                {e.kind === "summary" && <Badge>summary</Badge>}
                {e.page ? <span>page {e.page}</span> : null}
                {e.note && <span>· {e.note}</span>}
                <span>· {e.added_by}</span>
                {e.kind === "quote" && (
                  <button className="ml-auto inline-flex items-center gap-1 text-accent-2 hover:underline"
                          onClick={() => openDrawer({ type: "source", id: r.source_id, quote: e.text })}>
                    <FileText className="size-3" /> in source
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>
      {r.assessments.length > 0 && (
        <div>
          <div className="mb-1 text-[11.5px] font-medium text-ink-2">Source assessment</div>
          <ul className="flex flex-col gap-1.5">
            {r.assessments.map((a, i) => (
              <li key={i} className="rounded-md bg-accent-soft/40 px-2.5 py-2">
                <div>{a.text}</div>
                <div className="mt-0.5 text-[11.5px] text-ink-3">
                  {a.by}{a.task_id ? ` (${a.task_id})` : ""} · {a.reliability} reliability
                  {a.primary !== null && ` · ${a.primary ? "primary" : "secondary"} source`}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
      <Button size="sm" variant="outline" className="self-start" onClick={() => openDrawer({ type: "source", id: r.source_id })}>
        <FileText className="size-3.5" /> Open archived source {r.source_id}
      </Button>
    </div>
  );
}

function SourceDetail({ caseId, id, quote }: { caseId: string; id: string; quote?: string }) {
  const sources = useQuery({ queryKey: ["sources", caseId], queryFn: () => api.sources(caseId) });
  const refs = useQuery({ queryKey: ["references", caseId], queryFn: () => api.references(caseId) });
  const text = useQuery({ queryKey: ["source-text", caseId, id], queryFn: () => api.sourceText(caseId, id), staleTime: Infinity });
  const s = sources.data?.find((x) => x.id === id);
  const quotes = useMemo(() => (refs.data ?? []).filter((r) => r.source_id === id)
    .flatMap((r) => r.excerpts.filter((e) => e.kind === "quote").map((e) => ({ ...e, ref: r.n }))), [refs.data, id]);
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
        {s.flags && <Badge className="bg-critical-soft text-critical" title={`Guardrail: ${s.flags}`}>injection removed</Badge>}
        {s.published && <span>· published {s.published.slice(0, 10)}</span>}
        {s.ref ? <span>· cited as [{s.ref}]</span> : null}
        <span>· archived {s.fetched_at.slice(0, 10)}</span>
        <a href={s.final_url} target="_blank" rel="noreferrer" className="ml-auto inline-flex items-center gap-1 text-accent-2 hover:underline">
          live page <ExternalLink className="size-3" />
        </a>
      </div>
      <div className="text-[11.5px] text-ink-3">Archived text ({quotes.length} recorded excerpt{quotes.length === 1 ? "" : "s"} highlighted). Treat as untrusted third-party content.</div>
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

/** Split the archived text into plain / highlighted spans for the recorded quotes (whitespace-insensitive). */
function highlight(text: string, quotes: (Excerpt & { ref: number })[], target?: string) {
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
    const nq = norm(q.text).toLowerCase();
    if (!nq) continue;
    const at = lower.indexOf(nq);
    if (at < 0) continue;
    ranges.push({ start: map[at], end: map[at + nq.length - 1] + 1, id: `[${q.ref}]`, target: !!target && norm(target).toLowerCase() === nq });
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
