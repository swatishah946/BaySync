"use client";
import { CheckCircle2, ShieldAlert, XCircle } from "lucide-react";
import { useMemo, useState } from "react";
import { PhotoThumb } from "@/components/Photo";
import { Badge, Button, Card, Confirm, Empty, Loading, cx } from "@/components/ui";
import { api, inr, price, newKey } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

interface Item { id: number; description: string; severity: string; parts: { name?: string; sku: string; qty: number; unit_price_paise?: number }[]; parts_paise: number; labor_paise: number; tax_paise: number; total_paise: number; est_minutes: number; decision: string; photo_id: number | null; explanation?: string | null; confidence?: string | null; provisional?: { label: string } | null }
interface Quote { id: number; ro: string; revision: number; status: string; note: string | null; sent_at: string | null; decided_at: string | null; consent_method: string | null; items: Item[]; total_paise: number; tax_rate_bp: number; pickup_note: string }

export default function Approvals() {
  const q = useApi<Quote[]>("/customer/quotes", ["quote."]);
  if (!q.data) return <Loading />;
  const pending = q.data.filter((x) => x.status === "sent");
  const past = q.data.filter((x) => x.status === "decided");
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      {pending.length === 0 && <Empty title="No approvals waiting" body="When our technician finds something, you'll get a quote with photos here." />}
      {pending.map((x) => <QuoteDecision key={x.id} q={x} onDone={q.reload} />)}
      {past.length > 0 && <Card title="Past decisions">{past.map((x) => (
        <div key={x.id} className="border-t py-2 text-sm first:border-0"><div className="font-medium">{x.ro} · rev {x.revision} · {x.decided_at} <Badge>{x.consent_method}</Badge></div>
          {x.items.map((i) => <div key={i.id} className="flex justify-between text-xs"><span>{i.description}</span><span className={i.decision === "approved" ? "text-emerald-700" : "text-rose-700"}>{i.decision} · {price(i.total_paise, (i as { price_label?: string | null }).price_label)}</span></div>)}</div>
      ))}</Card>}
    </div>
  );
}

function QuoteDecision({ q, onDone }: { q: Quote; onDone: () => void }) {
  const [dec, setDec] = useState<Record<number, "approved" | "declined" | undefined>>({});
  const [confirm, setConfirm] = useState(false);
  const [key] = useState(() => newKey("quote"));
  const { busy, run } = useAction();
  const selected = useMemo(() => q.items.filter((i) => dec[i.id] === "approved").reduce((a, i) => ({ total: a.total + i.total_paise, mins: a.mins + i.est_minutes }), { total: 0, mins: 0 }), [dec, q.items]);
  const allDecided = q.items.every((i) => dec[i.id]);
  return (
    <Card title={<span className="flex items-center gap-2"><ShieldAlert className="h-4 w-4 text-amber-500" />Recommended extra work – {q.ro}<Badge tone="amber">needs your decision</Badge></span>}>
      <div className="space-y-3">
        {q.note && <p className="text-sm text-slate-600">{q.note}</p>}
        {q.items.map((i) => (
          <div key={i.id} className={cx("rounded-xl border p-3", dec[i.id] === "approved" && "border-emerald-400 bg-emerald-50/50", dec[i.id] === "declined" && "border-slate-300 bg-slate-50")}>
            <div className="flex gap-3">
              {i.photo_id ? <PhotoThumb id={i.photo_id} size={84} /> : <div className="flex h-[84px] w-[84px] shrink-0 items-center justify-center rounded bg-slate-100 text-[10px] text-slate-400">no photo</div>}
              <div className="flex-1 text-sm">
                <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{i.description}</span><Badge tone={i.severity === "safety" || i.severity === "high" ? "rose" : i.severity === "medium" ? "amber" : "slate"}>{i.severity === "safety" ? "safety critical" : i.severity}</Badge></div>
                <div className="mt-1 text-xs text-slate-600">Parts {inr(i.parts_paise)}{i.parts.length ? ` (${i.parts.map((p) => `${p.name ?? p.sku} ×${p.qty}`).join(", ")})` : ""} · Labour {inr(i.labor_paise)} · GST {inr(i.tax_paise)}</div>
                {i.explanation && <div className="mt-1 text-sm text-slate-700">{i.explanation}</div>}
                <div className="text-xs text-slate-500">{i.provisional?.label ?? `Adds about ${i.est_minutes} minutes of work`}</div>
                <div className="mt-1 text-base font-semibold">{price(i.total_paise, (i as { price_label?: string | null }).price_label)}</div>
              </div>
            </div>
            <div className="mt-2 grid grid-cols-2 gap-2">
              <Button size="lg" variant={dec[i.id] === "approved" ? "primary" : "secondary"} onClick={() => setDec({ ...dec, [i.id]: "approved" })}><CheckCircle2 className="h-5 w-5" />Approve</Button>
              <Button size="lg" variant={dec[i.id] === "declined" ? "danger" : "secondary"} onClick={() => setDec({ ...dec, [i.id]: "declined" })}><XCircle className="h-5 w-5" />Decline</Button>
            </div>
          </div>
        ))}
        <div className="sticky bottom-16 rounded-xl border bg-white p-3 shadow-lg md:bottom-2">
          <div className="flex items-center justify-between text-sm"><span>Selected total (incl. GST)</span><span className="text-lg font-bold">{inr(selected.total)}</span></div>
          <div className="text-xs text-slate-500">≈ +{selected.mins} min of work. {q.pickup_note}</div>
          <Button className="mt-2 w-full" size="lg" disabled={!allDecided} onClick={() => setConfirm(true)}>{allDecided ? "Confirm my decision" : "Decide on every item to continue"}</Button>
        </div>
      </div>
      <Confirm open={confirm} title="Confirm your decision" busy={busy} onClose={() => setConfirm(false)} confirmLabel="Confirm"
        body={<div className="space-y-1">{q.items.map((i) => <div key={i.id} className="flex justify-between"><span>{i.description}</span><b className={dec[i.id] === "approved" ? "text-emerald-700" : "text-rose-700"}>{dec[i.id]}</b></div>)}<p className="pt-2 text-xs text-slate-500">This records your consent for quote revision {q.revision}. If the scope or price changes, we will ask you again.</p></div>}
        onConfirm={() => run(() => api(`/customer/quotes/${q.id}/decision`, { body: { decisions: dec, revision: q.revision }, headers: { "Idempotency-Key": key } }), "Thank you – your decision was sent to the workshop").then(() => { setConfirm(false); onDone(); })} />
    </Card>
  );
}
