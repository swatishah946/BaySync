"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Badge, Button, Card, Confirm, Empty, Field, Input, Loading, Modal, Select, Textarea, cx } from "@/components/ui";
import { api, inr } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

interface Appt { id: number; date: string; slot: string; slot_iso: string; status: string; waiting: boolean; promised_pickup: string | null; committed_pickup: string | null; late_eta: string | null; concerns: string | null;
  services: { id: number; name: string }[]; vehicle: { make: string; model: string; registration: string; vin: string; mileage: number }; ro: string | null; ro_id: number | null; ro_status: string | null; arrived: boolean; estimate_paise: number; jobs?: { code: string; name: string; status: string }[] }

const UPCOMING = ["booked", "confirmed", "prechecked"];

function Inner() {
  const sp = useSearchParams();
  const list = useApi<Appt[]>("/customer/appointments", ["appointment.", "ro.", "vehicle.", "schedule.", "job."]);
  const [sel, setSel] = useState<number | null>(sp.get("id") ? Number(sp.get("id")) : null);
  if (!list.data) return <Loading />;
  const id = sel ?? list.data.find((a) => UPCOMING.includes(a.status) || a.status === "arrived")?.id ?? list.data[0]?.id;
  return (
    <div className="mx-auto grid max-w-5xl gap-4 md:grid-cols-[280px_1fr]">
      <Card title="Appointments" pad={false}>
        {list.data.length === 0 ? <div className="p-4"><Empty title="No appointments" action={<Link href="/customer/book"><Button size="sm">Book a service</Button></Link>} /></div> : (
          <ul className="divide-y">{list.data.map((a) => (
            <li key={a.id}><button onClick={() => setSel(a.id)} className={cx("w-full px-4 py-2.5 text-left text-sm hover:bg-slate-50", id === a.id && "bg-brand-50")}>
              <div className="font-medium">{a.slot}</div><div className="text-xs text-slate-500">{a.vehicle.make} {a.vehicle.model} · {a.services.map((s) => s.name).join(", ")}</div><Badge className="mt-1">{a.status.replace("_", " ")}</Badge>
            </button></li>
          ))}</ul>
        )}
      </Card>
      {id ? <Detail id={id} onChange={list.reload} /> : <Empty title="Select an appointment" />}
    </div>
  );
}

function Detail({ id, onChange }: { id: number; onChange: () => void }) {
  const a = useApi<Appt>(`/customer/appointments/${id}`, ["appointment.", "ro.", "schedule.", "job.", "vehicle."]);
  const [dlg, setDlg] = useState<null | "precheck" | "late" | "cancel" | "resched">(null);
  const { busy, run } = useAction();
  if (!a.data) return <Loading />;
  const x = a.data;
  const done = () => { setDlg(null); a.reload(); onChange(); };
  const upcoming = UPCOMING.includes(x.status);
  return (
    <Card title={<span className="flex items-center gap-2">{x.vehicle.make} {x.vehicle.model}<Badge tone="teal">{x.status}</Badge>{x.ro && <span className="text-xs font-normal text-slate-500">{x.ro}</span>}</span>}>
      <div className="space-y-4 text-sm">
        <dl className="grid grid-cols-2 gap-2">
          <div><dt className="text-xs text-slate-500">Drop-off</dt><dd className="font-medium">{x.slot}</dd></div>
          <div><dt className="text-xs text-slate-500">Confirmed pickup</dt><dd className="font-medium">{x.committed_pickup ?? x.promised_pickup ?? "—"}</dd></div>
          <div><dt className="text-xs text-slate-500">Services</dt><dd>{x.services.map((s) => s.name).join(", ")}</dd></div>
          <div><dt className="text-xs text-slate-500">Estimate</dt><dd>{inr(x.estimate_paise)} incl. GST</dd></div>
          {x.late_eta && <div><dt className="text-xs text-slate-500">Reported late arrival</dt><dd>{x.late_eta}</dd></div>}
          {x.concerns && <div className="col-span-2"><dt className="text-xs text-slate-500">Your notes</dt><dd>{x.concerns}</dd></div>}
        </dl>
        {x.jobs && x.jobs.length > 0 && (
          <div><div className="mb-1 text-xs font-semibold text-slate-600">Work on this visit</div>{x.jobs.map((j) => <div key={j.code} className="flex justify-between border-t py-1"><span>{j.name}</span><Badge tone={j.status === "done" ? "green" : j.status === "in progress" ? "blue" : "slate"}>{j.status}</Badge></div>)}</div>
        )}
        {upcoming && !x.arrived && (
          <div className="flex flex-wrap gap-2 border-t pt-3">
            {x.status === "booked" && <Button busy={busy} onClick={() => run(() => api(`/customer/appointments/${id}/confirm`, { method: "POST" }), "Attendance confirmed").then(done)}>Confirm I&apos;ll attend</Button>}
            <Button variant="secondary" onClick={() => setDlg("precheck")}>Pre-check-in</Button>
            <Button variant="secondary" onClick={() => setDlg("late")}>I&apos;m running late</Button>
            <Button variant="secondary" onClick={() => setDlg("resched")}>Reschedule</Button>
            <Button variant="ghost" onClick={() => setDlg("cancel")}>Cancel</Button>
          </div>
        )}
        {x.status === "prechecked" && <p className="text-xs text-slate-500">Pre-check-in received. Please bring your vehicle at the booked time — staff will verify VIN and mileage on arrival.</p>}
        {x.ro_id && <Link href={`/customer/messages?ro=${x.ro_id}`}><Button size="sm" variant="secondary">Message the service desk</Button></Link>}
      </div>
      {dlg === "precheck" && <PrecheckModal a={x} onClose={() => setDlg(null)} onDone={done} />}
      {dlg === "late" && <LateModal id={id} onClose={() => setDlg(null)} onDone={done} />}
      {dlg === "resched" && <ReschedModal a={x} onClose={() => setDlg(null)} onDone={done} />}
      <Confirm open={dlg === "cancel"} danger title="Cancel this appointment?" requireReason="Reason" busy={busy} onClose={() => setDlg(null)} onConfirm={(r) => run(() => api(`/customer/appointments/${id}/cancel`, { body: { reason: r } }), "Appointment cancelled").then(done)} />
    </Card>
  );
}

