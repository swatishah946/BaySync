"use client";
import { AlertTriangle, CheckCircle2, Info, Loader2, X, XCircle } from "lucide-react";
import React, { useEffect, useState } from "react";
import { onToast, Toast } from "@/lib/hooks";

export function cx(...c: (string | false | null | undefined | 0)[]) {
  return c.filter(Boolean).join(" ");
}

type BtnVariant = "primary" | "secondary" | "ghost" | "danger" | "warning";
export function Button({ variant = "primary", size = "md", busy, className, children, ...rest }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: BtnVariant; size?: "sm" | "md" | "lg"; busy?: boolean }) {
  const v = {
    primary: "bg-brand-600 text-white hover:bg-brand-700 disabled:bg-brand-200",
    secondary: "bg-white text-slate-700 border border-slate-300 hover:bg-slate-50 disabled:text-slate-400",
    ghost: "text-slate-600 hover:bg-slate-100",
    danger: "bg-rose-600 text-white hover:bg-rose-700 disabled:bg-rose-200",
    warning: "bg-amber-500 text-white hover:bg-amber-600 disabled:bg-amber-200",
  }[variant];
  const s = { sm: "px-2.5 py-1 text-xs", md: "px-3.5 py-2 text-sm", lg: "px-5 py-3 text-base" }[size];
  return (
    <button {...rest} disabled={rest.disabled || busy}
      className={cx("inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-1 disabled:cursor-not-allowed", v, s, className)}>
      {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
      {children}
    </button>
  );
}

export function Card({ title, actions, children, className, pad = true }: { title?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={cx("rounded-xl border border-slate-200 bg-white shadow-card", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-2.5">
          <h2 className="text-sm font-semibold text-slate-800">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-4" : ""}>{children}</div>
    </section>
  );
}

const TONES: Record<string, string> = {
  slate: "bg-slate-100 text-slate-700 ring-slate-200",
  teal: "bg-brand-50 text-brand-700 ring-brand-200",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  rose: "bg-rose-50 text-rose-700 ring-rose-200",
  blue: "bg-sky-50 text-sky-700 ring-sky-200",
  violet: "bg-violet-50 text-violet-700 ring-violet-200",
};
export function Badge({ tone = "slate", children, className }: { tone?: keyof typeof TONES | string; children: React.ReactNode; className?: string }) {
  return <span className={cx("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset", TONES[tone] || TONES.slate, className)}>{children}</span>;
}

export const STATUS_STYLE: Record<string, { tone: string; label: string; bar: string }> = {
  scheduled: { tone: "slate", label: "Scheduled", bar: "bg-slate-200 border-slate-400 text-slate-800" },
  ready: { tone: "teal", label: "Ready", bar: "bg-brand-100 border-brand-500 text-brand-800" },
  active: { tone: "blue", label: "Active", bar: "bg-sky-200 border-sky-600 text-sky-900" },
  paused: { tone: "violet", label: "Paused", bar: "bg-violet-100 border-violet-500 text-violet-900" },
  blocked: { tone: "rose", label: "Blocked", bar: "bg-rose-100 border-rose-500 text-rose-900" },
  completed: { tone: "green", label: "Completed", bar: "bg-emerald-100 border-emerald-500 text-emerald-900" },
  unscheduled: { tone: "amber", label: "Unassigned", bar: "bg-amber-100 border-amber-500 text-amber-900" },
  at_risk: { tone: "amber", label: "At risk", bar: "" },
  deferred: { tone: "slate", label: "Deferred", bar: "" },
};
export function StatusBadge({ status, atRisk }: { status: string; atRisk?: boolean }) {
  const s = STATUS_STYLE[status] || { tone: "slate", label: status };
  return (
    <span className="inline-flex items-center gap-1">
      <Badge tone={s.tone}>{s.label}</Badge>
      {atRisk && <Badge tone="amber"><AlertTriangle className="h-3 w-3" aria-hidden />At risk</Badge>}
    </span>
  );
}

export function Severity({ level }: { level: string }) {
  const tone = { low: "slate", medium: "amber", high: "rose", critical: "rose", safety: "rose" }[level] || "slate";
  return <Badge tone={tone} className={level === "critical" ? "font-bold" : ""}>{level}</Badge>;
}

export function Modal({ open, onClose, title, children, footer, wide }: { open: boolean; onClose: () => void; title: string; children: React.ReactNode; footer?: React.ReactNode; wide?: boolean }) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/40 p-0 sm:items-center sm:p-4" role="dialog" aria-modal="true" aria-label={title} onMouseDown={onClose}>
      <div className={cx("max-h-[92vh] w-full overflow-hidden rounded-t-2xl bg-white shadow-xl sm:rounded-2xl", wide ? "sm:max-w-4xl" : "sm:max-w-lg")} onMouseDown={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b px-5 py-3">
          <h3 className="font-semibold text-slate-800">{title}</h3>
          <button onClick={onClose} className="rounded p-1 text-slate-500 hover:bg-slate-100" aria-label="Close"><X className="h-5 w-5" /></button>
        </div>
        <div className="max-h-[70vh] overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t bg-slate-50 px-5 py-3">{footer}</div>}
      </div>
    </div>
  );
}

export function Drawer({ open, onClose, title, children }: { open: boolean; onClose: () => void; title: string; children: React.ReactNode }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-slate-900/30" onMouseDown={onClose} role="dialog" aria-modal="true" aria-label={title}>
      <aside className="h-full w-full max-w-md overflow-y-auto bg-white shadow-2xl" onMouseDown={(e) => e.stopPropagation()}>
        <div className="sticky top-0 z-10 flex items-center justify-between border-b bg-white px-5 py-3">
          <h3 className="font-semibold text-slate-800">{title}</h3>
          <button onClick={onClose} className="rounded p-1 text-slate-500 hover:bg-slate-100" aria-label="Close"><X className="h-5 w-5" /></button>
        </div>
        <div className="p-5">{children}</div>
      </aside>
    </div>
  );
}

