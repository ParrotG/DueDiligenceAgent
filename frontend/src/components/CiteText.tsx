import { useUi } from "@/lib/store";
import { splitCitations } from "@/lib/utils";

/** Text with clickable [n] citations that open the reference drawer. */
export function CiteText({ text, className }: { text: string; className?: string }) {
  const openDrawer = useUi((s) => s.openDrawer);
  return (
    <span className={className}>
      {splitCitations(text || "").map((part, i) => typeof part === "string" ? <span key={i}>{part}</span> : (
        <span key={i} className="whitespace-nowrap text-accent-2">
          [{part.map((n, j) => (
            <span key={n}>
              {j > 0 && ", "}
              <button className="hover:underline" onClick={(e) => { e.stopPropagation(); openDrawer({ type: "reference", n }); }}>{n}</button>
            </span>
          ))}]
        </span>
      ))}
    </span>
  );
}

/** A list of reference numbers as citation links. */
export function RefList({ refs }: { refs: number[] }) {
  if (!refs.length) return <span className="text-ink-3">–</span>;
  return <CiteText text={`[${refs.join(", ")}]`} />;
}
