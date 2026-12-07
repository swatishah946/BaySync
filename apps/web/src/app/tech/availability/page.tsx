"use client";
import { useState } from "react";
import { Badge, Button, Card, Field, Input, Loading, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { Day } from "@/lib/types";

export default function Availability() {
  const d = useApi<Day>("/tech/day", ["technician.", "schedule."]);
  const [reason, setReason] = useState("");
  const [until, setUntil] = useState("");
  const { busy, run } = useAction();
  if (!d.data) return <Loading />;
  const report = (body: Record<string, unknown>, ok: string) => run(() => api("/tech/availability", { body: { ...body, reason } }), ok).then(() => { setReason(""); d.reload(); });
  const untilMin = until ? Number(until.split(":")[0]) * 60 + Number(until.split(":")[1]) : undefined;
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <Card title="My availability today">
        <div className="text-sm">Shift {d.data.technician.shift_label}{d.data.technician.break_label ? ` · break ${d.data.technician.break_label}` : ""}</div>
        <ul className="mt-2 space-y-1 text-sm">{d.data.availability.length === 0 ? <li className="text-slate-500">No absences recorded.</li> : d.data.availability.map((a, i) => <li key={i}><Badge tone={a.active_now ? "rose" : "slate"}>{a.kind.replace("_", " ")}</Badge> {a.label} – {a.reason}</li>)}</ul>
      </Card>
      <Card title="Report a change">
        <div className="space-y-3">
          <Field label="Reason / note"><Textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Visible to the service manager" /></Field>
          <div className="grid gap-2 sm:grid-cols-3">{[10, 15, 30].map((m) => <Button key={m} size="lg" variant="secondary" busy={busy} onClick={() => report({ kind: "break_extension", minutes: m }, `Break extended ${m} min – manager alerted`)}>Extend break +{m}</Button>)}</div>
          <div className="flex flex-wrap items-end gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3">
            <Field label="Away until (optional, default end of shift)"><Input type="time" value={until} onChange={(e) => setUntil(e.target.value)} /></Field>
            <Button size="lg" variant="danger" busy={busy} disabled={reason.trim().length < 3} onClick={() => report({ kind: "emergency_absence", until_min: untilMin }, "Unavailable now – leave is awaiting manager approval")}>Emergency absence</Button>
          </div>
          {d.data.availability.some((a) => a.active_now) && <Button size="lg" busy={busy} onClick={() => report({ kind: "return_to_work" }, "Back at work – manager notified")}>I&apos;m back at work</Button>}
          <p className="text-xs text-slate-500">Reporting creates an operational fact immediately. Your queue only changes after the manager publishes a new schedule – you&apos;ll get an alert to acknowledge.</p>
        </div>
      </Card>
    </div>
  );
}
