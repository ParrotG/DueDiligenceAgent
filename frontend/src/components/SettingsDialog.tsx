import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, KeyRound, RotateCcw, XCircle } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { useUi } from "@/lib/store";
import type { SettingField } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge, Button, Dialog, ErrorNote, Input, Select, Spinner, Switch, Tip } from "./ui";

export function SettingsDialog() {
  const open = useUi((s) => s.settingsOpen);
  const setOpen = useUi((s) => s.setSettingsOpen);
  const [group, setGroup] = useState("Models");
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [reset, setReset] = useState<string[]>([]);
  const qc = useQueryClient();
  const view = useQuery({ queryKey: ["settings"], queryFn: api.settings, enabled: open });

  useEffect(() => { if (open) { setDraft({}); setReset([]); } }, [open]);

  const save = useMutation({
    mutationFn: () => api.saveSettings(draft, reset),
    onSuccess: (v) => { qc.setQueryData(["settings"], v); setDraft({}); setReset([]); },
  });
  const dirty = Object.keys(draft).length + reset.length;
  const groups = view.data?.groups ?? [];
  const fields = useMemo(() => groups.find((g) => g.name === group)?.fields ?? [], [groups, group]);

  return (
    <Dialog open={open} onOpenChange={setOpen} title="Settings" className="w-[min(860px,96vw)]"
            description={<>Runtime settings are saved to <code className="text-[11.5px]">{view.data?.overrides_file ?? "settings.override.toml"}</code>. API keys stay in <code className="text-[11.5px]">.env.local</code>.</>}
            footer={group !== "System" && <>
              <ErrorNote error={save.error} />
              <Button variant="ghost" disabled={!dirty} onClick={() => { setDraft({}); setReset([]); }}>Discard</Button>
              <Button variant="primary" disabled={!dirty} loading={save.isPending} onClick={() => save.mutate()}>
                Save {dirty ? `(${dirty})` : ""}
              </Button>
            </>}>
      <div className="flex min-h-[460px]">
        <nav className="w-40 shrink-0 border-r border-line-2 p-2">
          {[...groups.map((g) => g.name), "System"].map((name) => (
            <button key={name} onClick={() => setGroup(name)}
                    className={cn("mb-0.5 block w-full rounded-md px-2.5 py-1.5 text-left text-[13px]",
                                  group === name ? "bg-accent-soft font-medium text-accent" : "text-ink-2 hover:bg-line-2")}>
              {name}
            </button>
          ))}
        </nav>
        <div className="min-w-0 flex-1 p-4">
          {view.isLoading && <Spinner />}
          {group === "System" ? <SystemCheckPanel secrets={view.data?.secrets} /> : (
            <div className="flex flex-col divide-y divide-line-2">
              {fields.map((f) => (
                <FieldRow key={f.path} f={f} value={f.path in draft ? draft[f.path] : f.value}
                          changed={f.path in draft} resetPending={reset.includes(f.path)}
                          onChange={(v) => setDraft((d) => ({ ...d, [f.path]: v }))}
                          onReset={() => { setReset((r) => [...r, f.path]); setDraft((d) => { const n = { ...d }; delete n[f.path]; return n; }); }} />
              ))}
            </div>
          )}
        </div>
      </div>
    </Dialog>
  );
}

function FieldRow({ f, value, onChange, changed, onReset, resetPending }: {
  f: SettingField; value: any; onChange: (v: unknown) => void; changed: boolean; onReset: () => void; resetPending: boolean;
}) {
  return (
    <div className="grid grid-cols-[minmax(160px,220px)_1fr_auto] items-center gap-3 py-2">
      <div>
        <div className="text-[13px] font-medium">{f.label}</div>
        {f.help && <div className="text-[11.5px] leading-snug text-ink-3">{f.help}</div>}
      </div>
      <div className="min-w-0">
        <Editor f={f} value={value} onChange={onChange} />
      </div>
      <div className="flex w-16 justify-end gap-1">
        {changed && <Badge className="bg-accent-soft text-accent">edited</Badge>}
        {resetPending && <Badge>reset</Badge>}
        {f.overridden && !changed && !resetPending && (
          <Tip content="Overridden in the UI; click to restore the config.toml value">
            <Button size="icon" variant="ghost" onClick={onReset} aria-label="Reset"><RotateCcw className="size-3.5" /></Button>
          </Tip>
        )}
      </div>
    </div>
  );
}

