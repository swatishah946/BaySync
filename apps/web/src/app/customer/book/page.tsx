"use client";
import { Check } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { Badge, Button, Card, Empty, Field, Loading, Textarea, cx } from "@/components/ui";
import { api, inr, price, newKey } from "@/lib/api";
import { toast, useAction, useApi } from "@/lib/hooks";

interface Svc { id: number; name: string; minutes: number; labor_paise: number; parts_paise: number; tax_paise: number; total_paise: number }
interface Veh { id: number; make: string; model: string; registration: string }
interface Slot { start: string | null; label: string; available: boolean; remaining: number; reason: string | null; pickup_label?: string; pickup_label_waiting?: string }

const STEPS = ["Vehicle", "Services", "Date & time", "Review"];

export default function Book() {
  const router = useRouter();
  const veh = useApi<Veh[]>("/customer/vehicles", []);
  const svc = useApi<Svc[]>("/catalog/services", []);
  const [step, setStep] = useState(0);
  const [v, setV] = useState<number | null>(null);
  const [sel, setSel] = useState<number[]>([]);
  const today = new Date();
  const [date, setDate] = useState(today.toISOString().slice(0, 10));
  const [slot, setSlot] = useState<string | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [concerns, setConcerns] = useState("");
  const [key] = useState(() => newKey("book"));
  const slots = useApi<Slot[]>(sel.length ? `/customer/slots?date=${date}&service_ids=${sel.join(",")}` : null, ["appointment."]);
  const { busy, run } = useAction();
  useEffect(() => { if (veh.data?.length === 1 && v == null) setV(veh.data[0].id); }, [veh.data, v]);
  const chosen = useMemo(() => (svc.data || []).filter((s) => sel.includes(s.id)), [svc.data, sel]);
  const total = chosen.reduce((a, s) => ({ labor: a.labor + s.labor_paise, parts: a.parts + s.parts_paise, tax: a.tax + s.tax_paise, total: a.total + s.total_paise, minutes: a.minutes + s.minutes }), { labor: 0, parts: 0, tax: 0, total: 0, minutes: 0 });
  const days = Array.from({ length: 7 }, (_, i) => { const d = new Date(today); d.setDate(d.getDate() + i); return d; });
  if (!veh.data || !svc.data) return <Loading />;
  if (veh.data.length === 0) return <div className="mx-auto max-w-xl"><Empty title="Add a vehicle first" action={<Link href="/customer/vehicles?new=1"><Button>Add vehicle</Button></Link>} /></div>;
  const confirm = async () => {
    const r = await run(() => api<{ id: number; ro: string }>("/customer/bookings", { body: { vehicle_id: v, service_ids: sel, slot_start: slot, waiting, concerns: concerns || undefined }, headers: { "Idempotency-Key": key } }));
    if (r) { toast(`Booked! Reference ${r.ro}. Confirmation sent.`, "success"); router.push(`/customer/appointments?id=${r.id}`); }
  };
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <ol className="flex items-center gap-2">{STEPS.map((s, i) => (
        <li key={s} className="flex flex-1 items-center gap-2"><span className={cx("flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold", i < step ? "bg-brand-600 text-white" : i === step ? "bg-brand-100 text-brand-800 ring-2 ring-brand-500" : "bg-slate-200 text-slate-500")}>{i < step ? <Check className="h-4 w-4" /> : i + 1}</span><span className={cx("hidden text-sm sm:block", i === step ? "font-semibold" : "text-slate-500")}>{s}</span></li>
      ))}</ol>
      <Card>
        {step === 0 && (
          <div className="space-y-3"><h2 className="font-semibold">Which vehicle?</h2>
            <div className="grid gap-2 sm:grid-cols-2">{veh.data.map((x) => <button key={x.id} onClick={() => setV(x.id)} className={cx("rounded-xl border p-4 text-left", v === x.id ? "border-brand-500 bg-brand-50 ring-2 ring-brand-200" : "hover:border-slate-400")}><div className="font-medium">{x.make} {x.model}</div><div className="text-xs text-slate-500">{x.registration}</div></button>)}</div>
            <Link href="/customer/vehicles?new=1" className="text-sm text-brand-700">+ Add another vehicle</Link></div>
        )}
        {step === 1 && (
          <div className="space-y-3"><h2 className="font-semibold">Choose services</h2>
            <div className="grid gap-2">{svc.data.map((s) => (
              <label key={s.id} className={cx("flex cursor-pointer items-center gap-3 rounded-xl border p-3", sel.includes(s.id) ? "border-brand-500 bg-brand-50" : "hover:border-slate-400")}>
                <input type="checkbox" className="h-5 w-5" checked={sel.includes(s.id)} onChange={(e) => { setSel(e.target.checked ? [...sel, s.id] : sel.filter((i) => i !== s.id)); setSlot(null); }} />
                <div className="flex-1"><div className="font-medium">{s.name}</div><div className="text-xs text-slate-500">about {s.minutes} min · labour {inr(s.labor_paise)}{s.parts_paise ? ` · parts ${inr(s.parts_paise)}` : ""}</div></div>
                <div className="text-sm font-semibold">{price(s.total_paise)}</div>
              </label>
            ))}</div>
            <Field label="Anything we should know? (optional)"><Textarea value={concerns} onChange={(e) => setConcerns(e.target.value)} placeholder="e.g. squeaking noise when braking" /></Field>
          </div>
        )}
        {step === 2 && (
          <div className="space-y-3"><h2 className="font-semibold">Pick a drop-off time</h2>
            <div className="flex gap-2 overflow-x-auto pb-1">{days.map((d) => { const iso = d.toISOString().slice(0, 10); return (
              <button key={iso} onClick={() => { setDate(iso); setSlot(null); }} className={cx("min-w-[72px] rounded-xl border px-3 py-2 text-center", date === iso ? "border-brand-500 bg-brand-600 text-white" : "hover:border-slate-400")}>
                <div className="text-xs">{d.toLocaleDateString("en-IN", { weekday: "short" })}</div><div className="text-lg font-semibold">{d.getDate()}</div></button>); })}</div>
            {!slots.data ? <Loading /> : (() => {
              const open = slots.data.filter((x) => x.available);
              const picked = slots.data.find((x) => x.start === slot);
              if (open.length === 0) return (
                <div className="rounded-lg border border-dashed bg-slate-50 p-4 text-sm text-slate-600">
                  {slots.data[0]?.start === null ? "The workshop is closed on this day." :
                    slots.data.every((x) => x.reason === "This time has passed") ? "No drop-off times are left today. Please pick another day." :
                    (slots.data.find((x) => x.reason)?.reason ?? "No drop-off times are free on this day.") + " Please pick another day."}
                </div>);
              return (<>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">{slots.data.map((x) => (
                  <button key={x.start} disabled={!x.available} title={x.reason ?? undefined} onClick={() => setSlot(x.start)}
                    className={cx("rounded-lg border px-2 py-2 text-sm", slot === x.start ? "border-brand-600 bg-brand-600 text-white" : x.available ? "hover:border-brand-400" : "cursor-not-allowed bg-slate-50 text-slate-300 line-through")}>{x.label}</button>
                ))}</div>
                {picked && <div className="rounded-lg bg-brand-50 p-3 text-sm text-brand-900">
                  Estimated pickup around <b>{waiting ? picked.pickup_label_waiting : picked.pickup_label}</b>. The workshop confirms the exact time once a technician is assigned, and you&apos;ll be told straight away if it changes.</div>}
              </>);
            })()}
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4" checked={waiting} onChange={(e) => setWaiting(e.target.checked)} />I&apos;ll wait at the dealership</label>
          </div>
        )}
        {step === 3 && (
          <div className="space-y-3"><h2 className="font-semibold">Review & confirm</h2>
            <dl className="grid grid-cols-3 gap-2 text-sm">
              <dt className="text-slate-500">Vehicle</dt><dd className="col-span-2">{veh.data.find((x) => x.id === v)?.make} {veh.data.find((x) => x.id === v)?.model}</dd>
              <dt className="text-slate-500">Services</dt><dd className="col-span-2">{chosen.map((s) => s.name).join(", ")} (~{total.minutes} min)</dd>
              <dt className="text-slate-500">Drop-off</dt><dd className="col-span-2">{slot && new Date(slot).toLocaleString("en-IN", { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: true })} {waiting && <Badge tone="violet">waiting</Badge>}</dd>
              <dt className="text-slate-500">Pickup</dt><dd className="col-span-2">Around {(() => { const x = slots.data?.find((y) => y.start === slot); return waiting ? x?.pickup_label_waiting : x?.pickup_label; })()}<div className="text-xs text-slate-500">Confirmed by the workshop after planning.</div></dd>
              <dt className="text-slate-500">Estimate</dt><dd className="col-span-2">Labour {inr(total.labor)} + parts {inr(total.parts)} + GST {inr(total.tax)} = <b>{inr(total.total)}</b><div className="text-xs text-slate-500">Final bill covers only work you approve. Extra work always needs your approval first.</div></dd>
            </dl>
          </div>
        )}
        <div className="mt-5 flex justify-between border-t pt-4">
          <Button variant="secondary" disabled={step === 0} onClick={() => setStep(step - 1)}>Back</Button>
          {step < 3 ? <Button disabled={(step === 0 && !v) || (step === 1 && !sel.length) || (step === 2 && !slot)} onClick={() => setStep(step + 1)}>Continue</Button>
            : <Button busy={busy} onClick={confirm}>Confirm booking</Button>}
        </div>
      </Card>
    </div>
  );
}
