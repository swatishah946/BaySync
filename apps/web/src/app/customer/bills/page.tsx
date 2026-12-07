"use client";
import { CreditCard, Download, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { InvoiceV, PayBadge } from "@/components/Pay";
import { Badge, Button, Card, Empty, Field, Input, Loading, Modal, cx } from "@/components/ui";
import { api, download, inr, newKey } from "@/lib/api";
import { toast, useAction, useApi } from "@/lib/hooks";

export default function Bills() {
  const inv = useApi<InvoiceV[]>("/customer/invoices", ["invoice.", "payment.", "ro."]);
  const [pay, setPay] = useState<InvoiceV | null>(null);
  const meta = useApi<{ online_payment: boolean }>("/meta", []);
  const online = !!meta.data?.online_payment;
  const { busy, run } = useAction();
  if (!inv.data) return <Loading />;
  const open = inv.data.filter((i) => i.status === "issued" && i.balance_paise > 0);
  const rest = inv.data.filter((i) => !open.includes(i));
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      {inv.data.length === 0 && <Empty title="No invoices yet" body="Your invoice appears here once your vehicle passes its final quality check." />}
      {open.map((i) => <InvoiceCard key={i.id} i={i} onPay={online ? () => setPay(i) : undefined} payAtDesk={!online} onCollect={() => run(() => api(`/customer/ros/${i.ro_id}/collect`, { method: "POST" }), "Collection confirmed – thank you!").then(inv.reload)} busy={busy} />)}
      {rest.length > 0 && <h2 className="pt-2 text-sm font-semibold text-slate-600">History</h2>}
      {rest.map((i) => <InvoiceCard key={i.id} i={i} onCollect={() => run(() => api(`/customer/ros/${i.ro_id}/collect`, { method: "POST" }), "Collection confirmed").then(inv.reload)} busy={busy} />)}
      {pay && <PayModal inv={pay} onClose={() => setPay(null)} onDone={() => { setPay(null); inv.reload(); }} />}
    </div>
  );
}

function InvoiceCard({ i, onPay, onCollect, busy, payAtDesk }: { i: InvoiceV; onPay?: () => void; onCollect: () => void; busy: boolean; payAtDesk?: boolean }) {
  const [open, setOpen] = useState(!!onPay || !!payAtDesk);
  return (
    <Card title={<span className="flex flex-wrap items-center gap-2">{i.number}<PayBadge s={i.status === "void" ? "void" : i.payment_status} /><span className="text-xs font-normal text-slate-500">{i.ro} · {i.vehicle.make} {i.vehicle.model} · {i.issued_at}</span></span>}
      actions={<Button size="sm" variant="secondary" onClick={() => download(`/customer/invoices/${i.id}/pdf`, `${i.number}.pdf`)}><Download className="h-3.5 w-3.5" />PDF</Button>}>
      <div className="space-y-3 text-sm">
        <div className="flex items-end justify-between"><div><div className="text-xs text-slate-500">Total</div><div className="text-2xl font-semibold">{inr(i.total_paise)}</div></div>
          <div className="text-right"><div className="text-xs text-slate-500">Balance due</div><div className={cx("text-xl font-semibold", i.balance_paise > 0 ? "text-rose-600" : "text-emerald-700")}>{inr(i.balance_paise)}</div></div></div>
        <button className="text-xs text-brand-700" onClick={() => setOpen(!open)}>{open ? "Hide" : "Show"} itemized bill</button>
        {open && (
          <table className="w-full text-xs"><tbody>
            {i.items.map((it) => <tr key={it.id} className="border-t"><td className="py-1">{it.description}{it.qty > 1 ? ` ×${it.qty}` : ""}<div className="text-slate-400">{it.category}{it.discount_paise ? ` · discount ${inr(it.discount_paise)}` : ""} · GST {inr(it.tax_paise)}</div></td><td className="text-right">{inr(it.line_total_paise)}</td></tr>)}
            <tr className="border-t"><td className="py-1">Subtotal / discounts / GST</td><td className="text-right">{inr(i.subtotal_paise)} / −{inr(i.discount_paise)} / {inr(i.tax_paise)}</td></tr>
            {i.credited_paise > 0 && <tr><td>Credit notes</td><td className="text-right">−{inr(i.credited_paise)}</td></tr>}
            <tr><td>Paid</td><td className="text-right">{inr(i.paid_paise)}</td></tr>
            {i.refunded_paise > 0 && <tr><td>Refunded</td><td className="text-right">{inr(i.refunded_paise)}</td></tr>}
          </tbody></table>
        )}
        {i.payments.filter((p) => p.status === "succeeded").length > 0 && <div className="text-xs text-slate-600">{i.payments.filter((p) => p.status === "succeeded").map((p) => <div key={p.id}>Receipt {p.reference}: {p.kind} {inr(p.amount_paise)} ({p.method}) · {p.at}</div>)}</div>}
        <div className="flex flex-wrap gap-2">
          {onPay && <Button size="lg" onClick={onPay}><CreditCard className="h-5 w-5" />Pay now</Button>}
          {payAtDesk && i.balance_paise > 0 && <span className="self-center text-sm text-slate-600">Please pay the balance at the service desk (cash or UPI). Your receipt will appear here.</span>}
          {!i.collected && i.status === "issued" && ["ready", "invoiced"].includes(i.ro_status) && <Button size="lg" variant="secondary" busy={busy} onClick={onCollect}>I&apos;ve collected my vehicle</Button>}
          {i.collected && <Badge tone="green">Vehicle collected</Badge>}
        </div>
      </div>
    </Card>
  );
}

