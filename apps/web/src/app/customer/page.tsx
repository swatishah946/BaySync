"use client";
import { CalendarPlus, Car, CheckSquare, Clock, MessageSquare, Receipt } from "lucide-react";
import Link from "next/link";
import { Badge, Button, Card, Empty, ErrorBox, Loading } from "@/components/ui";
import { inr } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { AskService } from "@/components/AskService";
import { CustomerOffers } from "@/components/CustomerOffers";

interface Home {
  customer: { name: string }; vehicles: { id: number; make: string; model: string; registration: string; mileage: number }[];
  upcoming: { id: number; date: string; slot: string; status: string; services: { name: string }[]; vehicle: { make: string; model: string }; ro: string | null; promised_pickup: string | null; committed_pickup: string | null }[];
  active_ros: { id: number; number: string; status: string; vehicle: string; registration: string; stage: string; progress: string | null; services: string[]; requested_deadline: string | null; requested_deadline_status: string | null; pending_quote_ids: number[]; arrived: boolean; promised_pickup: string | null; confirmed_pickup: string | null; collected: boolean }[];
  pending_quotes: { id: number; ro: string; total_paise: number; items: unknown[] }[];
  unpaid_invoices: { id: number; number: string; balance_paise: number; ro: string }[];
  recent: { id: number; title: string; body: string; at: string; read: boolean }[];
}

const RO_LABEL: Record<string, string> = { open: "Checked in", active: "Being serviced", ready: "Ready for pickup", invoiced: "Ready – invoice available", closed: "Completed" };

