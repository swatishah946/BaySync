"use client";
import { AlertTriangle, PackageCheck, Truck } from "lucide-react";
import { useState } from "react";
import { api, inr } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { Badge, Button, Card, Confirm, Empty, ErrorBox, Field, Input, Loading, Modal, Select, Tabs, cx } from "./ui";
import { dateLabel, setServiceDate, useServiceDate, withDate } from "@/lib/serviceDate";

function HistoryModal({ r, onClose }: { r: { id: number; part: string; vehicle: string }; onClose: () => void }) {
  const h = useApi<{ status: string; supplier: string | null; eta: string | null; events: { at: string; what: string; actor: string; detail: string }[] }>(`/parts/job-parts/${r.id}/history`, ["part."]);
  return (
    <Modal open onClose={onClose} title={`${r.part} — ${r.vehicle}`}>
      {!h.data ? <Loading /> : (
        <div className="space-y-2 text-sm">
          <div className="text-xs text-slate-600">Now: <b>{h.data.status}</b>{h.data.supplier ? ` · ${h.data.supplier}` : ""}{h.data.eta ? ` · ETA ${h.data.eta}` : ""}</div>
          {h.data.events.length === 0 ? <Empty title="No history recorded yet" /> : (
            <ol className="space-y-1">{h.data.events.map((e, i) => <li key={i} className="rounded border px-2 py-1 text-xs"><b>{e.what}</b>{e.detail ? ` — ${e.detail}` : ""}<div className="text-slate-500">{e.at} · {e.actor}</div></li>)}</ol>
          )}
        </div>
      )}
    </Modal>
  );
}

interface Req { id: number; job: string; job_name: string; job_status: string; ro: string; vehicle: string; part: string; sku: string; qty: number; status: string; eta: string | null; supplier: string | null; note: string | null; on_hand: number; reserved: number; available: number; required_by: string; overdue_eta: boolean; alternatives: number; risk: string | null }
interface Opt { offer_id: number | null; supplier: string; kind: string; eta_label: string; unit_price_paise: number; delivery_paise: number; reliability: number; secured: boolean; parts_cost_paise: number; delay_vs_required_min: number; expected_delay_min: number; delay_penalty_paise: number; total_score_paise: number; projected_finish_label?: string; protects_pickup?: boolean; status_label: string; rank: number }
interface Sourcing { job: string; ro: string; part: string; qty: number; required_by_label: string; promised_pickup_label: string | null; penalty_per_hour_paise: number; options: Opt[] }

const TONE: Record<string, string> = { needed: "amber", reserved: "teal", ordered: "blue", delayed: "rose", issued: "green", problem: "rose" };

function RequestDates() {
  const dates = useApi<string[]>("/parts/request-dates", ["part.", "job.", "ro."]);
  if (!dates.data?.length) return null;
  return <label className="mt-3 block text-sm">Open requests on another service date
    <select className="ml-2 rounded border p-1" value="" onChange={e => e.target.value && setServiceDate(e.target.value)}>
      <option value="">Choose date</option>
      {dates.data.map(day => <option key={day} value={day}>{dateLabel(day)}</option>)}
    </select>
  </label>;
}

type RequestAction = "request" | "delay" | "receive";
const requestLabels = { request: "Request part", delay: "Delay / ETA", receive: "Receive delivery" };

function NewRequest({ action, close, saved }: { action: RequestAction; close: () => void; saved: (date: string) => void }) {
  const jobs = useApi<{ id: number; date: string; label: string }[]>("/parts/request-jobs", ["job.", "ro."]);
  const parts = useApi<StockRow[]>("/parts/stock", ["part."]);
  const [job, setJob] = useState("");
  const [part, setPart] = useState("");
  const [qty, setQty] = useState("1");
  const [eta, setEta] = useState("");
  const { busy, run } = useAction();
  const save = async () => {
    const [day, time] = eta.split("T");
    const result = await run(() => api<{ date: string }>("/parts/requests", { body: {
      job_id: Number(job), part_id: Number(part), qty: Number(qty), action,
      delay: action === "delay" ? { eta_date: day, eta_time: time } : undefined,
    } }), "Part request saved");
    if (result) saved(result.date);
  };
  return <Modal open title={requestLabels[action]} onClose={close} footer={<>
    <Button variant="secondary" onClick={close}>Cancel</Button>
    <Button busy={busy} disabled={!job || !part || !Number.isInteger(+qty) || +qty < 1 || +qty > 999 || (action === "delay" && !eta)} onClick={save}>{requestLabels[action]}</Button>
  </>}>
    <div className="space-y-3">
      <Field label="Repair job (all service dates)"><Select value={job} onChange={e => setJob(e.target.value)}>
        <option value="">Select a repair job</option>{jobs.data?.map(j => <option key={j.id} value={j.id}>{dateLabel(j.date)} · {j.label}</option>)}
      </Select></Field>
      {jobs.data?.length === 0 && <p>No open authorised jobs. Open or create a repair order in Appointments &amp; ROs first.</p>}
      <Field label="Part"><Select value={part} onChange={e => setPart(e.target.value)}>
        <option value="">Select a part</option>{parts.data?.map(p => <option key={p.id} value={p.id}>{p.name} · {p.sku}</option>)}
      </Select></Field>
      <Field label="Quantity"><Input type="number" min={1} max={999} value={qty} onChange={e => setQty(e.target.value)} /></Field>
      {action === "delay" && <Field label="Delivery date and time (workshop local time)"><Input type="datetime-local" value={eta} onChange={e => setEta(e.target.value)} /></Field>}
      {jobs.error && <ErrorBox error={jobs.error} retry={jobs.reload} />}
      {parts.error && <ErrorBox error={parts.error} retry={parts.reload} />}
    </div>
  </Modal>;
}

