import { HttpAgent } from "@ag-ui/client";
import type { Interrupt, Message } from "@ag-ui/core";
import { useQueryClient } from "@tanstack/react-query";
import { Bot, Eraser, Send, ShieldQuestion, Square, Wrench, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api } from "@/lib/api";
import { connection } from "@/lib/live";
import { useUi, type Focus } from "@/lib/store";
import { cn, uid } from "@/lib/utils";
import { Button, Spinner, Textarea, Tip } from "./ui";

const SUGGESTIONS = [
  "What is the status and what needs my attention?",
  "Which questions are still open, and why?",
  "Summarise the key risks with their references.",
];

function focusContext(f: Focus | null): { description: string; value: string }[] {
  if (!f) return [];
  switch (f.type) {
    case "block":
      return [{ description: `Report v${f.version} block ${f.id}${f.section ? ` (section "${f.section}")` : ""} the reviewer selected`,
                value: f.text }];
    case "reference": return [{ description: "Reference the reviewer is looking at", value: `[${f.n}]` }];
    case "claim": return [{ description: "Board claim the reviewer is looking at", value: f.id }];
    case "source": return [{ description: "Archived source the reviewer is looking at", value: f.id + (f.quote ? ` (quote: "${f.quote.slice(0, 300)}")` : "") }];
    case "figure": return [{ description: "Figure the reviewer selected", value: f.id }];
    case "annotation": return [{ description: "Annotation the reviewer selected", value: f.id }];
    default: return [];
  }
}

function focusLabel(f: Focus): string {
  if (f.type === "block") return `${f.section || "Report"} · ${f.id}`;
  if (f.type === "reference") return `reference [${f.n}]`;
  return `${f.type} ${f.id}`;
}

