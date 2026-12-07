"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { Badge, Button, Empty, Field, Input, Loading, Modal, Select } from "./ui";

export interface SlotOption {
  date: string; date_label: string; start: number; start_label: string; finish: number; finish_label: string;
  dropoff_label: string; tech_id: number; tech: string; bay: string; bay_id: number; original_technician: boolean;
  plan: { job_id: number; service: string; tech: string; bay: string; start: number; end: number }[];
}
interface Slots { options: SlotOption[]; blocker?: string | null; parts_followup?: boolean }
export interface OfferV {
  id: number; ro_id: number; ro: string; customer: string; vehicle: string; date: string; date_label: string;
  start_label: string; finish_label: string; dropoff_label: string; services: string[]; technician: string | null;
  status: string; expires_label: string; channel: string | null; note: string | null; response_note: string | null;
  overnight?: { on_site?: boolean; arrangement?: string | null; occupies_lift?: boolean } | null;
}

const STATUS: Record<string, { tone: string; label: string }> = {
  offered: { tone: "amber", label: "Awaiting customer" }, held: { tone: "amber", label: "Held" },
  accepted: { tone: "teal", label: "Accepted · booked" }, declined: { tone: "rose", label: "Declined" },
  other_time_requested: { tone: "violet", label: "Asked for another time" }, expired: { tone: "slate", label: "Expired" },
  withdrawn: { tone: "slate", label: "Withdrawn" }, failed: { tone: "rose", label: "Slot taken" },
};

