"use client";
import { AlertTriangle, CheckCircle2, Clock, Pause, Play, PlusCircle, Wrench } from "lucide-react";
import React, { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { uploadPhoto } from "./Photo";
import { Badge, Button, Field, Input, Modal, Select, StatusBadge, Textarea, cx } from "./ui";

export interface Card {
  id: number; code: string; name: string; status: string; ro: string; vehicle: string; registration: string; skill: string; certification: string | null;
  instructions: string | null; est_minutes: number; remaining_minutes: number; elapsed_minutes: number; parts: { id: number; part: string; qty: number; status: string; eta: string | null; on_shelf: boolean }[];
  blockers: string[]; waiting_customer: boolean; bay?: string | null; start_label: string | null; end_label: string | null; actual_start: string | null; actual_end: string | null; pause_reason: string | null; note?: string;
}

export function JobCard({ c, current, onChanged }: { c: Card; current?: boolean; onChanged: () => void }) {
  const { busy, run } = useAction();
  const [dlg, setDlg] = useState<null | "late" | "pause" | "part" | "finding" | "revise">(null);
  const act = (path: string, body: unknown, ok: string) => run(() => api(`/tech/jobs/${c.id}/${path}`, { body }), ok).then((x) => { if (x !== undefined) { setDlg(null); onChanged(); } });
  const canStart = (c.status === "scheduled" || c.status === "paused") && c.blockers.length === 0;
  return (
    <div className={cx("rounded-2xl border bg-white p-4 shadow-card", current && "border-sky-300 ring-2 ring-sky-100")}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-lg font-semibold">{c.code}</span><StatusBadge status={c.status === "scheduled" && c.blockers.length ? "blocked" : c.status === "scheduled" ? "ready" : c.status} />
        {c.waiting_customer && <Badge tone="violet">Customer waiting</Badge>}
        <span className="ml-auto text-sm text-slate-500">{c.ro}</span>
      </div>
      <div className="mt-1 text-base font-medium text-slate-800">{c.vehicle} <span className="text-sm text-slate-500">{c.registration}</span></div>
      <div className="text-sm text-slate-700"><Wrench className="mr-1 inline h-4 w-4" />{c.name}</div>
      {c.status !== "completed" && <div className="mt-1 rounded-lg bg-brand-50 px-2 py-1 text-sm text-brand-800"><b>Next:</b> {
        c.status === "active" ? `finish the work${c.bay ? ` in bay ${c.bay}` : ""}, then tap Complete` :
        c.blockers.length ? c.blockers[0] :
        c.status === "paused" ? "resume when ready" :
        c.start_label ? `start at ${c.start_label}${c.bay ? ` in bay ${c.bay}` : ""}` : "wait for the manager to schedule it"}</div>}
      <div className="mt-2 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
        <Info label="Planned" v={c.start_label ? `${c.start_label}–${c.end_label}` : "—"} />
        <Info label="Bay" v={c.bay ?? "—"} />
        <Info label="Estimate" v={`${c.est_minutes} min`} />
        <Info label={c.status === "active" ? "Elapsed / left" : "Remaining"} v={c.status === "active" ? `${c.elapsed_minutes} / ${c.remaining_minutes} min` : `${c.remaining_minutes} min`} />
      </div>
      <div className="mt-2 text-xs text-slate-600">Needs: {c.skill}{c.certification ? ` · ${c.certification}` : ""} · Parts: {c.parts.length ? c.parts.map((p) => `${p.part} ×${p.qty} (${p.status}${p.eta ? ", ETA " + p.eta : ""})`).join("; ") : "none"}</div>
      {c.instructions && <div className="mt-2 rounded-lg bg-slate-50 p-2 text-xs text-slate-700">{c.instructions}</div>}
      {c.note && <div className="mt-2 text-xs text-violet-700">{c.note}</div>}
      {c.pause_reason && c.status === "paused" && <div className="mt-2 text-xs text-violet-700">Paused: {c.pause_reason}</div>}
      {c.blockers.length > 0 && c.status !== "active" && c.status !== "completed" && (
        <ul className="mt-2 space-y-0.5 rounded-lg bg-rose-50 p-2 text-xs text-rose-800">{c.blockers.map((b, i) => <li key={i} className="flex gap-1"><AlertTriangle className="h-3.5 w-3.5 shrink-0" />{b}</li>)}</ul>
      )}
      {c.status !== "completed" && (
        <div className="mt-3 flex flex-wrap gap-2">
          {(c.status === "scheduled" || c.status === "paused") && <Button size="lg" disabled={!canStart} busy={busy} onClick={() => act("start", {}, c.status === "paused" ? "Resumed" : "Job started – clock running")}><Play className="h-5 w-5" />{c.status === "paused" ? "Resume" : "Start job"}</Button>}
          {c.status === "active" && <>
            <Button size="lg" busy={busy} onClick={() => act("complete", {}, "Job completed")}><CheckCircle2 className="h-5 w-5" />Complete</Button>
            <Button size="lg" variant="secondary" onClick={() => setDlg("pause")}><Pause className="h-5 w-5" />Pause</Button>
          </>}
          {(c.status === "active" || c.status === "paused" || c.status === "scheduled") && <Button size={c.status === "active" ? "lg" : "md"} variant={c.status === "active" ? "warning" : "secondary"} onClick={() => setDlg("revise")}><Clock className="h-5 w-5" />Update expected finish</Button>}
          <Button variant="secondary" onClick={() => setDlg("part")}>Waiting for part</Button>
          {(c.status === "active" || c.status === "paused") && <Button variant="secondary" onClick={() => setDlg("finding")}><PlusCircle className="h-4 w-4" />Extra work found</Button>}
        </div>
      )}
      {dlg === "late" && <LateDialog busy={busy} onClose={() => setDlg(null)} onSubmit={(m, note) => act("duration", { add_minutes: m, note }, `Reported +${m} min – manager alerted`)} />}
      {dlg === "revise" && <ReviseDialog cur={c.remaining_minutes} busy={busy} onClose={() => setDlg(null)} onSubmit={(m, note) => act("duration", { remaining_minutes: m, note }, m > c.remaining_minutes ? `Reported ${m - c.remaining_minutes} more minutes – manager alerted` : "Expected finish updated – manager alerted")} />}
      {dlg === "pause" && <ReasonDialog title="Pause job" label="Reason" busy={busy} onClose={() => setDlg(null)} onSubmit={(r) => act("pause", { reason: r }, "Paused")} />}
      {dlg === "part" && <ReasonDialog title="Waiting for part / wrong part" label="What is missing or wrong?" busy={busy} onClose={() => setDlg(null)} onSubmit={(r) => act("part-issue", { note: r }, "Parts counter and manager alerted")} />}
      {dlg === "finding" && <FindingDialog c={c} onClose={() => setDlg(null)} onDone={() => { setDlg(null); onChanged(); }} />}
    </div>
  );
}

function Info({ label, v }: { label: string; v: string }) {
  return <div className="rounded-lg bg-slate-50 px-2 py-1"><div className="text-[11px] text-slate-500">{label}</div><div className="font-medium">{v}</div></div>;
}

function LateDialog({ busy, onClose, onSubmit }: { busy: boolean; onClose: () => void; onSubmit: (m: number, note: string) => void }) {
  const [custom, setCustom] = useState("");
  const [note, setNote] = useState("");
  return (
    <Modal open onClose={onClose} title="Running late">
      <div className="space-y-3">
        <div className="grid grid-cols-2 gap-2">{[15, 30].map((m) => <Button key={m} size="lg" variant="warning" busy={busy} onClick={() => onSubmit(m, note)}>+{m} min</Button>)}</div>
        <div className="flex items-end gap-2"><Field label="Custom minutes"><Input type="number" min={5} max={240} value={custom} onChange={(e) => setCustom(e.target.value)} /></Field><Button disabled={!custom} busy={busy} onClick={() => onSubmit(Number(custom), note)}>Report</Button></div>
        <Field label="Note (optional)"><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. seized caliper bolt" /></Field>
      </div>
    </Modal>
  );
}

function ReviseDialog({ cur, busy, onClose, onSubmit }: { cur: number; busy: boolean; onClose: () => void; onSubmit: (m: number, note: string) => void }) {
  const [m, setM] = useState(String(cur));
  const [note, setNote] = useState("");
  return (
    <Modal open onClose={onClose} title="Update expected finish" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={!Number(m)} onClick={() => onSubmit(Number(m), note)}>Save</Button></>}>
      <div className="space-y-3">
        <p className="text-sm text-slate-600">Now: {cur} min left. How many minutes are left from now?</p>
        <div className="flex flex-wrap gap-2">{[10, 15, 30, 45].map((x) => <Button key={x} variant="secondary" onClick={() => setM(String(cur + x))}>+{x} min</Button>)}
          <Button variant="secondary" onClick={() => setM(String(Math.max(5, cur - 15)))}>Finishing sooner (−15)</Button></div>
        <Field label="Minutes left"><Input type="number" min={1} value={m} onChange={(e) => setM(e.target.value)} /></Field>
        <Field label="Why (optional)"><Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Seized bolt" /></Field>
      </div>
    </Modal>
  );
}