function PayModal({ inv, onClose, onDone }: { inv: InvoiceV; onClose: () => void; onDone: () => void }) {
  const [amt, setAmt] = useState(String(inv.balance_paise / 100));
  const [key, setKey] = useState(() => newKey("cpay"));
  const [outcome, setOutcome] = useState<"success" | "fail">("success");
  const [result, setResult] = useState<{ status: string; reference: string; failure_reason: string | null } | null>(null);
  const { busy, run } = useAction();
  const go = async () => {
    const r = await run(() => api<{ payment: { status: string; reference: string; failure_reason: string | null }; replayed: boolean }>(`/customer/invoices/${inv.id}/pay`, { body: { amount_paise: Math.round(Number(amt) * 100), outcome }, headers: { "Idempotency-Key": key } }));
    if (!r) return;
    setResult(r.payment);
    if (r.payment.status === "succeeded") toast(`Payment confirmed by the server. Receipt ${r.payment.reference}`, "success");
    else setKey(newKey("cpay")); // a declined attempt may be retried as a new payment
  };
  return (
    <Modal open onClose={onClose} title={`Pay ${inv.number}`} footer={result?.status === "succeeded" ? <Button onClick={onDone}>Done</Button> : <><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={go}>Pay {inr(Math.round(Number(amt) * 100))}</Button></>}>
      <div className="space-y-3 text-sm">
        <div className="flex items-start gap-2 rounded-lg border border-violet-200 bg-violet-50 p-3 text-xs text-violet-900"><ShieldCheck className="h-4 w-4 shrink-0" /><span><b>Secure demo payment simulator.</b> No card or bank details are collected and no real money moves. Payment is only shown as successful after the server confirms it.</span></div>
        {result?.status === "succeeded" ? (
          <div className="rounded-lg bg-emerald-50 p-4 text-center"><div className="text-lg font-semibold text-emerald-800">Payment successful</div><div className="text-xs text-emerald-700">Receipt {result.reference}</div></div>
        ) : (
          <>
            <Field label={`Amount (₹) – balance ${inr(inv.balance_paise)}`} hint="Partial payments are allowed"><Input type="number" step="0.01" min={1} max={inv.balance_paise / 100} value={amt} onChange={(e) => setAmt(e.target.value)} /></Field>
            <Field label="Simulator outcome (demo only)"><div className="flex gap-2">{(["success", "fail"] as const).map((o) => <button key={o} onClick={() => setOutcome(o)} className={cx("flex-1 rounded-lg border px-3 py-2 text-xs", outcome === o ? "border-brand-600 bg-brand-50 font-medium" : "")}>{o === "success" ? "Approve" : "Decline"}</button>)}</div></Field>
            {result?.status === "failed" && <div className="rounded-lg bg-rose-50 p-3 text-xs text-rose-800">Payment declined: {result.failure_reason}. You have not been charged. You can try again.</div>}
          </>
        )}
      </div>
    </Modal>
  );
}