/** Offer slot / Choose another time / Contact customer / Record phone response — for one visit. */
export function OfferPanel({ roId, open, onClose, customer, initialDate = "", explanation, partsHref }: { roId: number | null; open: boolean; onClose: () => void; customer?: string; initialDate?: string; explanation?: React.ReactNode; partsHref?: string }) {
  const [slots, setSlots] = useState<Slots | null>(null);
  const [offers, setOffers] = useState<OfferV[]>([]);
  const [from, setFrom] = useState(initialDate);
  const [after, setAfter] = useState("");
  const [note, setNote] = useState("");
  const [onSite, setOnSite] = useState(false);
  const [arrangement, setArrangement] = useState("");
  const [lift, setLift] = useState(false);
  const [phone, setPhone] = useState<{ id: number; decision: string; note: string } | null>(null);
  const { busy, run } = useAction();

  const sequence = useRef(0);
  const load = useCallback(async () => {
    if (!roId) return;
    const request = ++sequence.current;
    const q = new URLSearchParams();
    if (from) q.set("from_date", from);
    if (after) q.set("after", after);
    setSlots(null);
    const [s, o] = await Promise.all([
      api<Slots>(`/manager/ros/${roId}/slots${q.toString() ? `?${q}` : ""}`).catch(() => ({ options: [], blocker: "Could not search the calendar" })),
      api<OfferV[]>(`/manager/ros/${roId}/offers`).catch(() => []),
    ]);
    if (sequence.current !== request) return;
    setSlots(s as Slots);
    setOffers(o as OfferV[]);
  }, [roId, from, after]);
  useEffect(() => { if (open) void load(); return () => { sequence.current++; }; }, [open, load]);

  const live = offers.find((o) => o.status === "offered" || o.status === "held");
  const offer = async (s: SlotOption) => {
    const r = await run(() => api<OfferV>(`/manager/ros/${roId}/offers`, { body: { date: s.date, start: s.start, tech_id: s.tech_id, note, on_site: onSite, overnight_arrangement: arrangement, occupies_lift: lift } }), "Offer sent to the customer");
    if (r) void load();
  };
  const record = async () => {
    if (!phone) return;
    const r = await run(() => api(`/manager/offers/${phone.id}/phone-response`, { body: { decision: phone.decision, note: phone.note } }), "Phone response recorded");
    if (r) { setPhone(null); void load(); }
  };
  const withdraw = async (id: number) => { if (await run(() => api(`/manager/offers/${id}/withdraw`, { body: {} }), "Offer withdrawn")) void load(); };

  return (
    <Modal open={open} onClose={onClose} wide title={`New time for ${customer ?? "this visit"}`}>
      <div className="space-y-4 text-sm">
        {explanation}
        {offers.length > 0 && <div className="space-y-2">
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Offers for this visit</div>
          {offers.map((o) => {
            const st = STATUS[o.status] ?? { tone: "slate", label: o.status };
            return <div key={o.id} className="rounded-lg border p-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div><span className="font-medium">{o.date_label}, {o.start_label}–{o.finish_label}</span> · {o.technician} <Badge tone={st.tone}>{st.label}</Badge></div>
                {(o.status === "offered" || o.status === "held") && <div className="flex gap-1.5">
                  <Button size="sm" variant="secondary" onClick={() => setPhone({ id: o.id, decision: "accept", note: "" })}>Record phone response</Button>
                  <Button size="sm" variant="ghost" busy={busy} onClick={() => withdraw(o.id)}>Withdraw</Button>
                </div>}
              </div>
              <div className="mt-1 text-xs text-slate-500">
                {o.status === "offered" ? `Hold expires ${o.expires_label}. Drop-off by ${o.dropoff_label}.` : o.channel ? `Answered via ${o.channel}.` : ""}
                {o.response_note ? ` Customer: “${o.response_note}”` : ""}
              </div>
            </div>;
          })}
        </div>}

        {phone && <div className="rounded-lg border border-brand-200 bg-brand-50 p-3">
          <div className="mb-2 font-medium">What did the customer say on the phone?</div>
          <div className="grid gap-2 sm:grid-cols-2">
            <Field label="Answer"><Select value={phone.decision} onChange={(e) => setPhone({ ...phone, decision: e.target.value })}>
              <option value="accept">Accepted this time</option><option value="decline">Declined</option><option value="other_time">Wants another time</option></Select></Field>
            <Field label="Note (optional)"><Input value={phone.note} onChange={(e) => setPhone({ ...phone, note: e.target.value })} placeholder="e.g. prefers Saturday morning" /></Field>
          </div>
          <div className="mt-2 flex gap-2"><Button size="sm" busy={busy} onClick={record}>Save response</Button><Button size="sm" variant="ghost" onClick={() => setPhone(null)}>Cancel</Button></div>
        </div>}

        <div>
          <div className="mb-1 flex flex-wrap items-end gap-2">
            <Field label="Search from date"><Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
            <Field label="Not before"><Input type="time" value={after} onChange={(e) => setAfter(e.target.value)} /></Field>
            <Button size="sm" variant="secondary" onClick={() => void load()}>Choose another time</Button>
            <Link href={`/manager/messages?ro=${roId}`}><Button size="sm" variant="ghost">Contact customer</Button></Link>
          </div>
          {!slots ? <Loading label="Searching technician, bay and vehicle calendars…" /> :
            slots.blocker && slots.options.length === 0 ? <Empty title={slots.parts_followup ? "Parts counter follow-up needed" : "No time can be offered yet"} body={slots.blocker} /> :
            slots.options.length === 0 ? <Empty title="No free slot in the next days" body="Try a later start date or contact the customer." /> :
            <div className="grid gap-2 md:grid-cols-3">
              {slots.options.map((s, i) => (
                <div key={i} className="rounded-lg border p-2.5">
                  <div className="font-semibold">{s.date_label}</div>
                  <div className="text-base">{s.start_label} – {s.finish_label}</div>
                  <div className="text-xs text-slate-600">{s.tech}{s.original_technician ? " (same technician)" : ""} · {s.bay}</div>
                  <div className="text-xs text-slate-500">Drop off by {s.dropoff_label}</div>
                  {s.plan.length > 1 && <ul className="mt-1 text-[11px] text-slate-500">{s.plan.map((p) => <li key={p.job_id}>{p.service}: {p.tech}, {p.bay}</li>)}</ul>}
                  <Button className="mt-2 w-full" size="sm" busy={busy} disabled={!!live} onClick={() => offer(s)}>{live ? "An offer is already open" : "Offer slot"}</Button>
                </div>
              ))}
            </div>}
          {slots?.parts_followup && partsHref && <Link className="font-medium underline" href={partsHref}>Open parts desk to confirm delivery</Link>}
          {slots?.blocker && slots.options.length > 0 && <p className="mt-1 text-xs text-amber-700">{slots.blocker}</p>}
        </div>
        <details className="rounded-lg border p-2.5">
          <summary className="cursor-pointer text-xs font-medium text-slate-700">Note and overnight arrangements (optional)</summary>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <Field label="Message to the customer"><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Priya, who knows your car, will finish it" /></Field>
            <Field label="Overnight arrangement"><Input value={arrangement} onChange={(e) => setArrangement(e.target.value)} placeholder="e.g. car stays in the secure yard" /></Field>
            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={onSite} onChange={(e) => setOnSite(e.target.checked)} />Vehicle stays on site overnight</label>
            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={lift} onChange={(e) => setLift(e.target.checked)} />Vehicle keeps a lift occupied</label>
          </div>
        </details>
        <p className="text-[11px] text-slate-500">The slot is held for the customer until it expires. When they accept, BaySync re-checks technician, bay and vehicle, books the whole visit once and sends one notification.</p>
      </div>
    </Modal>
  );
}