function ReasonDialog({ title, label, busy, onClose, onSubmit }: { title: string; label: string; busy: boolean; onClose: () => void; onSubmit: (r: string) => void }) {
  const [r, setR] = useState("");
  return (
    <Modal open onClose={onClose} title={title} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={r.trim().length < 3} onClick={() => onSubmit(r)}>Submit</Button></>}>
      <Field label={label}><Textarea value={r} onChange={(e) => setR(e.target.value)} autoFocus /></Field>
    </Modal>
  );
}

interface Draft { description: string; component: string | null; part_sku: string | null; part_name: string | null; labor_minutes: number | null;
  severity: string; recommendation: string; uncertain: boolean; customer_explanation: string; questions: string[]; source: string; ai_available: boolean;
  stock: { available: number; label: string } | null }

function FindingDialog({ c, onClose, onDone }: { c: Card; onClose: () => void; onDone: () => void }) {
  const parts = useApi<{ sku: string; name: string }[]>("/tech/parts-catalog", []);
  const [step, setStep] = useState<"capture" | "review">("capture");
  const [note, setNote] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [att, setAtt] = useState<number | null>(null);
  const [upErr, setUpErr] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [d, setD] = useState<Draft | null>(null);
  const [labor, setLabor] = useState("30");
  const keyRef = React.useRef(`f-${c.id}-${Date.now()}-${Math.random().toString(36).slice(2)}`);   // same key on every retry
  const { busy, run } = useAction();
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);
  const upload = async (f: File) => {
    setUploading(true); setUpErr(false);
    const id = await uploadPhoto(f).catch(() => null);
    setUploading(false);
    if (id) setAtt(id); else setUpErr(true);
  };
  const pick = (f?: File) => { if (!f) return; setFile(f); setPreview(URL.createObjectURL(f)); setAtt(null); void upload(f); };
  const draft = async () => {
    const r = await run(() => api<Draft>(`/tech/jobs/${c.id}/finding-draft`, { body: { note } }));
    if (r) { setD(r); setLabor(r.labor_minutes ? String(r.labor_minutes) : ""); setStep("review"); }
  };
  const send = () => run(() => api(`/tech/jobs/${c.id}/findings`, { body: {
    description: d!.description, severity: d!.severity, est_minutes: Number(labor), required_skill: c.skill,
    parts: d!.part_sku ? [{ sku: d!.part_sku, qty: 1 }] : [], attachment_id: att, customer_explanation: d!.customer_explanation,
    ai_draft: d, confidence: d!.uncertain ? "needs_advisor" : "confirmed", client_key: keyRef.current } }),
    d!.uncertain ? "Sent to the advisor to confirm" : "Finding sent to the advisor for pricing").then((x) => x !== undefined && onDone());
  return (
    <Modal open onClose={onClose} title="Extra work found" wide footer={step === "capture" ? <>
      <Button variant="secondary" onClick={onClose}>Cancel</Button>
      <Button busy={busy} disabled={note.trim().length < 3} onClick={draft}>Draft finding</Button></> : <>
      <Button variant="secondary" onClick={() => setStep("capture")}>Back</Button>
      <Button busy={busy || uploading} disabled={!d || d.description.length < 5 || !Number(labor)} onClick={send}>{d?.uncertain ? "Send to advisor to confirm" : "Confirm & send to advisor"}</Button></>}>
      <div className="space-y-3 text-sm">
        <div className="rounded-lg bg-slate-50 p-2 text-xs text-slate-700"><b>{c.vehicle}</b> {c.registration} · {c.name} · {c.ro}</div>
        {step === "capture" ? <>
          <Field label="1. Photo of what you found">
            <input type="file" accept="image/jpeg,image/png,image/webp" capture="environment" onChange={(e) => pick(e.target.files?.[0])} className="text-sm" />
          </Field>
          {preview && <div className="flex items-center gap-3">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={preview} alt="Preview" className="h-24 w-24 rounded object-cover" />
            <div className="text-xs">{uploading ? "Uploading…" : att ? <Badge tone="green">Photo attached to {c.ro}</Badge> : upErr ? <span className="text-rose-700">Upload failed. <button className="underline" onClick={() => file && upload(file)}>Retry</button> or continue without a photo.</span> : null}</div>
          </div>}
          <Field label="2. Say or type what you found" hint="Tip: the keyboard's microphone works here. Example: “Drive belt cracked. Replacement recommended. About 30 minutes of extra labour.”">
            <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} />
          </Field>
        </> : d && <>
          <div className="text-[11px] text-slate-500">{d.source === "ai" ? "Drafted by AI from your note — check every field." : "Drafted without AI (rules) — check every field."}</div>
          {d.questions.length > 0 && <ul className="rounded-md bg-amber-50 p-2 text-xs text-amber-900">{d.questions.map((q, i) => <li key={i}>• {q}</li>)}</ul>}
          <Field label="Finding (what you saw)"><Textarea value={d.description} rows={2} onChange={(e) => setD({ ...d, description: e.target.value })} /></Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Part"><Select value={d.part_sku ?? ""} onChange={(e) => setD({ ...d, part_sku: e.target.value || null })}><option value="">No part</option>{(parts.data || []).map((p) => <option key={p.sku} value={p.sku}>{p.name}</option>)}</Select></Field>
            <Field label="Extra labour (minutes of work)" hint="Only your work time. The pickup time is decided separately (parts may take longer)."><Input type="number" min={5} value={labor} onChange={(e) => setLabor(e.target.value)} /></Field>
            <Field label="Severity"><Select value={d.severity} onChange={(e) => setD({ ...d, severity: e.target.value })}>{["low", "medium", "high", "safety"].map((x) => <option key={x}>{x}</option>)}</Select></Field>
            <Field label="Your recommendation"><Select value={d.uncertain ? "needs_advisor" : d.recommendation} onChange={(e) => setD({ ...d, recommendation: e.target.value, uncertain: e.target.value === "needs_advisor" })}>
              <option value="replace">Replace</option><option value="repair">Repair</option><option value="monitor">Monitor</option><option value="needs_advisor">Not sure — advisor to confirm</option></Select></Field>
          </div>
          {d.stock && <div className={cx("text-xs", d.stock.available > 0 ? "text-emerald-700" : "text-amber-800")}>Stock: {d.stock.label}</div>}
          <Field label="What the customer will read (you can edit)"><Textarea value={d.customer_explanation} rows={3} onChange={(e) => setD({ ...d, customer_explanation: e.target.value })} /></Field>
          <p className="text-xs text-slate-500">Prices come from the advisor's itemised quote. Nothing reaches the customer until the advisor sends it, and the work is only scheduled after the customer approves.</p>
        </>}
      </div>
    </Modal>
  );
}
