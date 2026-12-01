import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Download, FileText, FolderOpen, MoreHorizontal, Plus, Search, Trash2 } from "lucide-react";
import * as Popover from "@radix-ui/react-popover";
import { useMemo, useState } from "react";
import { api, fileUrl } from "@/lib/api";
import { useUi } from "@/lib/store";
import type { CaseSummary } from "@/lib/types";
import { cn, fmtDate, fmtTokens, RISK_STYLE, STATUS_LABEL } from "@/lib/utils";
import { Badge, Button, Empty, ErrorNote, Input, Spinner, Switch } from "../ui";

export function Sidebar() {
  const [query, setQuery] = useState("");
  const [archived, setArchived] = useState(false);
  const caseId = useUi((s) => s.caseId);
  const setCase = useUi((s) => s.setCase);
  const setNewCaseOpen = useUi((s) => s.setNewCaseOpen);
  const cases = useQuery({ queryKey: ["cases", archived], queryFn: () => api.cases(archived), refetchInterval: 8000 });

  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (cases.data ?? []).filter((c) => !q || c.title.toLowerCase().includes(q) || c.request.toLowerCase().includes(q)
                                            || c.id.includes(q));
  }, [cases.data, query]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-3 pt-3 pb-2">
        <span className="text-[12px] font-semibold tracking-wide text-ink-2 uppercase">Cases</span>
        <Button size="sm" variant="primary" onClick={() => setNewCaseOpen(true)}>
          <Plus className="size-3.5" /> New
        </Button>
      </div>
      <div className="relative px-3 pb-2">
        <Search className="pointer-events-none absolute top-2 left-5 size-3.5 text-ink-3" />
        <Input placeholder="Filter cases" value={query} onChange={(e) => setQuery(e.target.value)} className="pl-7" />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-1.5 scroll-thin">
        {cases.isLoading && <div className="flex justify-center py-8"><Spinner /></div>}
        {cases.isError && (
          <div className="px-1.5 py-2">
            <ErrorNote error={cases.error} />
            <Button size="sm" variant="outline" className="mt-2" onClick={() => cases.refetch()}>Retry</Button>
          </div>
        )}
        {cases.data && !list.length && (
          <Empty icon={<FolderOpen className="size-6" />} title={query ? "No matching cases" : "No cases yet"}>
            {!query && "Start an investigation with “New”."}
          </Empty>
        )}
        {list.map((c) => (
          <CaseRow key={c.id} c={c} active={c.id === caseId} onSelect={() => setCase(c.id)} />
        ))}
      </div>
      {caseId && <ReportFiles caseId={caseId} />}
      <div className="flex items-center justify-between border-t border-line-2 px-3 py-2 text-[12px] text-ink-2">
        <span>Show archived</span>
        <Switch checked={archived} onChange={setArchived} label="Show archived" />
      </div>
    </div>
  );
}

function CaseRow({ c, active, onSelect }: { c: CaseSummary; active: boolean; onSelect: () => void }) {
  const risk = c.overall_risk ? RISK_STYLE[c.overall_risk] : null;
  return (
    <div onClick={onSelect} role="button" tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onSelect()}
         className={cn("group mb-0.5 flex cursor-pointer flex-col gap-1 rounded-md px-2.5 py-2 outline-none",
                       active ? "bg-accent-soft" : "hover:bg-line-2")}>
      <div className="flex items-start gap-2">
        <span className={cn("mt-[5px] size-2 shrink-0 rounded-full",
                            c.running ? "pulse-dot bg-accent-2" : c.pending ? "bg-warning" : c.status === "done" ? "bg-good" : "bg-[#cfd3da]")}
              title={c.running ? "running" : c.pending ? "needs review" : STATUS_LABEL[c.status]} />
        <span className={cn("line-clamp-2 flex-1 text-[13px] leading-snug", active ? "font-semibold text-accent" : "font-medium")}>
          {c.title}
        </span>
        <CaseMenu c={c} />
      </div>
      <div className="flex items-center gap-1.5 pl-4 text-[11.5px] text-ink-3">
        <span className={cn(c.pending && "font-medium text-[#8a6100]")}>
          {c.pending ? "Needs review" : STATUS_LABEL[c.status] ?? c.status}
        </span>
        {c.open_questions > 0 && (
          <Badge className="bg-warning-soft px-1 py-0 text-[10px] text-[#8a6100]">
            {c.open_questions} question{c.open_questions === 1 ? "" : "s"}
          </Badge>
        )}
        {c.memory_pending > 0 && (
          <Badge className="bg-[#efe7fb] px-1 py-0 text-[10px] text-[#6b3fb3]" title="Learned lessons waiting for your approval">
            {c.memory_pending} to approve
          </Badge>
        )}
        {risk && <Badge className={cn("px-1 py-0 text-[10px]", risk.cls)}>{risk.label}</Badge>}
        <span className="ml-auto tabular-nums">{fmtDate(c.updated_at)}</span>
      </div>
    </div>
  );
}