export function Field({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-slate-700">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-slate-500">{hint}</span>}
    </label>
  );
}
const inputCls = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800 shadow-sm focus:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-200 disabled:bg-slate-50";
export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(function Input(p, ref) {
  return <input ref={ref} {...p} className={cx(inputCls, p.className)} />;
});
export function Select(p: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...p} className={cx(inputCls, p.className)} />;
}
export function Textarea(p: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea rows={3} {...p} className={cx(inputCls, p.className)} />;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return <div className="flex items-center gap-2 p-6 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />{label}</div>;
}
export function ErrorBox({ error, retry }: { error: string; retry?: () => void }) {
  return (
    <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
      <span className="flex items-center gap-2"><XCircle className="h-4 w-4" />{error}</span>
      {retry && <Button size="sm" variant="secondary" onClick={retry}>Retry</Button>}
    </div>
  );
}
export function Empty({ title, body, action }: { title: string; body?: string; action?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-slate-300 p-6 text-center">
      <p className="text-sm font-medium text-slate-700">{title}</p>
      {body && <p className="mt-1 text-xs text-slate-500">{body}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}

export function PageHeader({ title, sub, actions }: { title: string; sub?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">{title}</h1>
        {sub && <p className="mt-0.5 text-sm text-slate-500">{sub}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Stat({ label, value, tone = "slate", href, hint }: { label: string; value: React.ReactNode; tone?: string; href?: string; hint?: string }) {
  const body = (
    <div className={cx("rounded-xl border bg-white p-3 shadow-card transition", href && "hover:border-brand-300 hover:shadow")}>
      <div className="text-xs font-medium text-slate-500">{label}</div>
      <div className={cx("mt-1 text-2xl font-semibold", { rose: "text-rose-600", amber: "text-amber-600", teal: "text-brand-700", slate: "text-slate-800" }[tone])}>{value}</div>
      {hint && <div className="mt-0.5 text-[11px] text-slate-400">{hint}</div>}
    </div>
  );
  return href ? <a href={href}>{body}</a> : body;
}

export function Tabs<T extends string>({ value, onChange, tabs }: { value: T; onChange: (v: T) => void; tabs: { value: T; label: React.ReactNode }[] }) {
  return (
    <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5" role="tablist">
      {tabs.map((t) => (
        <button key={t.value} role="tab" aria-selected={value === t.value} onClick={() => onChange(t.value)}
          className={cx("rounded-md px-3 py-1.5 text-sm font-medium transition", value === t.value ? "bg-white text-brand-700 shadow" : "text-slate-600 hover:text-slate-900")}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Toaster() {
  const [items, setItems] = useState<Toast[]>([]);
  useEffect(() => onToast((t) => {
    setItems((x) => [...x.slice(-3), t]);
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== t.id)), t.kind === "error" ? 7000 : 4000);
  }), []);
  return (
    <div className="pointer-events-none fixed bottom-20 right-4 z-[60] flex w-80 flex-col gap-2 sm:bottom-4" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className={cx("pointer-events-auto flex items-start gap-2 rounded-lg border p-3 text-sm shadow-lg",
          { success: "border-emerald-200 bg-emerald-50 text-emerald-900", error: "border-rose-200 bg-rose-50 text-rose-900", info: "border-sky-200 bg-white text-slate-800", warning: "border-amber-200 bg-amber-50 text-amber-900" }[t.kind])}>
          {t.kind === "success" ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> : t.kind === "error" ? <XCircle className="mt-0.5 h-4 w-4 shrink-0" /> : t.kind === "warning" ? <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /> : <Info className="mt-0.5 h-4 w-4 shrink-0" />}
          <span className="whitespace-pre-line">{t.text}</span>
        </div>
      ))}
    </div>
  );
}

export function Confirm({ open, title, body, confirmLabel = "Confirm", onConfirm, onClose, busy, requireReason, danger }:
  { open: boolean; title: string; body?: React.ReactNode; confirmLabel?: string; onConfirm: (reason: string) => void; onClose: () => void; busy?: boolean; requireReason?: string; danger?: boolean }) {
  const [reason, setReason] = useState("");
  useEffect(() => { if (open) setReason(""); }, [open]);
  return (
    <Modal open={open} onClose={onClose} title={title} footer={<>
      <Button variant="secondary" onClick={onClose}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} busy={busy} disabled={!!requireReason && reason.trim().length < 3} onClick={() => onConfirm(reason)}>{confirmLabel}</Button>
    </>}>
      <div className="space-y-3 text-sm text-slate-700">
        {body}
        {requireReason && <Field label={requireReason}><Textarea value={reason} onChange={(e) => setReason(e.target.value)} autoFocus /></Field>}
      </div>
    </Modal>
  );
}
