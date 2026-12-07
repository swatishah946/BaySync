"use client";
import { Plus, Siren } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { OfferPanel } from "@/components/OfferPanel";
import { Suspense, useEffect, useState } from "react";
import { PhotoThumb } from "@/components/Photo";
import { Badge, Button, Card, Confirm, Empty, ErrorBox, Field, Input, Loading, Modal, PageHeader, Select, Textarea, cx } from "@/components/ui";
import { api, inr } from "@/lib/api";
import { toast, useAction, useApi } from "@/lib/hooks";
import { useServiceDate, withDate } from "@/lib/serviceDate";

interface Appt { id: number; slot_time: string; status: string; waiting: boolean; walk_in: boolean; promised_pickup: string | null; committed_pickup: string | null; services: { name: string }[]; vehicle: { make: string; model: string; registration: string }; customer: { name: string }; ro_id: number | null; ro: string | null; ro_status: string | null; arrived: boolean; arrived_at: string | null; verification: string | null; late_eta: string | null; priority: number }
interface QuoteItemV { id: number; description: string; severity: string; parts_paise: number; labor_paise: number; tax_paise: number; total_paise: number; est_minutes: number; decision: string; photo_id: number | null }
interface QuoteV { id: number; revision: number; status: string; items: QuoteItemV[]; total_paise: number; sent_at: string | null; decided_at: string | null; consent_method: string | null; consent_reason: string | null }
interface Finding { id: number; job_id: number; description: string; severity: string; est_minutes: number; required_skill: string; parts: { sku: string; qty: number }[]; attachment_id: number | null; status: string; technician: string; at: string }
interface RO {
  id: number; number: string; status: string; customer: { id: number; name: string; phone: string; email: string }; vehicle: { make: string; model: string; registration: string; vin: string; mileage: number };
  waiting: boolean; concerns: string | null; expected_arrival: string | null; arrived_at: string | null; verified_vin: string | null; verified_mileage: number | null; verification_status: string;
  promised_pickup: string | null; committed_pickup: string | null; qc_passed: boolean; ready_at: string | null; collected_at: string | null;
  jobs: { id: number; code: string; name: string; status: string; est_minutes: number; actual_start: string | null; actual_end: string | null; defer_reason: string | null; labor_paise: number }[];
  parts: { id: number; job_id: number; part: string; qty: number; status: string; eta: string | null; supplier: string | null; note: string | null }[];
  findings: Finding[]; quotes: QuoteV[]; invoices: { id: number; number: string | null; status: string; payment_status: string; total_paise: number; balance_paise: number }[];
  appointment: Appt | null;
}

