"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast, useAction } from "@/lib/hooks";
import { OfferPanel } from "./OfferPanel";
import { Badge, Button, Field, Loading, Modal, Textarea } from "./ui";

export interface LeaveV {
  id: number; technician: string; date: string; label: string; kind: string; reason: string | null; approval: string;
  status_label: string; active: boolean; decided_by: string | null; decided_at: string | null; decision_reason: string | null;
  stopped_at: string | null; operational_status: string;
}
interface Affected { job_id: number; service: string; duration: number; now: string; customer: string; vehicle: string; ro_id: number; ro: string; option: string; option_label: string; tech?: string; pickup_change?: boolean }
interface Preview extends LeaveV { affected: Affected[]; summary: string }

/** Decision 1 of 3: the leave itself. Approving blocks the calendar and starts recovery; declining changes nothing.
 *  Recovery (decision 2) and each customer's new date (decision 3) are separate, explicit steps. */
export function LeaveDecision({ id, open, onClose, onDone }: { id: number | null; open: boolean; onClose: () => void; onDone?: () => void }) {
  const [pv, setPv] = useState<Preview | null>(null);
  const [reason, setReason] = useState("");
  const [declining, setDeclining] = useState(false);
  const [offerFor, setOfferFor] = useState<Affected | null>(null);
  const { busy, run } = useAction();
  const load = async () => { if (id) setPv(await api<Preview>(`/manager/leave-requests/${id}/preview`).catch(() => null)); };
  useEffect(() => { if (open) { setPv(null); setDeclining(false); setReason(""); void load(); } }, [open, id]); // eslint-disable-line react-hooks/exhaustive-deps

  const decide = async (approve: boolean) => {
    const r = await run(() => api<LeaveV & { repeated: boolean }>(`/manager/leave-requests/${id}/${approve ? "approve" : "decline"}`, { body: { reason } }));
    if (r) {
      if (r.repeated) toast(`Already decided: ${r.status_label}${r.decided_by ? ` by ${r.decided_by}` : ""}. Nothing changed.`, "warning");
      else toast(r.approval === "approved" ? "Leave approved" : "Leave declined", "success");
      await load();
      onDone?.();
    }
  };
  const decided = pv && pv.approval !== "pending";
  return (
    <>
      <Modal open={open && !offerFor} onClose={onClose} wide title={pv ? `${pv.technician}: ${pv.kind === "emergency" ? "unable to continue" : "leave request"}` : "Leave request"}
        footer={pv && !decided ? (declining ?
          <div className="flex w-full flex-wrap items-center justify-end gap-2"><Button variant="ghost" onClick={() => setDeclining(false)}>Back</Button><Button variant="secondary" busy={busy} disabled={reason.trim().length < 3} onClick={() => decide(false)}>Decline leave</Button></div> :
          <div className="flex w-full flex-wrap items-center justify-end gap-2"><Button variant="secondary" onClick={() => setDeclining(true)}>Decline…</Button><Button busy={busy} onClick={() => decide(true)}>Approve leave</Button></div>) : undefined}>
        {!pv ? <Loading /> : <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{pv.label}</span><Badge tone={pv.approval === "pending" ? "amber" : pv.approval === "approved" ? "teal" : "slate"}>{pv.status_label}</Badge></div>
          {pv.reason && <div className="text-slate-600">Reason given: {pv.reason}</div>}
          <div className="rounded-lg bg-slate-50 p-3">{pv.summary}</div>
          {pv.affected.length > 0 && <div>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Customers affected</div>
            <ul className="divide-y rounded-lg border">
              {pv.affected.map((a) => <li key={a.job_id} className="flex flex-wrap items-center justify-between gap-2 p-2.5">
                <div><div className="font-medium">{a.customer} · {a.vehicle}</div><div className="text-xs text-slate-600">{a.service} ({a.duration} min) · now {a.now}</div>
                  <div className={a.option === "same_day" ? "text-xs text-brand-700" : "text-xs text-amber-700"}>{a.option_label}</div></div>
                {decided && pv.approval === "approved" && (a.option !== "same_day" || a.pickup_change) && <Button size="sm" onClick={() => setOfferFor(a)}>Offer {a.customer.split(" ")[0]} a new slot</Button>}
              </li>)}
            </ul>
          </div>}
          {declining && <Field label="Reason for declining (sent to the technician)"><Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} /></Field>}
          {!decided && !declining && <Field label="Note (optional)"><Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} /></Field>}
          {decided && <p className="text-xs text-slate-600">Decided{pv.decided_by ? ` by ${pv.decided_by}` : ""}{pv.decided_at ? ` at ${pv.decided_at}` : ""}.
            {pv.approval === "approved" ? " The calendar is blocked; same-day moves appear as a recovery plan to review. Customers who need another day get an offer only when you send one." :
             pv.kind === "emergency" ? " Declining does not make the technician available: only a recorded return does." : " Nothing in the schedule changed."}</p>}
          <p className="text-[11px] text-slate-500">Three separate decisions: the leave, the recovery plan, and each customer&apos;s new date. Automatic rules never decide leave or customer consent.</p>
        </div>}
      </Modal>
      <OfferPanel open={!!offerFor} roId={offerFor?.ro_id ?? null} customer={offerFor?.customer} onClose={() => { setOfferFor(null); void load(); }} />
    </>
  );
}
