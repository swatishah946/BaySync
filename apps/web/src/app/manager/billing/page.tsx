"use client";
import { Download } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Badge, Button, Card, Confirm, Empty, Field, Input, Loading, Modal, PageHeader, Select, Stat, Tabs, cx } from "@/components/ui";
import { api, download, inr, newKey } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { InvoiceV, PayBadge } from "@/components/Pay";

interface Summary { recognized_revenue_paise: { labor: number; parts: number; total: number }; tax_collected_paise: number; cash_collected_paise: number; refunds_paid_paise: number; net_cash_paise: number; parts_cost_paise: number; gross_margin_paise: number; outstanding_receivables_paise: number; reconciliation: Record<string, number | boolean>; trial_balance: { code: string; name: string; debit_paise: number; credit_paise: number; balance_paise: number }[]; note: string }
interface Journal { id: number; source_ref: string; memo: string; posted_at: string; balanced: boolean; lines: { account: string; debit_paise: number; credit_paise: number }[] }

function Inner() {
  const sp = useSearchParams();
  const [tab, setTab] = useState<"invoices" | "accounts" | "journal">("invoices");
  const [sel, setSel] = useState<number | null>(sp.get("invoice") ? Number(sp.get("invoice")) : null);
  const list = useApi<{ invoices: InvoiceV[]; ready_to_invoice: { ro_id: number; ro: string; ready_at: string }[] }>("/billing/invoices", ["invoice.", "payment.", "ro."]);
  const { busy, run } = useAction();
  return (
    <div className="space-y-4">
      <PageHeader title="Billing & accounts" sub="Itemized invoices, payments, refunds/credit notes and a balanced double-entry journal (INR, integer paise)"
        actions={<Tabs value={tab} onChange={setTab} tabs={[{ value: "invoices", label: "Invoices" }, { value: "accounts", label: "Summary" }, { value: "journal", label: "Journal" }]} />} />
      {tab === "invoices" && (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
          <div className="space-y-4">
            {list.data && list.data.ready_to_invoice.length > 0 && (
              <Card title="Ready to invoice (QC passed)">
                {list.data.ready_to_invoice.map((r) => <div key={r.ro_id} className="flex items-center justify-between py-1 text-sm"><span>{r.ro} · ready {r.ready_at}</span>
                  <Button size="sm" busy={busy} onClick={async () => { const inv = await run(() => api<InvoiceV>(`/billing/ros/${r.ro_id}/invoice`, { method: "POST" }), "Draft invoice created"); if (inv) { setSel(inv.id); list.reload(); } }}>Create draft</Button></div>)}
              </Card>
            )}
            <Card title="Invoice queue" pad={false} actions={<><Button size="sm" variant="ghost" onClick={() => download("/billing/export/invoices.csv", "invoices.csv")}><Download className="h-3.5 w-3.5" />CSV</Button></>}>
              {!list.data ? <Loading /> : list.data.invoices.length === 0 ? <div className="p-4"><Empty title="No invoices yet" body="Mark a repair order ready after QC, then create its invoice." /></div> : (
                <ul className="divide-y">{list.data.invoices.map((i) => (
                  <li key={i.id}><button onClick={() => setSel(i.id)} className={cx("flex w-full items-center gap-3 px-4 py-2 text-left text-sm hover:bg-slate-50", sel === i.id && "bg-brand-50")}>
                    <div className="flex-1"><div className="font-medium">{i.number ?? `Draft #${i.id}`} · {i.ro}</div><div className="text-xs text-slate-500">{i.customer.name} · {i.vehicle.make} {i.vehicle.model}</div></div>
                    <div className="text-right text-xs"><div className="font-semibold">{inr(i.total_paise)}</div><PayBadge s={i.payment_status} /></div>
                  </button></li>
                ))}</ul>
              )}
            </Card>
          </div>
          {sel ? <InvoiceDetail id={sel} onChange={() => list.reload()} /> : <Card><Empty title="Select an invoice" /></Card>}
        </div>
      )}
      {tab === "accounts" && <Accounts />}
      {tab === "journal" && <JournalView />}
    </div>
  );
}