export function CopilotPanel({ caseId }: { caseId: string }) {
  const agent = useMemo(() => new HttpAgent({ url: "/api/agui/copilot", threadId: caseId }), [caseId]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<Interrupt[]>([]);
  const [running, setRunning] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const focus = useUi((s) => s.focus);
  const setFocus = useUi((s) => s.setFocus);
  const qc = useQueryClient();
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    api.chat(caseId).then((rows) => {
      if (!alive) return;
      agent.messages = rows as Message[];
      setMessages(rows as Message[]);
      setLoaded(true);
    }).catch(() => setLoaded(true));
    const sub = agent.subscribe({ onMessagesChanged: ({ messages }) => setMessages([...messages]) });
    return () => { alive = false; sub.unsubscribe(); agent.abortRun(); };
  }, [agent, caseId]);

  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages, pending, running]);

  const run = async (params: Parameters<HttpAgent["runAgent"]>[0]) => {
    setRunning(true);
    setError(null);
    try {
      await agent.runAgent({ ...params, context: focusContext(focus) }, {
        onRunErrorEvent: ({ event }) => setError((event as any).message ?? "assistant error"),
      });
    } catch (e: any) {
      if (e?.name !== "AbortError") setError(String(e?.message ?? e));
    } finally {
      setPending([...agent.pendingInterrupts]);
      setRunning(false);
      for (const k of ["annotations", "case", "interrupt", "board"]) qc.invalidateQueries({ queryKey: [k, caseId] });
      void connection()?.attach();   // the assistant may have resumed / answered the workflow
    }
  };

  const send = (text: string) => {
    const content = text.trim();
    if (!content || running) return;
    // A new message declines approvals nobody answered (AG-UI: every open interrupt needs a resume entry).
    const resume = agent.pendingInterrupts.map((i) => ({ interruptId: i.id, status: "cancelled" as const }));
    agent.messages = [...agent.messages, { id: uid("u"), role: "user", content } as Message];
    setMessages([...agent.messages]);
    setInput("");
    void run(resume.length ? { resume } : {});
  };

  const decide = (i: Interrupt, approved: boolean) =>
    run({ resume: [{ interruptId: i.id, status: "resolved", payload: { approved } }] });

  const clear = async () => {
    await api.clearChat(caseId);
    agent.messages = [];
    agent.pendingInterrupts = [];
    setMessages([]);
    setPending([]);
  };

  const results = useMemo(() => {
    const map: Record<string, string> = {};
    for (const m of messages) if (m.role === "tool") map[(m as any).toolCallId] = String((m as any).content ?? "");
    return map;
  }, [messages]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-line-2 px-3 py-2">
        <Bot className="size-4 text-accent" />
        <span className="text-[12px] font-semibold tracking-wide text-ink-2 uppercase">Case assistant</span>
        <Tip content="Clear conversation">
          <Button variant="ghost" size="icon" className="ml-auto" aria-label="Clear" onClick={clear} disabled={running}>
            <Eraser className="size-3.5" />
          </Button>
        </Tip>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2 scroll-thin">
        {!loaded && <Spinner />}
        {loaded && !messages.length && (
          <div className="flex flex-col gap-2 py-4">
            <div className="text-[12.5px] text-ink-2">Ask about the case, or tell the assistant what to change. Actions that affect the
              workflow wait for your approval.</div>
            {SUGGESTIONS.map((s) => (
              <button key={s} onClick={() => send(s)}
                      className="rounded-md border border-line px-2.5 py-1.5 text-left text-[12.5px] text-ink-2 hover:border-accent-2 hover:text-accent">
                {s}
              </button>
            ))}
          </div>
        )}
        <div className="flex flex-col gap-2.5">
          {messages.map((m) => <MessageView key={m.id} m={m} results={results} />)}
          {pending.map((i) => (
            <div key={i.id} className="rounded-lg border border-warning/60 bg-warning-soft p-2.5 text-[12.5px]">
              <div className="mb-1 flex items-center gap-1.5 font-medium text-[#6d4d00]"><ShieldQuestion className="size-3.5" /> Approve this action?</div>
              <div className="font-mono text-[12px]">{String(i.metadata?.tool_name ?? "tool")}</div>
              <pre className="mt-1 max-h-32 overflow-auto rounded bg-panel px-2 py-1 font-mono text-[11.5px] whitespace-pre-wrap scroll-thin">
                {JSON.stringify(i.metadata?.tool_input ?? {}, null, 2)}
              </pre>
              <div className="mt-2 flex justify-end gap-2">
                <Button size="sm" variant="outline" disabled={running} onClick={() => decide(i, false)}>Reject</Button>
                <Button size="sm" variant="primary" disabled={running} onClick={() => decide(i, true)}>Approve</Button>
              </div>
            </div>
          ))}
          {running && <div className="flex items-center gap-2 text-[12px] text-ink-3"><Spinner className="size-3.5" /> working…</div>}
          {error && <div className="rounded-md bg-critical-soft px-2.5 py-1.5 text-[12px] text-critical">{error}</div>}
        </div>
        <div ref={end} />
      </div>
      <div className="border-t border-line-2 p-2.5">
        {focus && focusContext(focus).length > 0 && (
          <div className="mb-1.5 flex items-center gap-1.5">
            <span className="inline-flex max-w-full items-center gap-1 truncate rounded-full bg-accent-soft px-2 py-0.5 text-[11.5px] text-accent">
              Context: {focusLabel(focus)}
            </span>
            <button aria-label="Clear context" onClick={() => setFocus(null)} className="text-ink-3 hover:text-ink"><X className="size-3" /></button>
          </div>
        )}
        <div className="flex items-end gap-2">
          <Textarea rows={2} value={input} onChange={(e) => setInput(e.target.value)} className="max-h-40 min-h-[40px] resize-none"
                    placeholder={pending.length ? "Answer the approval above, or write to decline it" : "Ask or instruct… (Enter to send)"}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input); } }} />
          {running ? (
            <Button size="icon" variant="outline" aria-label="Stop" onClick={() => agent.abortRun()}><Square className="size-3.5" /></Button>
          ) : (
            <Button size="icon" variant="primary" aria-label="Send" disabled={!input.trim()} onClick={() => send(input)}>
              <Send className="size-3.5" />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

function MessageView({ m, results }: { m: Message; results: Record<string, string> }) {
  const [open, setOpen] = useState<string | null>(null);
  if (m.role === "user") {
    const text = typeof m.content === "string" ? m.content : (m.content as any[]).map((p) => p.text ?? "").join(" ");
    return <div className="ml-6 self-end rounded-lg bg-accent px-3 py-2 text-[13px] whitespace-pre-wrap text-white">{text}</div>;
  }
  if (m.role === "assistant") {
    const calls = (m as any).toolCalls as { id: string; function: { name: string; arguments: string } }[] | undefined;
    return (
      <div className="mr-4 flex flex-col gap-1">
        {calls?.map((c) => (
          <div key={c.id} className="rounded-md bg-canvas text-[12px]">
            <button onClick={() => setOpen(open === c.id ? null : c.id)} className="flex w-full items-center gap-1.5 px-2 py-1 text-left">
              <Wrench className={cn("size-3", results[c.id] !== undefined ? "text-ink-3" : "pulse-dot text-accent-2")} />
              <span className="font-mono text-accent">{c.function.name}</span>
              <span className="truncate font-mono text-ink-3">{c.function.arguments}</span>
            </button>
            {open === c.id && results[c.id] && (
              <pre className="max-h-48 overflow-auto border-t border-line-2 px-2 py-1 font-mono text-[11px] whitespace-pre-wrap text-ink-2 scroll-thin">
                {results[c.id]}
              </pre>
            )}
          </div>
        ))}
        {m.content && (
          <div className="prose-sm text-[13px] leading-relaxed">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{String(m.content)}</ReactMarkdown>
          </div>
        )}
      </div>
    );
  }
  return null;
}
