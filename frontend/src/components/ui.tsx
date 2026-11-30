import * as DialogPrimitive from "@radix-ui/react-dialog";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { Loader2, X } from "lucide-react";
import { forwardRef, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode,
         type SelectHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

type Variant = "primary" | "secondary" | "ghost" | "danger" | "outline";
type Size = "sm" | "md" | "icon";

const variants: Record<Variant, string> = {
  primary: "bg-accent text-white hover:bg-accent-2 disabled:bg-ink-3",
  secondary: "bg-line-2 text-ink hover:bg-line disabled:text-ink-3",
  outline: "border border-line bg-panel text-ink hover:bg-line-2 disabled:text-ink-3",
  ghost: "text-ink-2 hover:bg-line-2 hover:text-ink disabled:text-ink-3",
  danger: "bg-critical text-white hover:bg-[#c23233] disabled:bg-ink-3",
};
const sizes: Record<Size, string> = {
  sm: "h-7 px-2.5 text-[12.5px] gap-1.5",
  md: "h-8 px-3 text-[13px] gap-2",
  icon: "h-7 w-7 justify-center",
};

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: Variant; size?: Size; loading?: boolean;
}>(({ variant = "secondary", size = "md", loading, className, children, disabled, ...rest }, ref) => (
  <button
    ref={ref}
    disabled={disabled || loading}
    className={cn("inline-flex shrink-0 items-center rounded-md font-medium transition-colors outline-none",
                  "focus-visible:ring-2 focus-visible:ring-accent-2/40 disabled:cursor-not-allowed",
                  variants[variant], sizes[size], className)}
    {...rest}
  >
    {loading && <Loader2 className="size-3.5 animate-spin" />}
    {children}
  </button>
));
Button.displayName = "Button";

export function Badge({ className, children, title }: { className?: string; children: ReactNode; title?: string }) {
  return (
    <span title={title}
          className={cn("inline-flex items-center gap-1 rounded px-1.5 py-[1px] text-[11px] font-medium whitespace-nowrap",
                        "bg-line-2 text-ink-2", className)}>
      {children}
    </span>
  );
}

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(({ className, ...rest }, ref) => (
  <input ref={ref}
         className={cn("h-8 w-full rounded-md border border-line bg-panel px-2.5 text-[13px] outline-none",
                       "placeholder:text-ink-3 focus:border-accent-2 focus:ring-2 focus:ring-accent-2/15", className)}
         {...rest} />
));
Input.displayName = "Input";

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...rest }, ref) => (
    <textarea ref={ref}
              className={cn("w-full rounded-md border border-line bg-panel px-2.5 py-2 text-[13px] leading-relaxed outline-none",
                            "placeholder:text-ink-3 focus:border-accent-2 focus:ring-2 focus:ring-accent-2/15 resize-y", className)}
              {...rest} />
  ));
Textarea.displayName = "Textarea";

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cn("h-8 rounded-md border border-line bg-panel px-2 text-[13px] outline-none",
                          "focus:border-accent-2 focus:ring-2 focus:ring-accent-2/15", className)} {...rest}>
      {children}
    </select>
  );
}

export function Switch({ checked, onChange, disabled, label }: {
  checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; label?: string;
}) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
            onClick={() => onChange(!checked)}
            className={cn("relative inline-flex h-[18px] w-8 shrink-0 items-center rounded-full transition-colors",
                          checked ? "bg-accent-2" : "bg-[#cfd3da]", disabled && "opacity-50")}>
      <span className={cn("inline-block size-3.5 rounded-full bg-white shadow transition-transform",
                          checked ? "translate-x-4" : "translate-x-0.5")} />
    </button>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={cn("size-4 animate-spin text-ink-3", className)} />;
}

export function Empty({ icon, title, children, className }: {
  icon?: ReactNode; title: string; children?: ReactNode; className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center gap-2 px-6 py-12 text-center", className)}>
      {icon && <div className="text-ink-3">{icon}</div>}
      <div className="text-[13.5px] font-medium text-ink">{title}</div>
      {children && <div className="max-w-md text-[12.5px] text-ink-2">{children}</div>}
    </div>
  );
}

export function Card({ className, children, title, actions }: {
  className?: string; children: ReactNode; title?: ReactNode; actions?: ReactNode;
}) {
  return (
    <section className={cn("rounded-lg border border-line bg-panel", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-2 border-b border-line-2 px-3.5 py-2">
          <h3 className="text-[12.5px] font-semibold tracking-wide text-ink-2 uppercase">{title}</h3>
          <div className="flex items-center gap-1">{actions}</div>
        </header>
      )}
      {children}
    </section>
  );
}

export function Tip({ content, children, side = "top" }: { content: ReactNode; children: ReactNode;
                                                            side?: "top" | "bottom" | "left" | "right" }) {
  return (
    <TooltipPrimitive.Root delayDuration={300}>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content side={side} sideOffset={5}
          className="z-50 max-w-xs rounded-md bg-ink px-2 py-1 text-[12px] leading-snug text-white shadow-lg">
          {content}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}

export const TooltipProvider = TooltipPrimitive.Provider;

export function Dialog({ open, onOpenChange, title, description, children, className, footer }: {
  open: boolean; onOpenChange: (v: boolean) => void; title: ReactNode; description?: ReactNode;
  children: ReactNode; className?: string; footer?: ReactNode;
}) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-black/30" />
        <DialogPrimitive.Content
          className={cn("fixed top-1/2 left-1/2 z-50 flex max-h-[88vh] w-[min(560px,94vw)] -translate-x-1/2 -translate-y-1/2",
                        "flex-col rounded-xl border border-line bg-panel shadow-2xl outline-none", className)}>
          <div className="flex items-start justify-between gap-3 border-b border-line-2 px-5 py-3.5">
            <div>
              <DialogPrimitive.Title className="text-[15px] font-semibold">{title}</DialogPrimitive.Title>
              {description && (
                <DialogPrimitive.Description className="mt-0.5 text-[12.5px] text-ink-2">{description}</DialogPrimitive.Description>
              )}
            </div>
            <DialogPrimitive.Close asChild>
              <Button variant="ghost" size="icon" aria-label="Close"><X className="size-4" /></Button>
            </DialogPrimitive.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-auto scroll-thin">{children}</div>
          {footer && <div className="flex justify-end gap-2 border-t border-line-2 px-5 py-3">{footer}</div>}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

export function Segmented<T extends string>({ value, onChange, options, className }: {
  value: T; onChange: (v: T) => void; options: { value: T; label: ReactNode; count?: number }[]; className?: string;
}) {
  return (
    <div className={cn("inline-flex rounded-md bg-line-2 p-0.5", className)} role="tablist">
      {options.map((o) => (
        <button key={o.value} role="tab" aria-selected={value === o.value} onClick={() => onChange(o.value)}
                className={cn("flex items-center gap-1.5 rounded px-2.5 py-1 text-[12.5px] font-medium transition-colors",
                              value === o.value ? "bg-panel text-ink shadow-sm" : "text-ink-2 hover:text-ink")}>
          {o.label}
          {o.count !== undefined && <span className="text-[11px] text-ink-3 tabular-nums">{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Kv({ k, children }: { k: ReactNode; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[110px_1fr] gap-2 py-1 text-[12.5px]">
      <div className="text-ink-2">{k}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <div className="rounded-md border border-critical/30 bg-critical-soft px-3 py-2 text-[12.5px] text-critical">
      {error instanceof Error ? error.message : String(error)}
    </div>
  );
}