function PrecheckModal({ a, onClose, onDone }: { a: Appt; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ mileage: String(a.vehicle.mileage), vin: a.vehicle.vin, phone: "", concerns: a.concerns ?? "" });
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Pre-check-in" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={() => run(() => api(`/customer/appointments/${a.id}/precheck`, { body: { mileage: Number(f.mileage), vin: f.vin, phone: f.phone || undefined, concerns: f.concerns } }), "Pre-check-in sent").then((x) => x !== undefined && onDone())}>Submit</Button></>}>
      <div className="grid gap-3">
        <Field label="Current odometer (km)"><Input type="number" value={f.mileage} onChange={(e) => setF({ ...f, mileage: e.target.value })} /></Field>
        <Field label="VIN"><Input value={f.vin} onChange={(e) => setF({ ...f, vin: e.target.value })} /></Field>
        <Field label="Contact number for today (optional)"><Input value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} /></Field>
        <Field label="Concerns"><Textarea value={f.concerns} onChange={(e) => setF({ ...f, concerns: e.target.value })} /></Field>
        <p className="text-xs text-slate-500">This doesn&apos;t mark your car as arrived — staff confirm arrival when you hand over the keys.</p>
      </div>
    </Modal>
  );
}

function LateModal({ id, onClose, onDone }: { id: number; onClose: () => void; onDone: () => void }) {
  const [m, setM] = useState("15");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Running late" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={() => run(() => api(`/customer/appointments/${id}/late`, { body: { minutes: Number(m) } }), "Thanks – the workshop has been told").then((x) => x !== undefined && onDone())}>Send</Button></>}>
      <Field label="How late will you be?"><Select value={m} onChange={(e) => setM(e.target.value)}>{[10, 15, 20, 30, 45, 60, 90].map((x) => <option key={x} value={x}>{x} minutes</option>)}</Select></Field>
    </Modal>
  );
}

function ReschedModal({ a, onClose, onDone }: { a: Appt; onClose: () => void; onDone: () => void }) {
  const [date, setDate] = useState(a.date);
  const [slot, setSlot] = useState<string | null>(null);
  const slots = useApi<{ start: string; label: string; available: boolean }[]>(`/customer/slots?date=${date}&service_ids=${a.services.map((s) => s.id).join(",")}`, []);
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Reschedule" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={!slot} onClick={() => run(() => api(`/customer/appointments/${a.id}/reschedule`, { body: { slot_start: slot } }), "Rescheduled").then((x) => x !== undefined && onDone())}>Confirm new time</Button></>}>
      <div className="space-y-3"><Field label="Date"><Input type="date" value={date} onChange={(e) => { setDate(e.target.value); setSlot(null); }} /></Field>
        <div className="grid grid-cols-4 gap-1">{(slots.data || []).map((s) => <button key={s.start} disabled={!s.available} onClick={() => setSlot(s.start)} className={cx("rounded border px-1 py-1.5 text-xs", slot === s.start ? "bg-brand-600 text-white" : s.available ? "hover:border-brand-400" : "bg-slate-50 text-slate-300")}>{s.label}</button>)}</div></div>
    </Modal>
  );
}

export default function Page() { return <Suspense fallback={<Loading />}><Inner /></Suspense>; }