function Inner() {
  const sp = useSearchParams();
  const router = useRouter();
  const [roId, setRoId] = useState<number | null>(sp.get("ro") ? Number(sp.get("ro")) : null);
  const [bookOpen, setBookOpen] = useState(false);
  const [walkOpen, setWalkOpen] = useState(false);
  const sd = useServiceDate();
  const appts = useApi<Appt[]>(withDate("/manager/appointments", sd), ["appointment.", "vehicle.", "ro.", "schedule.", "job.", "disruption."]);
  useEffect(() => { if (sp.get("ro")) setRoId(Number(sp.get("ro"))); }, [sp]);
  return (
    <div className="space-y-4">
      <PageHeader title="Appointments & repair orders" sub="Diary, arrival verification, extra-work quotes, quality check and checkout"
        actions={<><Button variant="secondary" onClick={() => setBookOpen(true)}><Plus className="h-4 w-4" />Booking for customer</Button><Button variant="danger" onClick={() => setWalkOpen(true)}><Siren className="h-4 w-4" />Urgent walk-in</Button></>} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        <Card title="Today's diary" pad={false}>
          {!appts.data ? <Loading /> : appts.data.length === 0 ? <div className="p-4"><Empty title="No appointments today" /></div> : (
            <ul className="divide-y">
              {appts.data.map((a) => (
                <li key={a.id}>
                  <button onClick={() => { setRoId(a.ro_id); router.replace(withDate(`/manager/appointments?ro=${a.ro_id}`, sd)); }} className={cx("flex w-full items-start gap-3 px-4 py-2.5 text-left text-sm hover:bg-slate-50", roId === a.ro_id && "bg-brand-50")}>
                    <div className="w-16 shrink-0 text-xs font-semibold text-slate-700">{a.slot_time}</div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5"><span className="font-medium">{a.ro}</span><span className="text-slate-600">{a.customer.name}</span>
                        {a.walk_in && <Badge tone="rose">walk-in</Badge>}{a.waiting && <Badge tone="violet">waiting</Badge>}</div>
                      <div className="truncate text-xs text-slate-500">{a.vehicle.make} {a.vehicle.model} · {a.services.map((s) => s.name).join(", ")}</div>
                    </div>
                    <div className="flex flex-col items-end gap-1 text-xs">
                      <Badge tone={a.status === "arrived" ? "teal" : a.status === "no_show" || a.status === "cancelled" ? "rose" : a.status === "prechecked" ? "blue" : "slate"}>{a.status}</Badge>
                      {a.verification === "mismatch" && <Badge tone="rose">verify</Badge>}
                      <span className="text-slate-400">pickup {a.committed_pickup || a.promised_pickup}</span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
        {roId ? <RoDetail id={roId} /> : <Card><Empty title="Select a repair order" body="Arrival check-in, quotes, readiness and billing live here." /></Card>}
      </div>
      <BookingModal open={bookOpen} onClose={() => setBookOpen(false)} />
      <WalkInModal open={walkOpen} onClose={() => setWalkOpen(false)} onCreated={(id) => { setWalkOpen(false); setRoId(id); }} />
    </div>
  );
}

function RoDetail({ id }: { id: number }) {
  const ro = useApi<RO>(`/manager/ros/${id}`, ["*"]);
  const sp = useSearchParams();
  const [offerOpen, setOfferOpen] = useState(sp.get("offer") === "1");
  const { busy, run } = useAction();
  const [arr, setArr] = useState({ vin: "", mileage: "", source: "odometer (staff)" });
  const [doc, setDoc] = useState<{ vin: string | null; registration: string | null; evidence: string | null; method: string; source: string; message?: string; checks: { field: string; document: string; record: string; match: boolean }[]; mileage_note: string } | null>(null);
  const [dlg, setDlg] = useState<null | "noshow" | "ready" | "cancel" | "close" | "verify_ok" | "verify_change">(null);
  const [delta, setDelta] = useState("15");
  const [quoteOpen, setQuoteOpen] = useState(false);
  const [verbal, setVerbal] = useState<QuoteV | null>(null);
  useEffect(() => { if (ro.data) { setArr({ vin: "", mileage: "", source: "odometer (staff)" }); setDoc(null); } }, [ro.data?.id]); // eslint-disable-line
  if (ro.error && !ro.data) return <ErrorBox error={ro.error} retry={ro.reload} />;
  if (!ro.data) return <Loading />;
  const r = ro.data;
  const post = (path: string, body: unknown, ok: string) => run(() => api(path, { body }), ok).then(() => ro.reload());
  const newFindings = r.findings.filter((f) => f.status === "new");
  const inv = r.invoices.find((i) => i.status !== "void");
  return (
    <Card title={<span className="flex items-center gap-2">{r.number}<Badge tone="teal">{r.status}</Badge>{r.waiting && <Badge tone="violet">customer waiting</Badge>}</span>}
      actions={<span className="flex items-center gap-3">{!["ready", "invoiced", "closed", "cancelled"].includes(r.status) && <button onClick={() => setOfferOpen(true)} className="text-xs text-brand-700 hover:underline">Offer a new time</button>}<Link href={`/manager/messages?ro=${r.id}`} className="text-xs text-brand-700 hover:underline">Message customer</Link></span>}>
      <OfferPanel open={offerOpen} roId={r.id} customer={r.customer.name} onClose={() => { setOfferOpen(false); void ro.reload(); }} />
      <div className="space-y-4 text-sm">
        <div className="grid gap-3 md:grid-cols-2">
          <div><div className="text-xs text-slate-500">Customer</div><div className="font-medium">{r.customer.name}</div><div className="text-xs text-slate-500">{r.customer.phone} · {r.customer.email}</div></div>
          <div><div className="text-xs text-slate-500">Vehicle</div><div className="font-medium">{r.vehicle.make} {r.vehicle.model} · {r.vehicle.registration}</div><div className="text-xs text-slate-500">VIN {r.vehicle.vin} · {r.vehicle.mileage.toLocaleString("en-IN")} km</div></div>
          <div><div className="text-xs text-slate-500">Arrival</div><div>{r.arrived_at ? `Arrived ${r.arrived_at}` : `Expected ${r.expected_arrival}`} {r.appointment?.late_eta && <Badge tone="amber">late, ETA {r.appointment.late_eta}</Badge>}</div></div>
          <div><div className="text-xs text-slate-500">Pickup</div><div>Promised {r.promised_pickup} · committed {r.committed_pickup}</div></div>
        </div>
        {r.concerns && <div className="rounded-md bg-slate-50 p-2 text-xs"><b>Customer concern:</b> {r.concerns}</div>}

        {!r.arrived_at && r.status !== "cancelled" && (
          <div className="rounded-lg border border-brand-200 bg-brand-50/50 p-3">
            <div className="mb-2 text-xs font-semibold">Physical arrival check-in (a booking or pre-check-in is not an arrival)</div>
            <div className="mb-2 rounded-md bg-white p-2 text-xs">
              <div className="font-medium text-slate-700">Registration document (optional evidence)</div>
              <input type="file" accept="application/pdf,image/jpeg,image/png" className="mt-1 text-xs" onChange={async (e) => {
                const f = e.target.files?.[0]; if (!f) return;
                const fd = new FormData(); fd.append("file", f);
                const out = await run(() => api<NonNullable<typeof doc>>(`/manager/ros/${r.id}/registration`, { body: fd }));
                if (out) { setDoc(out); if (out.vin) setArr((a) => ({ ...a, vin: out.vin! })); }
              }} />
              {doc && (
                <div className="mt-1 space-y-0.5">
                  <div>Read by: <b>{doc.method}</b> ({doc.source === "ai" ? "AI" : doc.source === "rules" ? "text extraction" : "not readable"}){doc.message ? ` — ${doc.message}` : ""}</div>
                  {doc.evidence && <div className="text-slate-500">Evidence: “{doc.evidence}”</div>}
                  {doc.checks.map((c) => <div key={c.field} className={c.match ? "text-emerald-700" : "text-rose-700"}>{c.field}: document {c.document} · record {c.record ?? "—"} {c.match ? "✓ matches" : "✗ differs"}</div>)}
                  <div className="text-slate-500">{doc.mileage_note} The VIN field below was filled from the document — check it against the vehicle and correct it if needed.</div>
                </div>
              )}
            </div>
            <div className="grid grid-cols-3 gap-2">
              <Field label="VIN on vehicle (read it)"><Input value={arr.vin} placeholder={`record: ${r.vehicle.vin}`} onChange={(e) => setArr({ ...arr, vin: e.target.value })} /></Field>
              <Field label="Odometer (km)"><Input type="number" value={arr.mileage} placeholder={`last: ${r.vehicle.mileage}`} onChange={(e) => setArr({ ...arr, mileage: e.target.value })} /></Field>
              <Field label="Mileage source"><select className="w-full rounded-md border px-2 py-1.5 text-sm" value={arr.source} onChange={(e) => setArr({ ...arr, source: e.target.value })}>
                <option value="odometer (staff)">Odometer read by staff</option><option value="customer pre-check">Customer pre-check value</option></select></Field>
            </div>
            <div className="mt-2 flex gap-2">
              <Button size="sm" busy={busy} disabled={arr.vin.length < 5 || !arr.mileage} onClick={async () => { const x = await run(() => api<{ mismatches: string[]; already?: boolean }>(`/manager/ros/${r.id}/arrive`, { body: { vin: arr.vin, mileage: Number(arr.mileage), mileage_source: arr.source } })); if (x) { toast(x.already ? "Already marked arrived (no change)" : x.mismatches.length ? `Arrived with verification alert:\n${x.mismatches.join("\n")}` : "Vehicle arrived and verified", x.mismatches.length ? "warning" : "success"); ro.reload(); } }}>Verify & mark arrived</Button>
              <Button size="sm" variant="secondary" onClick={() => setDlg("noshow")}>Confirm no-show</Button>
              {r.appointment && <Button size="sm" variant="ghost" onClick={() => setDlg("cancel")}>Cancel booking</Button>}
            </div>
          </div>
        )}
        {r.verification_status === "mismatch" && (
          <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs">
            <div className="font-semibold text-rose-800">Check-in mismatch: recorded VIN {r.verified_vin}, {r.verified_mileage?.toLocaleString("en-IN")} km vs record {r.vehicle.vin}, {r.vehicle.mileage.toLocaleString("en-IN")} km</div>
            <div className="mt-2 flex flex-wrap gap-2"><Button size="sm" variant="secondary" onClick={() => setDlg("verify_ok")}>Verified – correct the record (no replan)</Button><Button size="sm" variant="warning" onClick={() => setDlg("verify_change")}>Material change – adjust work</Button></div>
          </div>
        )}

        <div>
          <div className="mb-1 text-xs font-semibold text-slate-700">Jobs</div>
          <table className="w-full text-xs"><tbody>{r.jobs.map((j) => (
            <tr key={j.id} className="border-t"><td className="py-1 font-medium">{j.code}</td><td>{j.name}</td><td>{j.est_minutes} min</td><td><Badge tone={j.status === "completed" ? "green" : j.status === "active" ? "blue" : j.status === "deferred" ? "slate" : "amber"}>{j.status}</Badge></td><td className="text-slate-500">{j.actual_start ? `${j.actual_start}–${j.actual_end ?? "…"}` : j.defer_reason}</td><td className="text-right">{inr(j.labor_paise)}</td></tr>
          ))}</tbody></table>
          {r.parts.length > 0 && <div className="mt-1 text-xs text-slate-500">Parts: {r.parts.map((p) => `${p.part} ×${p.qty} (${p.status}${p.eta ? ", ETA " + p.eta : ""})`).join("; ")}</div>}
        </div>

        <div>
          <div className="mb-1 flex items-center justify-between"><span className="text-xs font-semibold text-slate-700">Inspection findings & quotes</span>{newFindings.length > 0 && <Button size="sm" onClick={() => setQuoteOpen(true)}>Prepare quote ({newFindings.length})</Button>}</div>
          {r.findings.length === 0 && <p className="text-xs text-slate-500">No extra work reported.</p>}
          {r.findings.map((f) => (
            <div key={f.id} className="mb-1 flex gap-2 rounded-md border p-2 text-xs">
              {f.attachment_id && <PhotoThumb id={f.attachment_id} />}
              <div><div className="font-medium">{f.description} <Badge tone={f.severity === "safety" || f.severity === "high" ? "rose" : "amber"}>{f.severity}</Badge> <Badge>{f.status}</Badge></div><div className="text-slate-500">{f.technician} · {f.at} · {f.est_minutes} min · {f.required_skill}{f.parts.length ? ` · parts ${f.parts.map((p) => `${p.sku}×${p.qty}`).join(", ")}` : ""}</div></div>
            </div>
          ))}
          {r.quotes.map((q) => (
            <div key={q.id} className="mt-2 rounded-md border p-2 text-xs">
              <div className="flex items-center gap-2 font-medium">Quote rev {q.revision}<Badge tone={q.status === "sent" ? "amber" : q.status === "decided" ? "green" : "slate"}>{q.status}</Badge><span className="ml-auto">{inr(q.total_paise)}</span></div>
              {q.items.map((i) => <div key={i.id} className="flex justify-between text-slate-600"><span>{i.description} ({i.est_minutes} min)</span><span>{inr(i.total_paise)} · <b className={i.decision === "approved" ? "text-emerald-700" : i.decision === "declined" ? "text-rose-700" : ""}>{i.decision}</b></span></div>)}
              {q.consent_method && <div className="text-slate-500">Consent: {q.consent_method} {q.decided_at}{q.consent_reason ? ` – ${q.consent_reason}` : ""}</div>}
              <div className="mt-1 flex gap-2">
                {q.status === "draft" && <Button size="sm" onClick={() => post(`/manager/quotes/${q.id}/send`, {}, "Quote sent to customer")}>Send to customer</Button>}
                {q.status === "sent" && <Button size="sm" variant="secondary" onClick={() => setVerbal(q)}>Record verbal consent</Button>}
              </div>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap gap-2 border-t pt-3">
          {["open", "active"].includes(r.status) && <Button size="sm" onClick={() => setDlg("ready")}>Quality check passed – mark ready</Button>}
          {r.status === "ready" && !inv && <Button size="sm" onClick={async () => { await run(() => api(`/billing/ros/${r.id}/invoice`, { method: "POST" }), "Draft invoice created"); window.location.href = "/manager/billing"; }}>Create invoice</Button>}
          {inv && <Link href={`/manager/billing?invoice=${inv.id}`}><Button size="sm" variant="secondary">Invoice {inv.number ?? "draft"} · {inv.payment_status} · balance {inr(inv.balance_paise)}</Button></Link>}
          {["ready", "invoiced"].includes(r.status) && !r.collected_at && <Button size="sm" variant="secondary" onClick={() => post(`/manager/ros/${r.id}/collect`, {}, "Collection recorded")}>Record collection</Button>}
          {r.collected_at && r.status !== "closed" && <Button size="sm" variant="secondary" onClick={() => setDlg("close")}>Close repair order</Button>}
          {r.collected_at && <span className="self-center text-xs text-slate-500">Collected {r.collected_at}</span>}
        </div>
      </div>

      <Confirm open={dlg === "noshow"} title={`Confirm no-show for ${r.number}?`} body="Frees the slot; the planner suggests advancing ready work. The customer is notified." requireReason="Note" busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/ros/${r.id}/no-show`, { note: n }, "No-show confirmed").then(() => setDlg(null))} />
      <Confirm open={dlg === "cancel"} title="Cancel booking" requireReason="Reason" danger busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/appointments/${r.appointment!.id}/cancel`, { reason: n }, "Booking cancelled").then(() => setDlg(null))} />
      <Confirm open={dlg === "ready"} title="Mark ready for pickup" body="All required work must be complete. The customer gets a ready notice." requireReason="Quality-check note" busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/ros/${r.id}/ready`, { note: n }, "Marked ready; customer notified").then(() => setDlg(null))} />
      <Confirm open={dlg === "close"} title="Close repair order" body={inv && inv.balance_paise > 0 ? `Outstanding balance ${inr(inv.balance_paise)} – an authorized reason is required.` : "Balance settled."} requireReason="Reason / note" busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/ros/${r.id}/close`, { reason: n }, "Repair order closed").then(() => setDlg(null))} />
      <Confirm open={dlg === "verify_ok"} title="Record verified details" body="The vehicle record is corrected. No bay replan is triggered for an ordinary mismatch." requireReason="Verification note" busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/ros/${r.id}/verification`, { action: "record_correct", note: n }, "Verified").then(() => setDlg(null))} />
      <Confirm open={dlg === "verify_change"} title="Material change from verified details" body={<Field label="Change in job duration (minutes, +/-)"><Input type="number" value={delta} onChange={(e) => setDelta(e.target.value)} /></Field>} requireReason="What changed?" busy={busy} onClose={() => setDlg(null)} onConfirm={(n) => post(`/manager/ros/${r.id}/verification`, { action: "material_change", note: n, duration_delta: Number(delta) }, "Planning fact created").then(() => setDlg(null))} />
      <QuoteBuilder open={quoteOpen} ro={r} findings={newFindings} onClose={() => setQuoteOpen(false)} onDone={() => { setQuoteOpen(false); ro.reload(); }} />
      {verbal && <VerbalConsent q={verbal} onClose={() => setVerbal(null)} onDone={() => { setVerbal(null); ro.reload(); }} />}
    </Card>
  );
}

function QuoteBuilder({ open, ro, findings, onClose, onDone }: { open: boolean; ro: RO; findings: Finding[]; onClose: () => void; onDone: () => void }) {
  const [items, setItems] = useState<Record<number, { include: boolean; labor: string; desc: string }>>({});
  const [note, setNote] = useState("");
  const { busy, run } = useAction();
  useEffect(() => { if (open) setItems(Object.fromEntries(findings.map((f) => [f.id, { include: true, labor: "", desc: f.description }]))); }, [open, findings]);
  const submit = (send: boolean) => run(() => api(`/manager/ros/${ro.id}/quotes`, { body: {
    note, send, items: findings.filter((f) => items[f.id]?.include).map((f) => ({ finding_id: f.id, description: items[f.id].desc, severity: f.severity, parts: f.parts, est_minutes: f.est_minutes,
      labor_paise: items[f.id].labor ? Math.round(Number(items[f.id].labor) * 100) : undefined, required_skill: f.required_skill, bay_capability: f.required_skill === "electrical" || f.required_skill === "diagnostics" || f.required_skill === "ac" ? "general" : "lift",
      certification: f.required_skill === "brakes" ? "brake_cert" : undefined })) } }), send ? "Quote sent to customer" : "Quote saved as draft").then((x) => x && onDone());
  return (
    <Modal open={open} onClose={onClose} title={`Itemized quote – ${ro.number}`} wide footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button variant="secondary" busy={busy} onClick={() => submit(false)}>Save draft</Button><Button busy={busy} onClick={() => submit(true)}>Send to customer</Button></>}>
      <div className="space-y-3 text-sm">
        <p className="text-xs text-slate-500">Parts are priced server-side from the catalogue; labour defaults to ₹1,200/hour × estimated minutes unless overridden. Technicians never set prices.</p>
        {findings.map((f) => (
          <div key={f.id} className="rounded-lg border p-3">
            <label className="flex items-center gap-2 font-medium"><input type="checkbox" checked={items[f.id]?.include ?? true} onChange={(e) => setItems({ ...items, [f.id]: { ...items[f.id], include: e.target.checked } })} />Include</label>
            <div className="mt-2 grid gap-2 md:grid-cols-3">
              <Field label="Description (customer-facing)"><Input value={items[f.id]?.desc ?? ""} onChange={(e) => setItems({ ...items, [f.id]: { ...items[f.id], desc: e.target.value } })} /></Field>
              <Field label="Labour override (₹, optional)"><Input type="number" min={0} value={items[f.id]?.labor ?? ""} onChange={(e) => setItems({ ...items, [f.id]: { ...items[f.id], labor: e.target.value } })} placeholder={`default ₹${Math.ceil(1200 * f.est_minutes / 60)}`} /></Field>
              <div className="text-xs text-slate-600"><div>{f.est_minutes} min · {f.required_skill} · {f.severity}</div><div>Parts: {f.parts.map((p) => `${p.sku}×${p.qty}`).join(", ") || "none"}</div></div>
            </div>
          </div>
        ))}
        <Field label="Note to customer (optional)"><Textarea value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

function VerbalConsent({ q, onClose, onDone }: { q: QuoteV; onClose: () => void; onDone: () => void }) {
  const [dec, setDec] = useState<Record<number, string>>(Object.fromEntries(q.items.map((i) => [i.id, "approved"])));
  const [reason, setReason] = useState("");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Record verbal consent" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={reason.trim().length < 5} onClick={() => run(() => api(`/manager/quotes/${q.id}/verbal-consent`, { body: { decisions: dec, revision: q.revision, reason } }), "Consent recorded").then((x) => x && onDone())}>Record decision</Button></>}>
      <div className="space-y-2 text-sm">
        {q.items.map((i) => (
          <div key={i.id} className="flex items-center justify-between gap-2"><span>{i.description} ({inr(i.total_paise)})</span>
            <Select className="w-32" value={dec[i.id]} onChange={(e) => setDec({ ...dec, [i.id]: e.target.value })}><option value="approved">Approved</option><option value="declined">Declined</option></Select></div>
        ))}
        <Field label="Reason & context (who, how, when)"><Textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Customer approved by phone at 11:05 AM, spoke with Anita" /></Field>
      </div>
    </Modal>
  );
}

interface Cust { id: number; name: string; phone: string; vehicles: { id: number; label: string; vin: string; mileage: number }[] }
interface Svc { id: number; name: string; minutes: number; total_paise?: number }

function BookingModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const custs = useApi<Cust[]>(open ? `/manager/customers?q=${encodeURIComponent(q)}` : null, []);
  const svcs = useApi<Svc[]>(open ? "/catalog/services" : null, []);
  const [c, setC] = useState<Cust | null>(null);
  const [v, setV] = useState("");
  const [s, setS] = useState<number[]>([]);
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const slots = useApi<{ start: string; label: string; available: boolean; reason: string | null }[]>(open && s.length ? `/manager/slots?date=${date}&service_ids=${s.join(",")}` : null, ["appointment."]);
  const [slot, setSlot] = useState("");
  const [waiting, setWaiting] = useState(false);
  const { busy, run } = useAction();
  return (
    <Modal open={open} onClose={onClose} title="Create booking on behalf of a customer" wide footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={!c || !v || !s.length || !slot} onClick={() => run(() => api("/manager/bookings", { body: { customer_id: c!.id, vehicle_id: Number(v), service_ids: s, slot_start: slot, waiting } }), "Booking created").then((x) => x && onClose())}>Book</Button></>}>
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-2">
          <Field label="Find customer"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, phone or email" /></Field>
          <div className="max-h-40 overflow-y-auto rounded border">{(custs.data || []).map((x) => <button key={x.id} onClick={() => { setC(x); setV(""); }} className={cx("block w-full px-3 py-1.5 text-left text-sm hover:bg-slate-50", c?.id === x.id && "bg-brand-50")}>{x.name} <span className="text-xs text-slate-500">{x.phone}</span></button>)}</div>
          {c && <Field label="Vehicle"><Select value={v} onChange={(e) => setV(e.target.value)}><option value="">Choose…</option>{c.vehicles.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</Select></Field>}
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={waiting} onChange={(e) => setWaiting(e.target.checked)} />Customer will wait on site</label>
        </div>
        <div className="space-y-2">
          <Field label="Services">{(svcs.data || []).map((x) => <label key={x.id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={s.includes(x.id)} onChange={(e) => setS(e.target.checked ? [...s, x.id] : s.filter((i) => i !== x.id))} />{x.name} <span className="text-xs text-slate-500">{x.minutes} min</span></label>)}</Field>
          <Field label="Date"><Input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
          <div className="grid grid-cols-3 gap-1">{(slots.data || []).map((x) => <button key={x.start} disabled={!x.available} title={x.reason || ""} onClick={() => setSlot(x.start)} className={cx("rounded border px-1 py-1 text-xs", slot === x.start ? "border-brand-600 bg-brand-600 text-white" : x.available ? "hover:border-brand-400" : "cursor-not-allowed bg-slate-50 text-slate-300 line-through")}>{x.label}</button>)}</div>
        </div>
      </div>
    </Modal>
  );
}

function WalkInModal({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (roId: number) => void }) {
  const [q, setQ] = useState("");
  const custs = useApi<Cust[]>(open ? `/manager/customers?q=${encodeURIComponent(q)}` : null, []);
  const svcs = useApi<Svc[]>(open ? "/catalog/services" : null, []);
  const [c, setC] = useState<Cust | null>(null);
  const [v, setV] = useState("");
  const [nc, setNc] = useState({ name: "", phone: "", make: "", model: "", registration: "", vin: "", mileage: "" });
  const [s, setS] = useState<number[]>([]);
  const [waiting, setWaiting] = useState(true);
  const [concerns, setConcerns] = useState("");
  const { busy, run } = useAction();
  const submit = () => run(() => api<{ ro_id: number; number: string }>("/manager/walk-in", { body: c ? { customer_id: c.id, vehicle_id: Number(v), service_ids: s, waiting, concerns } :
    { new_customer: { name: nc.name, phone: nc.phone }, new_vehicle: { make: nc.make, model: nc.model, registration: nc.registration, vin: nc.vin, mileage: Number(nc.mileage || 0) }, service_ids: s, waiting, concerns } }))
    .then((x) => { if (x) { toast(`${x.number} created – recovery candidates are being generated`, "success"); onCreated(x.ro_id); } });
  return (
    <Modal open={open} onClose={onClose} title="Urgent walk-in (vehicle on site)" wide footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button variant="danger" busy={busy} disabled={!s.length || (c ? !v : !nc.name || !nc.vin)} onClick={submit}>Create urgent RO</Button></>}>
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-2">
          <Field label="Existing customer"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search…" /></Field>
          <div className="max-h-32 overflow-y-auto rounded border">{(custs.data || []).slice(0, 8).map((x) => <button key={x.id} onClick={() => { setC(c?.id === x.id ? null : x); setV(""); }} className={cx("block w-full px-3 py-1 text-left text-sm hover:bg-slate-50", c?.id === x.id && "bg-brand-50")}>{x.name}</button>)}</div>
          {c ? <Field label="Vehicle"><Select value={v} onChange={(e) => setV(e.target.value)}><option value="">Choose…</option>{c.vehicles.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</Select></Field> : (
            <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-2">
              <div className="col-span-2 text-xs font-medium text-slate-600">…or a new customer & vehicle</div>
              {(["name", "phone", "make", "model", "registration", "vin", "mileage"] as const).map((k) => <Input key={k} placeholder={k} value={nc[k]} onChange={(e) => setNc({ ...nc, [k]: e.target.value })} />)}
            </div>
          )}
        </div>
        <div className="space-y-2">
          <Field label="Services">{(svcs.data || []).map((x) => <label key={x.id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={s.includes(x.id)} onChange={(e) => setS(e.target.checked ? [...s, x.id] : s.filter((i) => i !== x.id))} />{x.name}</label>)}</Field>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={waiting} onChange={(e) => setWaiting(e.target.checked)} />Customer waiting</label>
          <Field label="Concern"><Textarea value={concerns} onChange={(e) => setConcerns(e.target.value)} /></Field>
        </div>
      </div>
    </Modal>
  );
}

export default function Page() {
  return <Suspense fallback={<Loading />}><Inner /></Suspense>;
}