export function PartsRequests() {
  const sd = useServiceDate();
  const reqs = useApi<Req[]>(withDate("/parts/requests", sd), ["part.", "schedule.", "job.", "appointment.", "quote.", "ro.", "disruption."]);
  const [newAction, setNewAction] = useState<RequestAction | null>(null);
  const [hist, setHist] = useState<Req | null>(null);
  const [filter, setFilter] = useState<"open" | "all">("open");
  const [delay, setDelay] = useState<Req | null>(null);
  const [problem, setProblem] = useState<Req | null>(null);
  const [src, setSrc] = useState<Req | null>(null);
  const { busy, run } = useAction();
  if (reqs.error) return <ErrorBox error={reqs.error} retry={reqs.reload} />;
  if (!reqs.data) return <Loading />;
  const rows = reqs.data.filter((r) => filter === "all" || r.status !== "issued");
  const act = (r: Req, a: string, ok: string) => run(() => api(`/parts/job-parts/${r.id}/${a}`, { method: "POST" }), ok).then(() => reqs.reload());
  return (
    <Card title={<span className="flex items-center gap-2">Job part requests<Badge tone="rose">{reqs.data.filter((r) => r.risk).length} at risk</Badge></span>} actions={<Tabs value={filter} onChange={setFilter} tabs={[{ value: "open", label: "Open" }, { value: "all", label: "All" }]} />} pad={false}>
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2">
        <Button size="sm" onClick={() => setNewAction("request")}>Request part</Button>
        {rows.length === 0 && <>
          <Button size="sm" variant="warning" onClick={() => setNewAction("delay")}>Delay / ETA</Button>
          <Button size="sm" variant="secondary" onClick={() => setNewAction("receive")}>Receive delivery</Button>
        </>}
      </div>
      {newAction && <NewRequest action={newAction} close={() => setNewAction(null)} saved={date => {
        setNewAction(null); setServiceDate(date); void reqs.reload();
      }} />}
      {rows.length === 0 ? <div className="p-4"><Empty title={reqs.data.length ? "All requests on this date have been issued" : "No part requests on this service date"} /><RequestDates /></div> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-sm">
            <thead className="bg-slate-50 text-left text-xs text-slate-500"><tr><th className="px-3 py-2">Vehicle / service</th><th>Part</th><th>Qty</th><th title="On hand = physically in store. Reserved = held for a job. Available = on hand minus reserved.">Stock: available · on hand · reserved</th><th>Required by</th><th>Status / ETA</th><th>Actions</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className={cx("border-t align-top", r.risk && "bg-rose-50/40")}>
                  <td className="px-3 py-2"><div className="font-medium">{r.vehicle}</div><div className="text-xs text-slate-500">{r.job_name} · {r.ro} · {r.job}</div>
                    {r.overdue_eta && <div className="mt-1 rounded bg-rose-100 px-1.5 py-0.5 text-[11px] font-semibold text-rose-800">Task: confirm receipt, enter a revised ETA or compare suppliers</div>}</td>
                  <td className="py-2">{r.part}<div className="text-xs text-slate-400">{r.sku}</div></td>
                  <td>{r.qty}</td>
                  <td className="text-xs"><b>{r.available}</b> available · {r.on_hand} on hand · {r.reserved} reserved</td>
                  <td className="text-xs font-medium">{r.required_by}</td>
                  <td className="text-xs"><Badge tone={TONE[r.status] || "slate"}>{r.status}</Badge>{r.eta && <div className={cx("mt-0.5", r.overdue_eta && "font-semibold text-rose-700")}>ETA {r.eta}{r.overdue_eta && " (overdue)"}</div>}
                    {r.supplier && <div className="text-slate-400">{r.supplier}</div>}{r.note && <div className="text-slate-500">{r.note}</div>}
                    {r.risk && <div className="mt-0.5 flex items-center gap-1 text-rose-700"><AlertTriangle className="h-3 w-3" />{r.risk}</div>}</td>
                  <td className="py-2">
                    <div className="flex flex-wrap gap-1">
                      {(r.status === "needed" || r.status === "problem") && r.available >= r.qty && <Button size="sm" busy={busy} onClick={() => act(r, "reserve", "Reserved")}>Reserve</Button>}
                      {r.status === "reserved" && <Button size="sm" variant="secondary" onClick={() => act(r, "release", "Released")}>Release</Button>}
                      {r.status === "reserved" && <Button size="sm" variant="secondary" onClick={() => act(r, "issue", "Issued to job")}>Issue</Button>}
                      {["ordered", "delayed", "problem", "needed"].includes(r.status) && <Button size="sm" busy={busy} onClick={() => act(r, "received", "Marked received & reserved")}><PackageCheck className="h-3.5 w-3.5" />Receive delivery</Button>}
                      {r.status !== "issued" && <Button size="sm" variant="warning" onClick={() => setDelay(r)}><Truck className="h-3.5 w-3.5" />Delay / ETA</Button>}
                      {r.status !== "issued" && r.alternatives > 0 && <Button size="sm" variant="secondary" onClick={() => setSrc(r)}>Alternatives ({r.alternatives})</Button>}
                      {r.status !== "issued" && <Button size="sm" variant="ghost" onClick={() => setProblem(r)}>Wrong/damaged</Button>}
                      <Button size="sm" variant="ghost" onClick={() => setHist(r)}>History</Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {hist && <HistoryModal r={hist} onClose={() => setHist(null)} />}
      {delay && <DelayModal r={delay} onClose={() => setDelay(null)} onDone={() => { setDelay(null); reqs.reload(); }} />}
      <Confirm open={!!problem} title={`Report incorrect/damaged part – ${problem?.part}`} requireReason="What is wrong?" busy={busy} onClose={() => setProblem(null)}
        onConfirm={(n) => run(() => api(`/parts/job-parts/${problem!.id}/problem`, { body: { note: n } }), "Reported – manager alerted").then(() => { setProblem(null); reqs.reload(); })} />
      {src && <SourcingModal r={src} onClose={() => setSrc(null)} onDone={() => { setSrc(null); reqs.reload(); }} />}
    </Card>
  );
}

function DelayModal({ r, onClose, onDone }: { r: Req; onClose: () => void; onDone: () => void }) {
  const [mode, setMode] = useState<"time" | "minutes" | "none">("time");
  const [time, setTime] = useState("");
  const [mins, setMins] = useState("45");
  const [note, setNote] = useState("");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={`Revised ETA – ${r.part} for ${r.job}`} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button variant="warning" busy={busy} disabled={mode === "time" && !time} onClick={() => run(() => api(`/parts/job-parts/${r.id}/delayed`, { body: { eta_date: mode === "time" ? time.split("T")[0] : undefined, eta_time: mode === "time" ? time.split("T")[1] : undefined, eta_in_minutes: mode === "minutes" ? Number(mins) : undefined, note } }), "Delay recorded – manager alerted, impact analysis running").then((x) => x !== undefined && onDone())}>Record delay</Button></>}>
      <div className="space-y-3 text-sm">
        <Tabs value={mode} onChange={setMode} tabs={[{ value: "time", label: "Delivery date & time" }, { value: "minutes", label: "In minutes" }, { value: "none", label: "No ETA" }]} />
        {mode === "time" && <Field label="Delivery date and time (workshop local time)"><Input type="datetime-local" value={time} onChange={(e) => setTime(e.target.value)} /></Field>}
        {mode === "minutes" && <Field label="Arrives in (minutes)"><Input type="number" value={mins} onChange={(e) => setMins(e.target.value)} /></Field>}
        <Field label="Note"><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. vendor truck delayed" /></Field>
        <p className="text-xs text-slate-500">Required by {r.required_by}. The dependent job is blocked until the part is physically received.</p>
      </div>
    </Modal>
  );
}