function CaseMenu({ c }: { c: CaseSummary }) {
  const qc = useQueryClient();
  const setCase = useUi((s) => s.setCase);
  const caseId = useUi((s) => s.caseId);
  const [confirm, setConfirm] = useState(false);
  const archive = useMutation({
    mutationFn: () => api.patchCase(c.id, { archived: !c.archived }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["cases"] }),
  });
  const del = useMutation({
    mutationFn: () => api.deleteCase(c.id),
    onSuccess: () => {
      if (caseId === c.id) setCase(null);
      qc.invalidateQueries({ queryKey: ["cases"] });
    },
  });
  return (
    <Popover.Root onOpenChange={() => setConfirm(false)}>
      <Popover.Trigger asChild>
        <button onClick={(e) => e.stopPropagation()} aria-label="Case actions"
                className="rounded p-0.5 text-ink-3/70 group-hover:text-ink-2 hover:bg-line hover:text-ink data-[state=open]:bg-line data-[state=open]:text-ink">
          <MoreHorizontal className="size-4" />
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={4} onClick={(e) => e.stopPropagation()}
                         className="z-50 w-56 rounded-lg border border-line bg-panel p-1 text-[12.5px] shadow-xl">
          <div className="px-2 py-1.5 text-[11px] text-ink-3">{c.id} · {fmtTokens(c.total_tokens)} tokens</div>
          <MenuItem icon={c.archived ? <ArchiveRestore className="size-3.5" /> : <Archive className="size-3.5" />}
                    onClick={() => archive.mutate()}>{c.archived ? "Restore" : "Archive"}</MenuItem>
          {!confirm ? (
            <MenuItem icon={<Trash2 className="size-3.5" />} danger disabled={c.running} onClick={() => setConfirm(true)}>
              Delete…
            </MenuItem>
          ) : (
            <div className="rounded-md bg-critical-soft p-2">
              <div className="mb-2 text-critical">Delete this case, its archive and reports permanently?</div>
              <Button size="sm" variant="danger" loading={del.isPending} onClick={() => del.mutate()}>Delete</Button>
            </div>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

function MenuItem({ icon, children, onClick, danger, disabled }: {
  icon: React.ReactNode; children: React.ReactNode; onClick: () => void; danger?: boolean; disabled?: boolean;
}) {
  return (
    <button disabled={disabled} onClick={onClick}
            className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-line-2 disabled:opacity-40",
                          danger && "text-critical")}>
      {icon}{children}
    </button>
  );
}

function ReportFiles({ caseId }: { caseId: string }) {
  const reports = useQuery({ queryKey: ["reports", caseId], queryFn: () => api.reports(caseId) });
  const setTab = useUi((s) => s.setTab);
  const setReportVersion = useUi((s) => s.setReportVersion);
  if (!reports.data?.length) return null;
  return (
    <div className="border-t border-line-2 px-3 py-2.5">
      <div className="mb-1.5 text-[11.5px] font-semibold tracking-wide text-ink-2 uppercase">Reports</div>
      <div className="flex max-h-40 flex-col gap-1 overflow-y-auto scroll-thin">
        {[...reports.data].reverse().map((r) => (
          <div key={r.version} className="flex items-center gap-1.5 text-[12.5px]">
            <button className="flex min-w-0 flex-1 items-center gap-1.5 rounded px-1 py-0.5 text-left hover:bg-line-2"
                    onClick={() => { setReportVersion(caseId, r.version); setTab("report"); }}>
              <FileText className="size-3.5 shrink-0 text-ink-3" />
              <span className="font-medium">v{r.version}</span>
              <span className={cn("truncate text-[11.5px]", r.status === "accepted" ? "text-good" : "text-ink-3")}>
                {r.status === "accepted" ? "accepted" : "draft"}
              </span>
            </button>
            {(["pdf", "html", "md"] as const).filter((k) => r.files[k]).map((k) => (
              <a key={k} href={fileUrl(caseId, `reports/${r.files[k]}`, true)}
                 className="inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[11px] text-ink-2 uppercase hover:bg-line-2 hover:text-accent"
                 title={`Download ${k.toUpperCase()}`}>
                <Download className="size-3" />{k}
              </a>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}
