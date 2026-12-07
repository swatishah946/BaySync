"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { Badge, Button, Field, Input, Modal, Textarea } from "./ui";

interface Req { id: number; label: string; kind: string; approval: string; status_label: string; reason: string | null; decision_reason: string | null; decided_by: string | null }
interface Mine { operational_status: string; requests: Req[] }

/** Technician: 'Unable to continue now' (immediately unavailable, leave approval pending) and planned leave requests.
 *  A technician can never approve their own leave; only a recorded return makes them available again. */
export function TechLeave() {
  const m = useApi<Mine>("/tech/leave-requests", ["leave.", "technician.", "notification."]);
  const [stop, setStop] = useState(false);
  const [plan, setPlan] = useState(false);
  const [why, setWhy] = useState("");
  const [until, setUntil] = useState("");
  const [occupies, setOccupies] = useState(true);
  const [f, setF] = useState({ date: "", start: "10:00", end: "13:00", reason: "" });
  const { busy, run } = useAction();
  const unavailable = m.data?.operational_status === "unavailable";
  const sendStop = async () => {
    const r = await run(() => api("/tech/stop-now", { body: { reason: why || "Unable to continue", until: until || null, vehicle_occupies_bay: occupies } }), "Your manager has been told. Your work is paused.");
    if (r) { setStop(false); void m.reload(); }
  };
  const sendPlan = async () => {
    const r = await run(() => api("/tech/leave-requests", { body: f }), "Leave requested — waiting for your manager");
    if (r) { setPlan(false); void m.reload(); }
  };
  const back = async () => { if (await run(() => api("/tech/availability", { body: { kind: "return_to_work" } }), "Welcome back — you are available again")) void m.reload(); };
  const recent = (m.data?.requests ?? []).slice(0, 3);
  return (
    <div className="rounded-xl border bg-white p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-semibold text-slate-800">Availability {unavailable && <Badge tone="rose">Unavailable now</Badge>}</div>
        <div className="flex flex-wrap gap-2">
          {unavailable ? <Button size="sm" busy={busy} onClick={back}>I&apos;m back at work</Button> :
            <Button size="sm" variant="danger" onClick={() => setStop(true)}>Unable to continue now</Button>}
          <Button size="sm" variant="secondary" onClick={() => setPlan(true)}>Request leave</Button>
        </div>
      </div>
      {recent.length > 0 && <ul className="mt-2 space-y-1 text-xs">{recent.map((r) => (
        <li key={r.id} className="flex flex-wrap items-center gap-1.5"><span>{r.kind === "emergency" ? "Stopped work" : "Leave"} {r.label}</span>
          <Badge tone={r.approval === "pending" ? "amber" : r.approval === "approved" ? "teal" : "slate"}>{r.status_label}</Badge>
          {r.decision_reason && <span className="text-slate-500">“{r.decision_reason}”{r.decided_by ? ` — ${r.decided_by}` : ""}</span>}</li>))}</ul>}
      <Modal open={stop} onClose={() => setStop(false)} title="Unable to continue now"
        footer={<><Button variant="ghost" onClick={() => setStop(false)}>Cancel</Button><Button variant="danger" busy={busy} onClick={sendStop}>Stop and tell my manager</Button></>}>
        <div className="space-y-3 text-sm">
          <p>Your current job is paused with its progress saved, you become unavailable immediately and your manager is asked to approve the leave. Customers are only told once the manager has decided a new plan.</p>
          <Field label="Reason (short)"><Input value={why} onChange={(e) => setWhy(e.target.value)} placeholder="e.g. family emergency" /></Field>
          <Field label="Expected back (optional)" hint="Leave empty if you don't know"><Input type="time" value={until} onChange={(e) => setUntil(e.target.value)} /></Field>
          <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={occupies} onChange={(e) => setOccupies(e.target.checked)} />The vehicle I was working on is still on the lift / in the bay</label>
        </div>
      </Modal>
      <Modal open={plan} onClose={() => setPlan(false)} title="Request leave"
        footer={<><Button variant="ghost" onClick={() => setPlan(false)}>Cancel</Button><Button busy={busy} disabled={!f.date} onClick={sendPlan}>Send request</Button></>}>
        <div className="grid gap-3 text-sm sm:grid-cols-3">
          <Field label="Date"><Input type="date" value={f.date} onChange={(e) => setF({ ...f, date: e.target.value })} /></Field>
          <Field label="From"><Input type="time" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} /></Field>
          <Field label="To"><Input type="time" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })} /></Field>
          <div className="sm:col-span-3"><Field label="Reason"><Textarea rows={2} value={f.reason} onChange={(e) => setF({ ...f, reason: e.target.value })} /></Field></div>
          <p className="text-xs text-slate-500 sm:col-span-3">Your calendar is not changed until your manager approves. If they decline, nothing changes.</p>
        </div>
      </Modal>
    </div>
  );
}
