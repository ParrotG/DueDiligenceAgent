import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCheck, Crosshair, Download, FileText, MessageSquarePlus, RotateCcw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, fileUrl } from "@/lib/api";
import { useLiveCase, useUi } from "@/lib/store";
import type { Annotation, AnnotationKind } from "@/lib/types";
import { ANNOTATION_KINDS, cn, RISK_STYLE } from "@/lib/utils";
import { Badge, Button, Empty, ErrorNote, Segmented, Select, Spinner, Textarea } from "@/components/ui";

interface Draft {
  block: string;
  quote: string;
  prefix: string;
  suffix: string;
  section: string;
  x: number;
  y: number;
}

const flat = (s: string) => s.replace(/\s+/g, " ").trim();

export function ReportView({ caseId }: { caseId: string }) {
  const reports = useQuery({ queryKey: ["reports", caseId], queryFn: () => api.reports(caseId) });
  const chosen = useUi((s) => s.reportVersion[caseId]);
  const setReportVersion = useUi((s) => s.setReportVersion);
  const versions = reports.data ?? [];
  const current = versions.find((r) => r.version === chosen) ?? versions.at(-1);
  const [mode, setMode] = useState<"review" | "pdf">("review");
  const live = useLiveCase(caseId);
  const reviewing = live.state?.interrupt?.kind === "review_report" && current?.version === versions.at(-1)?.version;

  if (reports.isLoading) return <div className="flex justify-center py-16"><Spinner /></div>;
  if (!current) {
    return <Empty icon={<FileText className="size-6" />} title="No report yet">The report appears here once it has been drafted and published.</Empty>;
  }
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-line-2 bg-panel px-4 py-2">
        <Select value={current.version} onChange={(e) => setReportVersion(caseId, Number(e.target.value))} className="h-7 text-[12.5px]">
          {versions.map((r) => <option key={r.version} value={r.version}>v{r.version} · {r.status}</option>)}
        </Select>
        <Badge className={RISK_STYLE[current.overall_risk]?.cls}>{RISK_STYLE[current.overall_risk]?.label}</Badge>
        <Segmented value={mode} onChange={setMode} options={[
          { value: "review", label: "Review" }, { value: "pdf", label: "PDF" },
        ]} />
        {reviewing && <span className="text-[12px] text-[#8a6100]">Select text to annotate, then submit from the review card →</span>}
        <div className="ml-auto flex items-center gap-1">
          {(["pdf", "md"] as const).filter((k) => current.files[k]).map((k) => (
            <a key={k} href={fileUrl(caseId, `reports/${current.files[k]}`, true)}
               className="inline-flex h-7 items-center gap-1 rounded-md border border-line px-2 text-[12px] text-ink-2 hover:bg-line-2">
              <Download className="size-3.5" />{k.toUpperCase()}
            </a>
          ))}
        </div>
      </div>
      {mode === "pdf" ? (
        current.files.pdf ? <iframe title="PDF" src={fileUrl(caseId, `reports/${current.files.pdf}`)} className="min-h-0 w-full flex-1 bg-[#525659]" />
          : <Empty title="No PDF for this version">Enable the “pdf” format in Settings → Report and re-publish.</Empty>
      ) : current.files.html ? (
        <ReviewPane caseId={caseId} version={current.version} html={current.files.html} latest={current.version === versions.at(-1)?.version} />
      ) : <Empty title="This version has no HTML page">Older versions produced before the web UI can be re-published from stored data.</Empty>}
    </div>
  );
}