function InvoiceDetail({ id, onChange }: { id: number; onChange: () => void }) {
  const inv = useApi<InvoiceV>(`/billing/invoices/${id}`, ["invoice.", "payment."]);
  const { busy, run } = useAction();
  const [pay, setPay] = useState(false);
  const [refund, setRefund] = useState(false);
  const [credit, setCredit] = useState(false);
  const [voidOpen, setVoidOpen] = useState(false);
  if (inv.error && !inv.data) return <Card><Empty title="Invoice not found" body={inv.error} /></Card>;
  if (!inv.data) return <Loading />;
  const i = inv.data;
  const reload = () => { inv.reload(); onChange(); };
  return (
    <Card title={<span className="flex items-center gap-2">{i.number ?? `Draft invoice #${i.id}`}<Badge tone={i.status === "issued" ? "teal" : "slate"}>{i.status}</Badge><PayBadge s={i.payment_status} /></span>}
      actions={<Button size="sm" variant="secondary" onClick={() => download(`/billing/invoices/${i.id}/pdf`, `${i.number ?? "draft"}.pdf`)}><Download className="h-3.5 w-3.5" />PDF</Button>}>
      <div className="space-y-3 text-sm">
        <div className="text-xs text-slate-500">{i.ro} · {i.customer.name} · {i.vehicle.make} {i.vehicle.model} ({i.vehicle.registration}){i.issued_at ? ` · issued ${i.issued_at}` : ""}</div>
        <table className="w-full text-xs">
          <thead className="text-left text-slate-500"><tr><th>Item</th><th>Type</th><th>Qty</th><th className="text-right">Unit</th><th className="text-right">Discount</th><th className="text-right">GST</th><th className="text-right">Total</th></tr></thead>
          <tbody>{i.items.map((it) => (
            <tr key={it.id} className="border-t"><td className="py-1">{it.description}</td><td>{it.category}</td><td>{it.qty}</td><td className="text-right">{inr(it.unit_price_paise)}</td>
              <td className="text-right">{i.status === "draft" ? <DiscountInput id={i.id} item={it.id} value={it.discount_paise} onSaved={reload} /> : inr(it.discount_paise)}</td>
              <td className="text-right">{inr(it.tax_paise)}</td><td className="text-right font-medium">{inr(it.line_total_paise)}</td></tr>
          ))}</tbody>
        </table>
        <dl className="ml-auto grid w-64 grid-cols-2 gap-y-0.5 text-xs">
          <dt>Subtotal</dt><dd className="text-right">{inr(i.subtotal_paise)}</dd><dt>Discounts</dt><dd className="text-right">−{inr(i.discount_paise)}</dd>
          <dt>GST {i.tax_rate_bp / 100}% (illustrative)</dt><dd className="text-right">{inr(i.tax_paise)}</dd><dt className="font-semibold">Total</dt><dd className="text-right font-semibold">{inr(i.total_paise)}</dd>
          {i.credited_paise > 0 && <><dt>Credit notes</dt><dd className="text-right">−{inr(i.credited_paise)}</dd></>}
          <dt>Paid</dt><dd className="text-right">{inr(i.paid_paise)}</dd>{i.refunded_paise > 0 && <><dt>Refunded</dt><dd className="text-right">{inr(i.refunded_paise)}</dd></>}
          <dt className="font-semibold">Balance due</dt><dd className="text-right font-semibold">{inr(i.balance_paise)}</dd>
        </dl>
        {i.payments.length > 0 && <div className="text-xs"><div className="font-medium">Payments & refunds</div>{i.payments.map((p) => <div key={p.id} className={cx(p.status === "failed" && "text-rose-600")}>{p.at} · {p.kind} {inr(p.amount_paise)} via {p.method} · {p.reference} · {p.status}{p.reason ? ` – ${p.reason}` : ""}</div>)}</div>}
        {i.credit_notes.length > 0 && <div className="text-xs"><div className="font-medium">Credit notes</div>{i.credit_notes.map((c) => <div key={c.number}>{c.number} · {c.category} {inr(c.total_paise)} · {c.reason}</div>)}</div>}
        {i.void_reason && <div className="text-xs text-rose-700">Voided: {i.void_reason}</div>}
        <div className="flex flex-wrap gap-2 border-t pt-3">
          {i.status === "draft" && <Button busy={busy} onClick={() => run(() => api(`/billing/invoices/${i.id}/issue`, { method: "POST" }), "Invoice issued – customer notified, journal posted").then(reload)}>Issue invoice</Button>}
          {i.status === "issued" && i.balance_paise > 0 && <Button onClick={() => setPay(true)}>Record payment</Button>}
          {i.status === "issued" && i.paid_paise - i.refunded_paise > 0 && <Button variant="secondary" onClick={() => setRefund(true)}>Refund</Button>}
          {i.status === "issued" && <Button variant="secondary" onClick={() => setCredit(true)}>Credit note</Button>}
          {i.status === "issued" && i.paid_paise - i.refunded_paise === 0 && i.credited_paise === 0 && <Button variant="ghost" onClick={() => setVoidOpen(true)}>Void & reissue</Button>}
        </div>
      </div>
      {pay && <PaymentModal inv={i} onClose={() => setPay(false)} onDone={() => { setPay(false); reload(); }} />}
      {refund && <AmountReasonModal title="Refund" max={i.paid_paise - i.refunded_paise} label="Refund amount (₹)" onClose={() => setRefund(false)}
        onSubmit={(paise, reason) => api(`/billing/invoices/${i.id}/refunds`, { body: { amount_paise: paise, reason }, headers: { "Idempotency-Key": newKey("rfd") } })} onDone={() => { setRefund(false); reload(); }} />}
      {credit && <CreditModal inv={i} onClose={() => setCredit(false)} onDone={() => { setCredit(false); reload(); }} />}
      <Confirm open={voidOpen} danger title="Void invoice and create a replacement draft" requireReason="Reason (audited)" busy={busy} onClose={() => setVoidOpen(false)}
        onConfirm={(reason) => run(() => api(`/billing/invoices/${i.id}/void`, { body: { reason, reissue: true } }), "Voided; replacement draft created").then(() => { setVoidOpen(false); reload(); })} />
    </Card>
  );
}