export default function CustomerHome() {
  const h = useApi<Home>("/customer/home", ["*"]);
  if (h.error && !h.data) return <ErrorBox error={h.error} retry={h.reload} />;
  if (!h.data) return <Loading />;
  const d = h.data;
  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <div className="rounded-2xl bg-gradient-to-br from-brand-600 to-brand-800 p-5 text-white">
        <div className="text-sm opacity-80">Welcome back</div>
        <div className="text-2xl font-semibold">{d.customer.name}</div>
        <div className="mt-3 flex flex-wrap gap-2">
          <Link href="/customer/book"><Button variant="secondary" size="sm"><CalendarPlus className="h-4 w-4" />Book a service</Button></Link>
          <Link href="/customer/messages"><Button variant="secondary" size="sm"><MessageSquare className="h-4 w-4" />Message us</Button></Link>
        </div>
      </div>
      <CustomerOffers />
      {(d.pending_quotes.length > 0 || d.unpaid_invoices.length > 0) && (
        <div className="grid gap-3 md:grid-cols-2">
          {d.pending_quotes.map((q) => (
            <Link key={q.id} href="/customer/approvals" className="flex items-center gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 hover:shadow">
              <CheckSquare className="h-6 w-6 text-amber-600" /><div><div className="font-semibold text-amber-900">Approval needed – {q.ro}</div><div className="text-sm text-amber-800">{q.items.length} recommended item(s) · up to {inr(q.total_paise)}</div></div>
            </Link>
          ))}
          {d.unpaid_invoices.map((i) => (
            <Link key={i.id} href="/customer/bills" className="flex items-center gap-3 rounded-xl border border-brand-300 bg-brand-50 p-4 hover:shadow">
              <Receipt className="h-6 w-6 text-brand-700" /><div><div className="font-semibold text-brand-800">Invoice {i.number}</div><div className="text-sm text-brand-700">Balance {inr(i.balance_paise)} · {i.ro}</div></div>
            </Link>
          ))}
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card title="Your service visits">
            {d.active_ros.length === 0 && d.upcoming.length === 0 ? <Empty title="No upcoming visits" action={<Link href="/customer/book"><Button size="sm">Book now</Button></Link>} /> : (
              <div className="space-y-3">
                {d.active_ros.map((r) => (
                  <div key={r.id} className="rounded-xl border p-4">
                    <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{r.vehicle}</span><span className="text-xs text-slate-500">{r.registration}</span><Badge tone={r.status === "ready" || r.status === "invoiced" ? "green" : "teal"}>{r.stage}</Badge><span className="ml-auto text-xs text-slate-400">{r.number}</span></div>
                    <div className="text-xs text-slate-600">{r.services.join(" · ")}{r.progress ? ` — ${r.progress}` : ""}</div>
                    <Progress status={r.status} arrived={r.arrived} />
                    {r.pending_quote_ids.length > 0 && <Link href="/customer/approvals" className="mt-2 block rounded-lg bg-amber-50 p-2 text-sm text-amber-900">Extra work found — your decision is needed. <b>Review quote</b></Link>}
                    <div className="mt-2 grid gap-1 text-sm sm:grid-cols-2">
                      <div className="flex items-center gap-2"><Clock className="h-4 w-4 text-brand-600" />{r.status === "ready" || r.status === "invoiced" ? <b>Ready for collection</b> : <>Published estimate: <b>{r.confirmed_pickup ?? "—"}</b></>}</div>
                      <div className="text-xs text-slate-500">Dealership promise: {r.promised_pickup ?? "—"}</div>
                      {r.requested_deadline && <div className="text-xs text-slate-600 sm:col-span-2">Your requested deadline {r.requested_deadline}: {r.requested_deadline_status}</div>}
                    </div>
                    <div className="mt-2 flex gap-2"><Link href={`/customer/messages?ro=${r.id}`}><Button size="sm" variant="secondary">Message advisor</Button></Link></div>
                  </div>
                ))}
                {d.upcoming.filter((a) => !d.active_ros.some((r) => r.number === a.ro)).map((a) => (
                  <Link key={a.id} href={`/customer/appointments?id=${a.id}`} className="block rounded-xl border p-4 hover:border-brand-300">
                    <div className="flex items-center gap-2"><span className="font-semibold">{a.vehicle.make} {a.vehicle.model}</span><Badge>{a.status}</Badge></div>
                    <div className="text-sm text-slate-600">{a.slot} · {a.services.map((s) => s.name).join(", ")}</div>
                    <div className="text-xs text-slate-500">Estimated pickup {a.committed_pickup ?? a.promised_pickup}</div>
                  </Link>
                ))}
              </div>
            )}
          </Card>
          <Card title="My vehicles" actions={<Link href="/customer/vehicles" className="text-xs text-brand-700">Manage</Link>}>
            <div className="grid gap-2 sm:grid-cols-2">{d.vehicles.map((v) => <div key={v.id} className="flex items-center gap-3 rounded-lg border p-3"><Car className="h-8 w-8 text-brand-600" /><div><div className="font-medium">{v.make} {v.model}</div><div className="text-xs text-slate-500">{v.registration} · {v.mileage.toLocaleString("en-IN")} km</div></div></div>)}</div>
          </Card>
        </div>
        <div className="space-y-4"><AskService />
        <Card title="Recent updates">
          {d.recent.length === 0 ? <Empty title="No updates yet" /> : <ul className="space-y-3">{d.recent.map((n) => <li key={n.id} className="text-sm"><div className="font-medium">{n.title}</div><div className="text-xs text-slate-600">{n.body}</div><div className="text-[11px] text-slate-400">{n.at}</div></li>)}</ul>}
        </Card></div>
      </div>
    </div>
  );
}

function Progress({ status, arrived }: { status: string; arrived: boolean }) {
  const steps = ["Booked", "Checked in", "In service", "Ready", "Collected"];
  const idx = status === "closed" ? 4 : status === "ready" || status === "invoiced" ? 3 : status === "active" ? 2 : arrived ? 1 : 0;
  return (
    <div className="mt-3 flex items-center gap-1">
      {steps.map((s, i) => (
        <div key={s} className="flex flex-1 flex-col items-center gap-1">
          <div className={`h-1.5 w-full rounded ${i <= idx ? "bg-brand-500" : "bg-slate-200"}`} />
          <span className={`text-[10px] ${i <= idx ? "font-medium text-brand-700" : "text-slate-400"}`}>{s}</span>
        </div>
      ))}
    </div>
  );
}