function SourcingModal({ r, onClose, onDone }: { r: Req; onClose: () => void; onDone: () => void }) {
  const s = useApi<Sourcing>(`/parts/job-parts/${r.id}/sourcing`, ["part."]);
  const [confirm, setConfirm] = useState<Opt | null>(null);
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={`Sourcing alternatives – ${r.part}`} wide>
      {!s.data ? <Loading /> : (
        <div className="space-y-3 text-sm">
          <p className="text-xs text-slate-500">{s.data.job} ({s.data.ro}) requires {s.data.qty} by {s.data.required_by_label}; promised pickup {s.data.promised_pickup_label ?? "—"}. Ranking = parts cost + delivery + expected-delay penalty ({inr(s.data.penalty_per_hour_paise)}/hour incl. reliability slip). Estimated arrivals are not secured stock until received.</p>
          <table className="w-full text-xs">
            <thead className="text-left text-slate-500"><tr><th>#</th><th>Source</th><th>ETA</th><th>Parts</th><th>Delivery</th><th>Delay penalty</th><th>Total score</th><th>Pickup</th><th></th></tr></thead>
            <tbody>{s.data.options.map((o) => (
              <tr key={`${o.offer_id}`} className={cx("border-t", o.rank === 1 && "bg-brand-50/50")}>
                <td className="py-1.5">{o.rank}</td><td>{o.supplier}<div className="text-slate-400">{o.kind} · reliability {Math.round(o.reliability * 100)}% · {o.status_label}</div></td>
                <td>{o.eta_label}<div className="text-slate-400">+{o.delay_vs_required_min} min vs need</div></td><td>{inr(o.parts_cost_paise)}</td><td>{inr(o.delivery_paise)}</td><td>{inr(o.delay_penalty_paise)}</td><td className="font-semibold">{inr(o.total_score_paise)}</td>
                <td>{o.projected_finish_label && <>{o.projected_finish_label} {o.protects_pickup ? <Badge tone="green">protects</Badge> : <Badge tone="rose">late</Badge>}</>}</td>
                <td>{o.offer_id ? <Button size="sm" variant="secondary" onClick={() => setConfirm(o)}>Order…</Button> : <Badge tone="teal">in stock</Badge>}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <Confirm open={!!confirm} title="Confirm purchase order" body={confirm && <p>Order {r.qty} × {r.part} from <b>{confirm.supplier}</b>: {inr(confirm.parts_cost_paise)} + delivery {inr(confirm.delivery_paise)}. ETA {confirm.eta_label} (estimated, not secured). The planner will re-analyze the schedule.</p>}
        confirmLabel="Place order" busy={busy} onClose={() => setConfirm(null)} onConfirm={() => run(() => api(`/parts/job-parts/${r.id}/order`, { body: { offer_id: confirm!.offer_id, confirm: true } }), "Order placed").then((x) => x !== undefined && onDone())} />
    </Modal>
  );
}

interface StockRow { id: number; sku: string; name: string; on_hand: number; reserved: number; available: number; unit_price_paise: number; unit_cost_paise: number; offers: { id: number; supplier: string; kind: string; qty: number; unit_price_paise: number; delivery_paise: number; eta_minutes: number; reliability: number }[] }
export function StockTable() {
  const st = useApi<StockRow[]>("/parts/stock", ["part."]);
  if (!st.data) return <Loading />;
  return (
    <Card title="Stock & supplier catalogue" pad={false}>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[800px] text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500"><tr><th className="px-3 py-2">Part</th><th>On hand</th><th>Reserved</th><th>Available</th><th>Price / cost</th><th>Supplier offers (qty · price · delivery · ETA · reliability)</th></tr></thead>
          <tbody>{st.data.map((p) => (
            <tr key={p.id} className="border-t align-top"><td className="px-3 py-2 font-medium">{p.name}<div className="text-xs text-slate-400">{p.sku}</div></td><td>{p.on_hand}</td><td>{p.reserved}</td>
              <td><Badge tone={p.available > 0 ? "green" : "rose"}>{p.available}</Badge></td><td className="text-xs">{inr(p.unit_price_paise)}<div className="text-slate-400">cost {inr(p.unit_cost_paise)}</div></td>
              <td className="py-2 text-xs">{p.offers.length === 0 ? "—" : p.offers.map((o) => <div key={o.id}>{o.supplier} ({o.kind}) · {o.qty} · {inr(o.unit_price_paise)} · {inr(o.delivery_paise)} · {o.eta_minutes} min · {Math.round(o.reliability * 100)}%</div>)}</td></tr>
          ))}</tbody>
        </table>
      </div>
    </Card>
  );
}