function DiscountInput({ id, item, value, onSaved }: { id: number; item: number; value: number; onSaved: () => void }) {
  const [v, setV] = useState(String(value / 100));
  useEffect(() => setV(String(value / 100)), [value]);
  return <Input className="w-20 py-0.5 text-right text-xs" value={v} onChange={(e) => setV(e.target.value)} onBlur={async () => { const p = Math.round(Number(v || 0) * 100); if (p !== value) { await api(`/billing/invoices/${id}/items/${item}`, { method: "PATCH", body: { discount_paise: p } }); onSaved(); } }} aria-label="Discount ₹" />;
}

function PaymentModal({ inv, onClose, onDone }: { inv: InvoiceV; onClose: () => void; onDone: () => void }) {
  const [amt, setAmt] = useState(String(inv.balance_paise / 100));
  const [method, setMethod] = useState("cash");
  const [ref, setRef] = useState("");
  const [key] = useState(() => newKey("pay"));
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={`Record payment – ${inv.number}`} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={() => run(() => api(`/billing/invoices/${inv.id}/payments`, { body: { amount_paise: Math.round(Number(amt) * 100), method, reference: ref || undefined }, headers: { "Idempotency-Key": key } }), "Payment recorded – receipt sent").then((x) => x !== undefined && onDone())}>Record</Button></>}>
      <div className="grid gap-3">
        <Field label={`Amount (₹) – balance ${inr(inv.balance_paise)}`}><Input type="number" step="0.01" value={amt} onChange={(e) => setAmt(e.target.value)} /></Field>
        <Field label="Method"><Select value={method} onChange={(e) => setMethod(e.target.value)}><option value="cash">Cash</option><option value="upi">UPI</option><option value="external">Card terminal / external</option></Select></Field>
        {method !== "cash" && <Field label="External reference (UPI txn id / terminal slip)"><Input value={ref} onChange={(e) => setRef(e.target.value)} /></Field>}
        <p className="text-xs text-slate-500">Record only after the money is received. Retries with the same request never double-capture (idempotency key).</p>
      </div>
    </Modal>
  );
}

function AmountReasonModal({ title, max, label, onClose, onSubmit, onDone }: { title: string; max: number; label: string; onClose: () => void; onSubmit: (paise: number, reason: string) => Promise<unknown>; onDone: () => void }) {
  const [amt, setAmt] = useState(String(max / 100));
  const [reason, setReason] = useState("");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={title} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={reason.length < 3} onClick={() => run(() => onSubmit(Math.round(Number(amt) * 100), reason), "Done").then((x) => x !== undefined && onDone())}>Confirm</Button></>}>
      <div className="grid gap-3"><Field label={`${label} – max ${inr(max)}`}><Input type="number" step="0.01" value={amt} onChange={(e) => setAmt(e.target.value)} /></Field><Field label="Reason"><Input value={reason} onChange={(e) => setReason(e.target.value)} /></Field></div>
    </Modal>
  );
}

function CreditModal({ inv, onClose, onDone }: { inv: InvoiceV; onClose: () => void; onDone: () => void }) {
  const [cat, setCat] = useState("labor");
  const [amt, setAmt] = useState("");
  const [reason, setReason] = useState("");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={`Credit note on ${inv.number}`} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={!amt || reason.length < 3} onClick={() => run(() => api(`/billing/invoices/${inv.id}/credit-notes`, { body: { category: cat, net_paise: Math.round(Number(amt) * 100), reason } }), "Credit note issued").then((x) => x !== undefined && onDone())}>Issue credit note</Button></>}>
      <div className="grid gap-3">
        <Field label="Category"><Select value={cat} onChange={(e) => setCat(e.target.value)}><option value="labor">Labour</option><option value="parts">Parts</option></Select></Field>
        <Field label="Net amount before tax (₹)" hint="GST is reversed proportionally"><Input type="number" step="0.01" value={amt} onChange={(e) => setAmt(e.target.value)} /></Field>
        <Field label="Reason"><Input value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