function Editor({ f, value, onChange }: { f: SettingField; value: any; onChange: (v: unknown) => void }) {
  if (f.type === "bool") return <Switch checked={!!value} onChange={onChange} label={f.label} />;
  if (f.type === "enum") {
    return (
      <Select value={value ?? ""} onChange={(e) => onChange(e.target.value)} className="w-full max-w-xs">
        {f.options!.map((o) => <option key={o} value={o}>{o === "" ? "(default)" : o}</option>)}
      </Select>
    );
  }
  if (f.type === "multi") {
    const set = new Set<string>(value ?? []);
    return (
      <div className="flex flex-wrap gap-1.5">
        {f.options!.map((o) => (
          <button key={o} onClick={() => { set.has(o) ? set.delete(o) : set.add(o); onChange(f.options!.filter((x) => set.has(x))); }}
                  className={cn("rounded-md border px-2 py-0.5 text-[12.5px]",
                                set.has(o) ? "border-accent-2 bg-accent-soft text-accent" : "border-line text-ink-2")}>
            {o}
          </button>
        ))}
      </div>
    );
  }
  if (f.type === "int" || f.type === "float") {
    return (
      <Input type="number" step={f.type === "int" ? 1 : "any"} value={value ?? ""} className="max-w-[180px]"
             placeholder={f.nullable ? "default" : undefined}
             onChange={(e) => onChange(e.target.value === "" ? null : f.type === "int" ? parseInt(e.target.value, 10) : parseFloat(e.target.value))} />
    );
  }
  return <Input value={value ?? ""} onChange={(e) => onChange(e.target.value)} placeholder={f.nullable ? "default" : ""} />;
}

function SystemCheckPanel({ secrets }: { secrets?: { llm_api_key: boolean; vision_api_key: boolean } }) {
  const [probe, setProbe] = useState(false);
  const check = useQuery({ queryKey: ["check", probe], queryFn: () => api.check(probe) });
  const d = check.data;
  const ok = (v: boolean | undefined, text: React.ReactNode, warn?: string) => (
    <div className="flex items-start gap-2 py-1.5 text-[13px]">
      {v ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-good" /> : <XCircle className="mt-0.5 size-4 shrink-0 text-serious" />}
      <div>{text}{!v && warn && <div className="text-[12px] text-ink-3">{warn}</div>}</div>
    </div>
  );
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <Button size="sm" variant="outline" loading={check.isFetching && probe}
                onClick={() => { setProbe(true); check.refetch(); }}>Probe model &amp; vision (uses tokens)</Button>
        {check.isFetching && <Spinner />}
      </div>
      <ErrorNote error={check.error} />
      {d && (
        <div className="divide-y divide-line-2 rounded-lg border border-line px-3">
          {ok(d.llm.api_key, <>LLM <b>{d.llm.model}</b> via {d.llm.api}{d.llm.base_url ? ` (${d.llm.base_url})` : ""}</>,
              "No API key: set DILIGENCE_LLM__API_KEY in .env.local")}
          {d.llm.probe && ok(d.llm.probe.ok, <>Model reply: <code>{d.llm.probe.answer}</code></>)}
          {ok(d.vision.effective !== "off", <>Vision: mode <b>{d.vision.mode}</b> (effective {d.vision.effective}), model {d.vision.model}</>,
              "Figures are checked deterministically only.")}
          {d.vision.probe && ok(d.vision.probe.ok, <>Vision probe: <code>{d.vision.probe.answer}</code></>)}
          {ok(d.tools.pdf, <>PDF export: {d.tools.pdf_detail}</>)}
          {ok(d.tools.graphviz, "Graphviz (ownership charts)", "Structure charts are skipped.")}
          {ok(d.tools.icons, "Lucide icon set")}
          {ok(d.tools.sandbox !== "none", <>Execution sandbox: {d.tools.sandbox}</>, "Agents cannot run analysis code.")}
        </div>
      )}
      {secrets && (
        <div className="flex items-center gap-2 text-[12.5px] text-ink-2">
          <KeyRound className="size-3.5" />
          LLM key {secrets.llm_api_key ? "configured" : "missing"} · vision key {secrets.vision_api_key ? "configured" : "inherits LLM key"}
        </div>
      )}
    </div>
  );
}