function ReviewPane({ caseId, version, html, latest }: { caseId: string; version: number; html: string; latest: boolean }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [doc, setDoc] = useState<Document | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const openDrawer = useUi((s) => s.openDrawer);
  const setFocus = useUi((s) => s.setFocus);
  const focus = useUi((s) => s.focus);
  const notes = useQuery({ queryKey: ["annotations", caseId, version], queryFn: () => api.annotations(caseId, version) });
  const src = fileUrl(caseId, `reports/${html}`);

  const sectionOf = (el: Element) => el.closest("[data-section]")?.getAttribute("data-heading") ?? "";

  // --- wire the iframe document
  const onLoad = useCallback(() => {
    const d = frame.current?.contentDocument;
    if (!d) return;
    const style = d.createElement("style");
    style.textContent = `::highlight(db-note){background:#ffe58f} ::highlight(db-note-active){background:#ffc53d}
      [data-block]{cursor:text} .db-pick{outline:2px dashed #2370cd;outline-offset:2px}`;
    d.head.appendChild(style);
    d.addEventListener("click", (e) => {
      const t = e.target as Element;
      const cite = t.closest("a.cite") as HTMLAnchorElement | null;
      if (cite) {
        e.preventDefault();
        const ref = cite.dataset.ref ?? "";
        if (ref.startsWith("F")) openDrawer({ type: "finding", id: ref });
        else if (ref.startsWith("S")) openDrawer({ type: "source", id: ref });
        return;
      }
      const link = t.closest("a[href^='#']") as HTMLAnchorElement | null;
      if (link) {
        e.preventDefault();
        d.getElementById(link.getAttribute("href")!.slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      if (t.closest("a.ext")) return;
      const sel = d.getSelection();
      if (sel && !sel.isCollapsed) return;   // handled on mouseup
      const block = t.closest("[data-block]");
      if (block) {
        const id = block.getAttribute("data-block")!;
        setFocus({ type: "block", id, version, text: flat(block.textContent ?? "").slice(0, 600), section: sectionOf(block) });
        const hit = (notesRef.current ?? []).find((n) => n.block === id);
        setActive(hit?.id ?? null);
      }
    });
    d.addEventListener("mouseup", () => {
      const sel = d.getSelection();
      if (!sel || sel.isCollapsed || !sel.rangeCount) return;
      const range = sel.getRangeAt(0);
      const startBlock = (range.startContainer.nodeType === 1 ? range.startContainer as Element : range.startContainer.parentElement)?.closest("[data-block]");
      const endBlock = (range.endContainer.nodeType === 1 ? range.endContainer as Element : range.endContainer.parentElement)?.closest("[data-block]");
      if (!startBlock || startBlock !== endBlock) return;
      const quote = flat(sel.toString());
      if (quote.length < 2) return;
      const text = flat(startBlock.textContent ?? "");
      const at = text.indexOf(quote);
      const rect = range.getBoundingClientRect();
      const fr = frame.current!.getBoundingClientRect();
      setDraft({
        block: startBlock.getAttribute("data-block")!, quote,
        prefix: at > 0 ? text.slice(Math.max(0, at - 32), at) : "", suffix: at >= 0 ? text.slice(at + quote.length, at + quote.length + 32) : "",
        section: sectionOf(startBlock), x: rect.left + fr.left + rect.width / 2, y: rect.bottom + fr.top + 6,
      });
    });
    setDoc(d);
  }, [openDrawer, setFocus, version]);

  const notesRef = useRef<Annotation[] | undefined>(undefined);
  notesRef.current = notes.data;

  // --- paint highlights for this version's annotations
  useEffect(() => {
    if (!doc) return;
    const win = doc.defaultView as any;
    const H = win?.Highlight;
    doc.querySelectorAll(".db-has-note").forEach((el) => el.classList.remove("db-has-note"));
    if (!H || !win.CSS?.highlights) return;
    const all = new H();
    const act = new H();
    for (const n of notes.data ?? []) {
      if (n.status === "resolved") continue;
      const el = doc.querySelector(`[data-block="${CSS.escape(n.block)}"]`);
      if (!el) continue;
      el.classList.add("db-has-note");
      const r = n.quote ? findRange(doc, el, n.quote) : null;
      const range = r ?? (() => { const x = doc.createRange(); x.selectNodeContents(el); return x; })();
      (n.id === active ? act : all).add(range);
    }
    win.CSS.highlights.set("db-note", all);
    win.CSS.highlights.set("db-note-active", act);
  }, [doc, notes.data, active]);

  // --- focus from elsewhere (figures view, assistant): scroll to the block
  useEffect(() => {
    if (!doc || !focus) return;
    const block = focus.type === "figure" ? `fig.${focus.id}` : focus.type === "block" ? focus.id : null;
    if (!block) return;
    const el = doc.querySelector(`[data-block="${CSS.escape(block)}"]`);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.add("db-pick");
    const t = setTimeout(() => el.classList.remove("db-pick"), 1600);
    if (focus.type === "figure" && latest) {
      const r = el.getBoundingClientRect();
      const fr = frame.current!.getBoundingClientRect();
      setDraft({ block, quote: "", prefix: "", suffix: "", section: "Figure", x: fr.left + fr.width / 2, y: fr.top + Math.min(r.bottom, fr.height - 260) });
    }
    return () => clearTimeout(t);
  }, [doc, focus, latest]);

  const locate = (n: Annotation) => {
    setActive(n.id);
    doc?.querySelector(`[data-block="${CSS.escape(n.block)}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <div className="flex min-h-0 flex-1">
      <div className="relative min-w-0 flex-1">
        <iframe ref={frame} title="Report" src={src} onLoad={onLoad} className="h-full w-full border-0 bg-[#eceef2]" />
        {!doc && <div className="absolute inset-0 flex items-center justify-center"><Spinner /></div>}
      </div>
      <AnnotationList caseId={caseId} version={version} notes={notes.data ?? []} active={active} onLocate={locate}
                      onAddBlock={() => {
                        if (focus?.type === "block" && latest) {
                          const fr = frame.current!.getBoundingClientRect();
                          setDraft({ block: focus.id, quote: "", prefix: "", suffix: "", section: focus.section ?? "",
                                     x: fr.left + fr.width / 2, y: fr.top + 80 });
                        }
                      }} canAdd={latest && focus?.type === "block"} />
      {draft && latest && <Composer caseId={caseId} version={version} draft={draft} onClose={() => {
        setDraft(null); doc?.getSelection()?.removeAllRanges();
      }} />}
    </div>
  );
}

/** Find `quote` inside `el` ignoring whitespace differences; returns a DOM Range. */
function findRange(doc: Document, el: Element, quote: string): Range | null {
  const walker = doc.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes: { node: Text; start: number }[] = [];
  let text = "";
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    nodes.push({ node: n as Text, start: text.length });
    text += (n as Text).data;
  }
  const map: number[] = [];
  let squashed = "";
  for (let i = 0; i < text.length; i++) {
    if (!/\s/.test(text[i])) { squashed += text[i]; map.push(i); }
  }
  const q = quote.replace(/\s+/g, "");
  const at = squashed.indexOf(q);
  if (at < 0 || !q) return null;
  const start = map[at];
  const end = map[at + q.length - 1] + 1;
  const locate = (pos: number) => {
    for (let i = nodes.length - 1; i >= 0; i--) if (nodes[i].start <= pos) return { node: nodes[i].node, offset: pos - nodes[i].start };
    return null;
  };
  const a = locate(start);
  const b = locate(end - 1);
  if (!a || !b) return null;
  const range = doc.createRange();
  range.setStart(a.node, a.offset);
  range.setEnd(b.node, b.offset + 1);
  return range;
}

function Composer({ caseId, version, draft, onClose }: { caseId: string; version: number; draft: Draft; onClose: () => void }) {
  const [kind, setKind] = useState<AnnotationKind>(draft.block.startsWith("fig.") ? "figure" : "wording");
  const [comment, setComment] = useState("");
  const qc = useQueryClient();
  const add = useMutation({
    mutationFn: () => api.addAnnotation(caseId, { report_version: version, block: draft.block, quote: draft.quote,
                                                  prefix: draft.prefix, suffix: draft.suffix, kind, comment }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["annotations", caseId] }); onClose(); },
  });
  const left = Math.min(Math.max(12, draft.x - 180), window.innerWidth - 372);
  const top = Math.min(draft.y, window.innerHeight - 280);
  return (
    <div className="fixed z-30 w-[360px] rounded-lg border border-line bg-panel p-3 shadow-2xl" style={{ left, top }}
         onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}>
      <div className="mb-2 flex items-center gap-1.5 text-[12px] text-ink-2">
        <MessageSquarePlus className="size-3.5 text-accent" />
        <span className="font-medium text-ink">{draft.section || draft.block}</span>
        <span className="text-ink-3">· {draft.block}</span>
      </div>
      {draft.quote ? <div className="mb-2 line-clamp-3 border-l-2 border-warning pl-2 text-[12px] text-ink-2 italic">“{draft.quote}”</div>
        : <div className="mb-2 text-[12px] text-ink-3">Comment on the whole {draft.block.startsWith("fig.") ? "figure" : "block"}.</div>}
      <div className="mb-2 flex flex-wrap gap-1">
        {ANNOTATION_KINDS.map((k) => (
          <button key={k.value} onClick={() => setKind(k.value as AnnotationKind)}
                  className={cn("rounded-full border px-2 py-0.5 text-[11.5px]",
                                kind === k.value ? "border-accent-2 bg-accent-soft text-accent" : "border-line text-ink-2")}>
            {k.label}
          </button>
        ))}
      </div>
      <Textarea autoFocus rows={3} value={comment} onChange={(e) => setComment(e.target.value)}
                placeholder={kind === "question" ? "Question for the record (not sent to the writer)" : "What should change? Write it as an instruction."}
                onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && comment.trim()) add.mutate(); }} />
      <ErrorNote error={add.error} />
      <div className="mt-2 flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button>
        <Button size="sm" variant="primary" disabled={!comment.trim()} loading={add.isPending} onClick={() => add.mutate()}>Add annotation</Button>
      </div>
    </div>
  );
}

function AnnotationList({ caseId, version, notes, active, onLocate, onAddBlock, canAdd }: {
  caseId: string; version: number; notes: Annotation[]; active: string | null; onLocate: (n: Annotation) => void;
  onAddBlock: () => void; canAdd: boolean;
}) {
  const qc = useQueryClient();
  const [show, setShow] = useState<"open" | "all">("open");
  const all = useQuery({ queryKey: ["annotations", caseId, "all"], queryFn: () => api.annotations(caseId) });
  const earlier = useMemo(() => (all.data ?? []).filter((n) => n.report_version < version && n.status === "submitted"), [all.data, version]);
  const patch = useMutation({
    mutationFn: ({ id, status }: { id: string; status: Annotation["status"] }) => api.patchAnnotation(caseId, id, { status }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["annotations", caseId] }),
  });
  const del = useMutation({
    mutationFn: (id: string) => api.deleteAnnotation(caseId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["annotations", caseId] }),
  });
  const rows = notes.filter((n) => show === "all" || n.status === "open");
  const counts = { open: notes.filter((n) => n.status === "open").length, all: notes.length };

  const card = (n: Annotation, old = false) => (
    <div key={n.id} onClick={() => !old && onLocate(n)}
         className={cn("cursor-pointer rounded-md border px-2.5 py-2 text-[12.5px]",
                       active === n.id ? "border-warning bg-warning-soft" : "border-line hover:border-accent-2/50")}>
      <div className="mb-1 flex items-center gap-1.5">
        <span className="font-semibold text-accent">{n.id}</span>
        <Badge>{ANNOTATION_KINDS.find((k) => k.value === n.kind)?.label}</Badge>
        {n.status !== "open" && <Badge className={n.status === "resolved" ? "bg-good-soft text-[#08791a]" : "bg-accent-soft text-accent"}>
          {n.status === "submitted" ? `sent with v${n.submitted_in}` : n.status}</Badge>}
        <span className="ml-auto truncate text-[11px] text-ink-3" title={n.block}>{old ? `v${n.report_version} · ` : ""}{n.section || n.block}</span>
      </div>
      {n.quote && <div className="mb-1 line-clamp-2 text-[12px] text-ink-3 italic">“{n.quote}”</div>}
      <div className="whitespace-pre-wrap">{n.comment}</div>
      <div className="mt-1.5 flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
        {!old && <Button size="icon" variant="ghost" aria-label="Locate" onClick={() => onLocate(n)}><Crosshair className="size-3.5" /></Button>}
        {n.status !== "resolved" ? (
          <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: n.id, status: "resolved" })}>
            <CheckCheck className="size-3.5" /> {old ? "Addressed" : "Resolve"}
          </Button>
        ) : (
          <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: n.id, status: "open" })}><RotateCcw className="size-3.5" /> Reopen</Button>
        )}
        {n.status === "open" && (
          <Button size="icon" variant="ghost" className="ml-auto hover:text-critical" aria-label="Delete" onClick={() => del.mutate(n.id)}>
            <Trash2 className="size-3.5" />
          </Button>
        )}
      </div>
    </div>
  );

  return (
    <aside className="flex w-[300px] shrink-0 flex-col border-l border-line bg-panel">
      <div className="flex items-center gap-2 border-b border-line-2 px-3 py-2">
        <span className="text-[12px] font-semibold tracking-wide text-ink-2 uppercase">Annotations</span>
        <Segmented value={show} onChange={setShow} className="ml-auto" options={[
          { value: "open", label: "Open", count: counts.open }, { value: "all", label: "All", count: counts.all },
        ]} />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-2.5 scroll-thin">
        <div className="mb-2 rounded-md bg-canvas px-2.5 py-2 text-[12px] text-ink-2">
          Select text in the report to comment on it, or click a paragraph and
          <button disabled={!canAdd} onClick={onAddBlock} className="mx-1 font-medium text-accent-2 enabled:hover:underline disabled:text-ink-3">comment on the block</button>.
          Citations open their evidence.
        </div>
        <div className="flex flex-col gap-2">
          {rows.map((n) => card(n))}
          {!rows.length && <div className="py-6 text-center text-[12px] text-ink-3">No {show === "open" ? "open " : ""}annotations on v{version}.</div>}
        </div>
        {earlier.length > 0 && (
          <>
            <div className="mt-4 mb-2 text-[11.5px] font-semibold tracking-wide text-ink-3 uppercase">Check in this version</div>
            <div className="mb-2 text-[11.5px] text-ink-3">Sent with an earlier revision request: confirm they were addressed.</div>
            <div className="flex flex-col gap-2">{earlier.map((n) => card(n, true))}</div>
          </>
        )}
      </div>
    </aside>
  );
}