function Accounts() {
  const [range, setRange] = useState({ frm: "", to: "" });
  const q = new URLSearchParams(Object.entries(range).filter(([, v]) => v)).toString();
  const s = useApi<Summary>(`/billing/summary${q ? `?${q}` : ""}`, ["invoice.", "payment.", "part."]);
  const bal = useApi<{ customer: string; balance_paise: number; invoices: string[] }[]>("/billing/balances", ["invoice.", "payment."]);
  if (!s.data) return <Loading />;
  const d = s.data;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-2"><Field label="From"><Input type="date" value={range.frm} onChange={(e) => setRange({ ...range, frm: e.target.value })} /></Field><Field label="To"><Input type="date" value={range.to} onChange={(e) => setRange({ ...range, to: e.target.value })} /></Field>
        <Badge tone={d.reconciliation.cash_matches ? "green" : "rose"}>Cash ↔ payments {d.reconciliation.cash_matches ? "reconciled" : "MISMATCH"}</Badge>
        <Badge tone={d.reconciliation.trial_balance_debits === d.reconciliation.trial_balance_credits ? "green" : "rose"}>Trial balance {d.reconciliation.trial_balance_debits === d.reconciliation.trial_balance_credits ? "balanced" : "UNBALANCED"}</Badge></div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Recognized revenue" value={inr(d.recognized_revenue_paise.total)} hint={`Labour ${inr(d.recognized_revenue_paise.labor)} · Parts ${inr(d.recognized_revenue_paise.parts)}`} />
        <Stat label="Cash collected" value={inr(d.cash_collected_paise)} hint={`Refunds ${inr(d.refunds_paid_paise)} · net ${inr(d.net_cash_paise)}`} tone="teal" />
        <Stat label="Outstanding receivables" value={inr(d.outstanding_receivables_paise)} tone={d.outstanding_receivables_paise ? "amber" : "slate"} />
        <Stat label="GST collected (illustrative)" value={inr(d.tax_collected_paise)} />
        <Stat label="Recorded parts cost (COGS)" value={inr(d.parts_cost_paise)} />
        <Stat label="Gross margin" value={inr(d.gross_margin_paise)} />
      </div>
      <p className="text-xs text-slate-500">{d.note}</p>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Trial balance"><table className="w-full text-xs"><thead className="text-left text-slate-500"><tr><th>Account</th><th className="text-right">Debit</th><th className="text-right">Credit</th><th className="text-right">Balance</th></tr></thead>
          <tbody>{d.trial_balance.map((a) => <tr key={a.code} className="border-t"><td className="py-1">{a.code} {a.name}</td><td className="text-right">{inr(a.debit_paise)}</td><td className="text-right">{inr(a.credit_paise)}</td><td className="text-right font-medium">{inr(a.balance_paise)}</td></tr>)}</tbody></table></Card>
        <Card title="Customer balances">{!bal.data ? <Loading /> : bal.data.length === 0 ? <Empty title="No outstanding balances" /> : bal.data.map((b) => <div key={b.customer} className="flex justify-between border-t py-1 text-sm"><span>{b.customer} <span className="text-xs text-slate-500">{b.invoices.join(", ")}</span></span><b>{inr(b.balance_paise)}</b></div>)}</Card>
      </div>
    </div>
  );
}

function JournalView() {
  const j = useApi<Journal[]>("/billing/journal", ["invoice.", "payment.", "part."]);
  return (
    <Card title="Double-entry journal" actions={<Button size="sm" variant="ghost" onClick={() => download("/billing/export/journal.csv", "journal.csv")}><Download className="h-3.5 w-3.5" />CSV</Button>}>
      {!j.data ? <Loading /> : <div className="space-y-2">{j.data.map((e) => (
        <div key={e.id} className="rounded-lg border p-2 text-xs"><div className="flex flex-wrap items-center gap-2"><b>{e.source_ref}</b><span className="text-slate-500">{e.posted_at}</span><Badge tone={e.balanced ? "green" : "rose"}>{e.balanced ? "balanced" : "unbalanced"}</Badge><span className="text-slate-600">{e.memo}</span></div>
          <table className="mt-1 w-full"><tbody>{e.lines.map((l, i) => <tr key={i}><td className={cx(l.credit_paise ? "pl-6" : "")}>{l.account}</td><td className="w-28 text-right">{l.debit_paise ? inr(l.debit_paise) : ""}</td><td className="w-28 text-right">{l.credit_paise ? inr(l.credit_paise) : ""}</td></tr>)}</tbody></table></div>
      ))}</div>}
    </Card>
  );
}

export default function Page() { return <Suspense fallback={<Loading />}><Inner /></Suspense>; }
