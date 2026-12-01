import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function fmtTokens(n: number | null | undefined): string {
  if (!n) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 100_000 ? 0 : 1)}k`;
  return String(n);
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  const today = new Date();
  if (d.toDateString() === today.toDateString()) {
    return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function humanize(s: string): string {
  return s.replace(/_/g, " ");
}

export const STATUS_LABEL: Record<string, string> = {
  new: "New",
  clarifying: "Scoping",
  awaiting_source: "Waiting for a source",
  await_scope_confirmation: "Scope review",
  investigating: "Investigating",
  await_budget_decision: "Investigating",
  synthesizing: "Writing",
  illustrating: "Illustrating",
  publishing: "Publishing",
  await_report_review: "Report review",
  done: "Complete",
  failed: "Failed",
};

export const RISK_STYLE: Record<string, { label: string; cls: string }> = {
  high: { label: "High", cls: "bg-critical text-white" },
  elevated: { label: "Elevated", cls: "bg-serious text-white" },
  moderate: { label: "Moderate", cls: "bg-warning text-ink" },
  low: { label: "Low", cls: "bg-good text-white" },
  insufficient_information: { label: "Insufficient info", cls: "bg-ink-3 text-white" },
};

export const QUESTION_STATUS: Record<string, { label: string; cls: string }> = {
  open: { label: "Open", cls: "bg-line-2 text-ink-2" },
  answered: { label: "Answered", cls: "bg-good-soft text-[#08791a]" },
  partial: { label: "Partly answered", cls: "bg-warning-soft text-[#8a6100]" },
  unverifiable: { label: "Unverifiable", cls: "bg-[#ececec] text-ink-2" },
  dropped: { label: "Dropped", cls: "bg-line-2 text-ink-3" },
};

export const CLAIM_STATUS: Record<string, { label: string; cls: string }> = {
  open: { label: "Open", cls: "bg-line-2 text-ink-2" },
  supported: { label: "Supported", cls: "bg-good-soft text-[#08791a]" },
  weakened: { label: "Weakened", cls: "bg-warning-soft text-[#8a6100]" },
  refuted: { label: "Refuted", cls: "bg-critical-soft text-critical" },
  unverifiable: { label: "Unverifiable", cls: "bg-[#ececec] text-ink-2" },
};

export const SEVERITY: Record<string, { label: string; cls: string }> = {
  high: { label: "High", cls: "bg-critical-soft text-critical" },
  medium: { label: "Medium", cls: "bg-serious-soft text-[#b4531e]" },
  low: { label: "Low", cls: "bg-warning-soft text-[#8a6100]" },
  unverified: { label: "Unverified", cls: "bg-[#ececec] text-ink-2" },
};

export const RELIABILITY: Record<string, { label: string; cls: string }> = {
  high: { label: "High reliability", cls: "bg-good-soft text-[#08791a]" },
  medium: { label: "Medium reliability", cls: "bg-warning-soft text-[#8a6100]" },
  low: { label: "Low reliability", cls: "bg-critical-soft text-critical" },
  unassessed: { label: "Unassessed", cls: "bg-line-2 text-ink-2" },
};

/** Split text into plain parts and [n] citation groups (numbers). */
export function splitCitations(text: string): (string | number[])[] {
  const out: (string | number[])[] = [];
  const re = /\[(?!(?:1[89]|2[01])\d\d\])(\d{1,4}(?:\s*[,;–-]\s*\d{1,4})*)\](?!\()/g;  // "[2024] SGHC 84" is not a citation
  let pos = 0;
  for (const m of text.matchAll(re)) {
    if (m.index! > pos) out.push(text.slice(pos, m.index));
    const nums: number[] = [];
    for (const part of m[1].split(/\s*[,;]\s*/)) {
      const r = part.match(/^(\d+)\s*[–-]\s*(\d+)$/);
      if (r) { for (let i = +r[1]; i <= +r[2] && i - +r[1] <= 20; i++) nums.push(i); }
      else if (part) nums.push(+part);
    }
    out.push(nums);
    pos = m.index! + m[0].length;
  }
  if (pos < text.length) out.push(text.slice(pos));
  return out;
}

export const ANNOTATION_KINDS: { value: string; label: string }[] = [
  { value: "factual_error", label: "Factual error" },
  { value: "wording", label: "Wording" },
  { value: "missing", label: "Missing" },
  { value: "remove", label: "Remove" },
  { value: "figure", label: "Figure" },
  { value: "question", label: "Question" },
  { value: "other", label: "Other" },
];

export function uid(prefix = "id"): string {
  return `${prefix}-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`;
}
