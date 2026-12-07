"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import type { OfferV } from "@/components/OfferPanel";
import { Badge, Button, Card, ErrorBox, Field, Loading, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

const DONE: Record<string, string> = {
  accepted: "Booked. You will get one confirmation with the drop-off and pickup times.",
  declined: "You declined this time. The service desk will contact you.",
  other_time_requested: "Request sent. The service desk will offer another time.",
  expired: "This offer expired. The service desk will offer a new time.",
  withdrawn: "The service desk withdrew this offer (the time is no longer available). A new one will follow.",
  failed: "Sorry — that time was just taken. The service desk will offer another time.",
};

export default function OfferPage() {
  const { id } = useParams<{ id: string }>();
  const o = useApi<OfferV>(`/customer/offers/${id}`, ["offer.", "notification."]);
  const [mode, setMode] = useState<null | "decline" | "other_time">(null);
  const [note, setNote] = useState("");
  const { busy, run } = useAction();
  if (o.error && !o.data) return <ErrorBox error={o.error} retry={o.reload} />;
  if (!o.data) return <Loading />;
  const x = o.data;
  const answer = async (decision: string) => {
    const r = await run(() => api<OfferV>(`/customer/offers/${x.id}/respond`, { body: { decision, note } }));
    if (r) o.setData(r); else void o.reload();
    setMode(null);
  };
  const live = x.status === "offered" || x.status === "held";
  return (
    <div className="mx-auto max-w-xl space-y-4">
      <Card title={<span className="flex items-center gap-2">New time for your {x.vehicle}{!live && <Badge tone={x.status === "accepted" ? "teal" : "slate"}>{x.status.replace(/_/g, " ")}</Badge>}</span>}>
        <div className="space-y-3 text-sm">
          <div className="rounded-xl bg-brand-50 p-4">
            <div className="text-lg font-semibold text-brand-900">{x.date_label}</div>
            <div className="text-brand-900">Drop off by <b>{x.dropoff_label}</b> · ready about <b>{x.finish_label}</b></div>
            <div className="mt-1 text-xs text-brand-800">{x.services.join(", ")}{x.technician ? ` · with ${x.technician.split(" ")[0]}` : ""}</div>
          </div>
          {x.note && <div className="rounded-lg border p-2 text-slate-700">From the service desk: {x.note}</div>}
          {x.overnight?.on_site && <div className="text-xs text-slate-600">Your car stays with us overnight{x.overnight.arrangement ? `: ${x.overnight.arrangement}` : ""}.</div>}
          {live ? <>
            <p className="text-xs text-slate-500">We are holding this time for you until {x.expires_label}. Nothing changes unless you accept.</p>
            {mode ? <div className="space-y-2">
              <Field label={mode === "decline" ? "Anything we should know? (optional)" : "Which day or time suits you?"}><Textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
              <div className="flex gap-2"><Button busy={busy} onClick={() => answer(mode)}>{mode === "decline" ? "Decline this time" : "Ask for another time"}</Button><Button variant="ghost" onClick={() => setMode(null)}>Back</Button></div>
            </div> : <div className="grid gap-2 sm:grid-cols-3">
              <Button size="lg" busy={busy} onClick={() => answer("accept")}>Accept</Button>
              <Button size="lg" variant="secondary" onClick={() => setMode("other_time")}>Another time</Button>
              <Button size="lg" variant="ghost" onClick={() => setMode("decline")}>Decline</Button>
            </div>}
          </> : <div className="rounded-lg bg-slate-50 p-3">{DONE[x.status] ?? "This offer is closed."}</div>}
          <Link href={`/customer/messages?ro=${x.ro_id}`} className="block text-xs text-brand-700">Contact the service desk</Link>
        </div>
      </Card>
    </div>
  );
}
