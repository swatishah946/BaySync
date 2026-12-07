"use client";
import { AlertTriangle, ArrowRight, CheckCircle2, ShieldAlert, XCircle } from "lucide-react";
import React, { useEffect, useState } from "react";
import { api, ApiError, inr } from "@/lib/api";
import { toast, useAction } from "@/lib/hooks";
import type { DiffRow, Disruption, PlanDetail, PlanSummary, PlanVisit } from "@/lib/types";
import { Badge, Button, Confirm, cx, Field, Modal, Severity, Textarea } from "./ui";

const STATUS_TONE: Record<string, string> = { detected: "blue", analyzing: "blue", plans_ready: "teal", awaiting_decision: "violet",
  needs_intervention: "rose", resolved: "green", no_impact: "slate", superseded: "slate" };

/** One case: customer & vehicle first, then what happened, the outcome and who must act. */
export function DisruptionCard({ d, onOpen, compact, actions }: { d: Disruption; onOpen?: () => void; compact?: boolean; actions?: React.ReactNode }) {
  const v = d.visit;
  return (
    <div className={cx("rounded-lg border bg-white p-3 text-sm", d.status === "needs_intervention" ? "border-rose-300" : d.status === "plans_ready" ? "border-brand-300" : "border-slate-200")}>
      <div className="flex flex-wrap items-center gap-1.5">
        <ShieldAlert className={cx("h-4 w-4", d.status === "resolved" || d.status === "no_impact" ? "text-slate-400" : "text-rose-500")} />
        <span className="font-semibold text-slate-800">{v ? `${v.customer} · ${v.vehicle}` : d.title}</span>
        <Badge tone={STATUS_TONE[d.status] || "slate"}>{d.pending ? <span className="inline-flex items-center gap-1"><span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" />{d.status_label}</span> : d.status_label}</Badge>
        <span className="ml-auto text-[11px] text-slate-400">{d.created_at}</span>
      </div>
      <div className="mt-0.5 text-xs text-slate-500">{d.family_label}{v ? ` · ${v.registration ?? ""} · ${v.services.join(", ")}` : ""}{v?.waiting ? " · customer waiting on site" : ""}</div>
      <div className="mt-1 text-xs text-slate-700">{d.reason}</div>
      {d.status === "needs_intervention" && d.next_action && (
        <div className="mt-1.5 rounded bg-rose-50 p-1.5 text-xs text-rose-900"><b>{d.owner_label ?? "Manager"}:</b> {d.next_action}
          {d.outcome?.earliest_alternative && <div className="mt-0.5">Earliest alternative: {d.outcome.earliest_alternative}</div>}</div>
      )}
      {d.status === "no_impact" && d.outcome?.reason && <div className="mt-1.5 rounded bg-slate-50 p-1.5 text-xs text-slate-700"><b>Keep current schedule:</b> {d.outcome.reason}</div>}
      {d.status === "resolved" && <div className="mt-1.5 text-xs text-emerald-800">{d.outcome?.label ?? d.resolution}</div>}
      {!compact && d.impact?.predicted_late && d.impact.predicted_late.length > 0 && d.status !== "resolved" && (
        <div className="mt-1 text-xs text-amber-800">Pickups at risk: {d.impact.predicted_late.map((p) => `${p.ro} ${p.promised_label} → ${p.predicted_label}`).join("; ")}</div>
      )}
      {!compact && <div className="mt-1 text-[11px] text-slate-400">{v?.ro ? `${v.ro} · ` : ""}{d.source}</div>}
      {(onOpen || actions) && <div className="mt-2 flex flex-wrap gap-1.5">{onOpen && <Button size="sm" variant="secondary" onClick={onOpen}>Open</Button>}{actions}</div>}
    </div>
  );
}

export function DiffTable({ diff }: { diff: DiffRow[] }) {
  if (!diff.length) return <p className="text-xs text-slate-500">No assignment changes versus the published schedule.</p>;
  return (
    <table className="w-full text-xs">
      <thead><tr className="text-left text-slate-500"><th className="py-1">Job</th><th>Before</th><th></th><th>After</th></tr></thead>
      <tbody>
        {diff.map((r) => (
          <tr key={r.job_id} className="border-t align-top">
            <td className="py-1 pr-2 font-medium">{r.job}<div className="font-normal text-slate-400">{r.ro}</div></td>
            <td className="py-1 pr-1 text-slate-600">{r.before ? `${r.before.tech} · ${r.before.bay} · ${r.before.start_label}` : <span className="text-slate-400">unassigned</span>}</td>
            <td className="py-1"><ArrowRight className="h-3 w-3 text-slate-400" /></td>
            <td className="py-1 text-slate-800">{r.after ? `${r.after.tech} · ${r.after.bay} · ${r.after.start_label}–${r.after.end_label}` : <span className="text-rose-700">unassigned: {r.unassigned_reason}</span>}
              <div className="text-[10px] text-slate-400">{r.change.join(", ")}</div></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Metrics({ p }: { p: PlanSummary }) {
  return (
    <div className="grid grid-cols-3 gap-1.5 text-center text-[11px]">
      <M label="Jobs moved" v={p.jobs_moved} />
      <M label="Tech changes" v={p.technician_changes} />
      <M label="On-time (det.)" v={p.on_time} />
      <M label="On-time prob." v={p.on_time_prob != null ? `${Math.round(p.on_time_prob * 100)}%` : "—"} hint="Monte Carlo estimate" />
      <M label="Late min" v={p.late_minutes} />
      <M label="Unassigned" v={p.unassigned_count} warn={p.unassigned_count > 0} />
      <M label="Idle min" v={p.idle_minutes} />
      <M label="Sourcing" v={inr(p.sourcing_cost_paise)} />
      <M label="Validity" v={p.valid ? "Valid" : `${p.violations} errors`} warn={!p.valid} />
    </div>
  );
}
function M({ label, v, warn, hint }: { label: string; v: React.ReactNode; warn?: boolean; hint?: string }) {
  return <div className={cx("rounded-md border px-1 py-1", warn ? "border-rose-200 bg-rose-50" : "bg-slate-50")} title={hint}><div className="text-slate-500">{label}</div><div className={cx("font-semibold", warn ? "text-rose-700" : "text-slate-800")}>{v}</div></div>;
}

/** Keep the recommendation plus only options that are a genuinely different decision. */
export function splitOptions(ready: PlanSummary[]): { shown: PlanSummary[]; hidden: PlanSummary[] } {
  const rec = ready.find((p) => p.recommended) || ready[0];
  if (!rec) return { shown: [], hidden: [] };
  const shown = [rec];
  const hidden: PlanSummary[] = [];
  for (const p of ready) {
    if (p.id === rec.id) continue;
    const different = p.on_time !== rec.on_time || Math.abs((p.late_minutes ?? 0) - (rec.late_minutes ?? 0)) >= 10 ||
      (p.sourcing_cost_paise ?? 0) !== (rec.sourcing_cost_paise ?? 0) || (p.unassigned_count ?? 0) !== (rec.unassigned_count ?? 0) ||
      (p.jobs_moved ?? 0) <= (rec.jobs_moved ?? 0) - 2;
    (different ? shown : hidden).push(p);
  }
  return { shown, hidden };
}

function changeLines(p: PlanSummary): string[] {
  const ex = p.explanation || [];
  return ex.slice(1, ex.length > 2 ? -1 : undefined).filter((x) => !x.includes("left unassigned"));
}

function names(xs: string[], n = 3): string {
  return xs.length <= n ? xs.join("; ") : `${xs.slice(0, n).join("; ")} and ${xs.length - n} more`;
}

const EFFECT: Record<string, { label: string; cls: string }> = {
  better: { label: "earlier", cls: "text-emerald-700" }, worse: { label: "later", cls: "text-amber-800" },
  unscheduled: { label: "needs a slot", cls: "text-rose-700" }, same: { label: "pickup unchanged", cls: "text-slate-500" } };

export function VisitList({ visits, max = 6 }: { visits: PlanVisit[]; max?: number }) {
  if (!visits.length) return <p className="text-xs text-slate-500">No customer is affected.</p>;
  return (
    <ul className="space-y-1.5">
      {visits.slice(0, max).map((v) => (
        <li key={v.ro_id} className="rounded-md border border-slate-100 bg-slate-50/60 p-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-semibold text-slate-800">{v.customer} · {v.vehicle}</span>
            {v.waiting && <Badge tone="amber">waiting on site</Badge>}
            {v.needs_call && <Badge tone="rose">call customer</Badge>}
            <span className={cx("ml-auto font-medium", EFFECT[v.effect].cls)}>{EFFECT[v.effect].label}</span>
          </div>
          {v.pickup && <div className="mt-0.5 text-slate-700">Pickup promise {v.pickup.promise ?? "—"} · ready {v.pickup.before ?? "—"} → <b>{v.pickup.after ?? "not scheduled"}</b></div>}
          {v.changes.map((c, i) => (
            <div key={i} className="text-slate-600">{c.service}: {c.before ? `${c.before} → ` : ""}{c.after ?? <span className="text-rose-700">no slot — {c.unassigned_reason}</span>}</div>
          ))}
          {v.pre_existing && <div className="mt-0.5 text-[11px] text-slate-500">Before this plan: {v.pre_existing}</div>}
          <div className="text-[10px] text-slate-400">{v.ro}{v.registration ? ` · ${v.registration}` : ""}</div>
        </li>
      ))}
      {visits.length > max && <li className="text-[11px] text-slate-500">…and {visits.length - max} more vehicle(s)</li>}
    </ul>
  );
}

function Compare({ c }: { c: NonNullable<PlanSummary["comparison"]> }) {
  const rows: [string, string, (x: Record<string, number | null>) => React.ReactNode][] = [
    ["On-time pickups", "on_time_pickups", (x) => `${x.on_time_pickups ?? "—"}/${x.pickups_with_promise ?? "—"}`],
    ["Worst delay", "deterministic_late_minutes_max", (x) => `${x.deterministic_late_minutes_max ?? 0} min`],
    ["Late minutes (all)", "deterministic_late_minutes_total", (x) => `${x.deterministic_late_minutes_total ?? 0}`],
    ["Services without a slot", "jobs_unassigned", (x) => `${x.jobs_unassigned ?? 0}`],
    ["Jobs moved", "jobs_moved", (x) => `${x.jobs_moved ?? 0}`],
    ["Extra cost", "added_sourcing_cost_paise", (x) => inr(Number(x.added_sourcing_cost_paise ?? 0))],
  ];
  return (
    <table className="w-full text-xs">
      <thead><tr className="text-left text-slate-500"><th className="py-0.5">Same facts</th><th>Keep current order</th><th>This plan</th></tr></thead>
      <tbody>{rows.map(([l, , f]) => <tr key={l} className="border-t"><td className="py-0.5 text-slate-600">{l}</td><td>{f(c.keep_order)}</td><td className="font-semibold">{f(c.recovery)}</td></tr>)}</tbody>
    </table>
  );
}

export function CandidateCard({ p, disruptions = [], onPreview, onEdit, onPublished, onSwitch, previewing, equivalent = 0 }:
  { p: PlanSummary; disruptions?: Disruption[]; onPreview: () => void; onEdit: () => void; onPublished: () => void; onSwitch?: (id: number) => void; previewing: boolean; equivalent?: number }) {
  const [open, setOpen] = useState(false);
  const [people, setPeople] = useState(true);
  const [detail, setDetail] = useState<PlanDetail | null>(null);
  const [rejectOpen, setRejectOpen] = useState(false);
  const { busy, run } = useAction();
  const what = p.cases?.length ? p.cases : disruptions.filter((d) => p.disruption_ids.includes(d.id)).map((d) => ({ id: d.id, family_label: d.family_label, reason: d.reason, title: d.title, status: d.status }));
  const expand = async () => {
    setOpen(!open);
    if (!detail) setDetail(await api<PlanDetail>(`/manager/plans/${p.id}`));
  };
  // the approval dialog lives in a page-level host, so it survives this card turning "retired" or disappearing
  const approve = () => openApproval({ planId: p.id, baseVersion: p.base_version, plan: p, onDone: onPublished, onSwitch,
    defaultReason: what[0] ? `${what[0].title}: ${what[0].reason}`.slice(0, 300) : `Approved ${p.label}` });
  if (p.status === "stale" || p.status === "published") {
    const sb = p.superseded_by;
    return (
      <div className="rounded-lg border border-slate-300 bg-slate-50 p-3 text-sm">
        <div className="flex items-center gap-2 font-semibold text-slate-800"><AlertTriangle className="h-4 w-4 text-slate-500" />Retired · {p.label}</div>
        <p className="mt-1 text-xs text-slate-700">{sb ? `Schedule v${sb.version} was published by ${sb.actor} at ${sb.at}; this option can no longer be approved.` :
          p.revised_by ? "Time passed or facts changed after it was opened, so an updated version was prepared." : "Workshop facts changed since it was made:"}</p>
        {!sb && p.superseded_reason.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-slate-700">{p.superseded_reason.slice(0, 3).map((r, i) => <li key={i}>{r}</li>)}</ul>}
        <div className="mt-2 flex gap-2">
          {sb && <Button size="sm" variant="secondary" onClick={() => (window.location.href = "/manager/board")}>View published schedule</Button>}
          {onSwitch && p.revised_by ? <Button size="sm" onClick={() => onSwitch(p.revised_by!)}>Review updated plan</Button> : null}
          <Button size="sm" variant="ghost" onClick={() => run(() => api(`/manager/plans/${p.id}/discard`, { method: "POST" })).then(onPublished)}>Dismiss</Button>
        </div>
      </div>
    );
  }
  const c = p.comparison;
  return (
    <div className={cx("rounded-xl border bg-white p-3 text-sm shadow-sm", p.recommended ? "border-brand-400 ring-1 ring-brand-200" : "border-slate-200", previewing && "outline outline-2 outline-brand-600")}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-xs font-semibold uppercase tracking-wide text-brand-700">{p.recommended ? "Recommended" : "Alternative"}</span>
        <span className="text-xs text-slate-500">{p.label}</span>
        {p.kind === "manual" && <Badge>draft</Badge>}
        {p.kind === "manual" && p.superseded_by && <Badge tone="amber">based on an older schedule – review before approving</Badge>}
      </div>
      {what.length > 0 && (
        <div className="mt-2"><div className="text-[11px] font-semibold uppercase text-slate-500">What happened</div>
          {what.map((d) => <div key={d.id} className="text-xs text-slate-800"><b>{d.title}</b> — {d.reason}</div>)}</div>
      )}
      <div className="mt-2"><div className="text-[11px] font-semibold uppercase text-slate-500">What you are approving</div>
        <div className="text-xs font-medium text-slate-800">{p.summary_line}</div>
        {p.benefits.length > 0 && <div className="text-xs text-emerald-800">Benefits: {names(p.benefits)}</div>}
        {p.worse.length > 0 && <div className="text-xs text-amber-800">Pickup gets later ({p.worse.length}): {names(p.worse)}</div>}
        {p.calls.length > 0 && <div className="text-xs text-rose-700">Needs a call ({p.calls.length}): {names(p.calls)}</div>}
        {!p.worse.length && !p.calls.length && <div className="text-xs text-slate-600">No customer's pickup gets worse.</div>}
      </div>
      <div className="mt-2 grid gap-1 text-xs sm:grid-cols-2">
        <div><span className="font-semibold text-slate-500">Extra cost: </span>{p.sourcing_cost_paise ? inr(p.sourcing_cost_paise) : "none"}</div>
        <div><span className="font-semibold text-slate-500">Pickups on time: </span>{p.on_time}{p.late_max ? ` · worst delay ${p.late_max} min` : ""}</div>
        {p.unassigned_reasons.length > 0 && <div className="sm:col-span-2 rounded bg-rose-50 p-1.5 text-rose-800"><b>Still needs a slot:</b> {p.unassigned_reasons.map((u) => `${u.reason}`).join("; ")}</div>}
      </div>
      {people && <div className="mt-2"><VisitList visits={p.visits} max={20} /></div>}
      {c && <div className="mt-2 rounded-md border border-slate-100 p-2"><Compare c={c} /></div>}
      <div className={cx("mt-2 flex items-center gap-1.5 text-xs", p.valid ? "text-emerald-700" : "text-rose-700")}>
        {p.valid ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
        {p.valid ? "All schedule rules pass" : `${p.violations} rule problem(s) – approving will offer an updated plan`}
        {p.valid_until_label && <span className="text-slate-500">· approve before {p.valid_until_label} (first move)</span>}
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5">
        <Button size="sm" variant="secondary" onClick={() => setPeople(!people)}>{people ? "Hide affected customers" : "Review affected customers"}</Button>
        <Button size="sm" variant="secondary" onClick={onPreview}>{previewing ? "Showing on board" : "Preview on board"}</Button>
        <Button size="sm" onClick={approve}>Approve & notify</Button>
        <Button size="sm" variant="ghost" onClick={onEdit}>Edit schedule</Button>
        <Button size="sm" variant="ghost" onClick={() => setRejectOpen(true)}>Not now</Button>
      </div>
      <button className="mt-2 text-xs text-brand-700 hover:underline" onClick={expand}>{open ? "Hide details" : "Details: job changes, rule checks, risk"}</button>
      {equivalent > 0 && <div className="mt-1 text-[11px] text-slate-500">{equivalent} other option(s) gave the same outcome and are hidden.</div>}
      {open && detail && (
        <div className="mt-2 space-y-2 border-t pt-2">
          <Metrics p={p} />
          <DiffTable diff={detail.diff} />
          {detail.metrics.risk && <p className="text-[11px] text-slate-500">{detail.metrics.risk.label}: {detail.metrics.risk.samples} samples, expected total delay {detail.metrics.risk.expected_total_delay_min} min. Engine: {p.engine}. Disruption score {p.move_cost ?? "—"} (moves weighted for imminent/staged/repeat).</p>}
          {detail.validation.length > 0 && <ul className="list-disc pl-5 text-xs text-rose-700">{detail.validation.map((v, i) => <li key={i}>{v.rule}: {v.message}</li>)}</ul>}
        </div>
      )}
      <Confirm open={rejectOpen} title={`Set aside "${p.label}"?`} requireReason="Reason" busy={busy} onClose={() => setRejectOpen(false)}
        onConfirm={async () => { await run(() => api(`/manager/plans/${p.id}/discard`, { method: "POST" }), "Plan set aside"); setRejectOpen(false); onPublished(); }} />
    </div>
  );
}

interface PublishErr { code?: string; message?: string; reasons?: string[]; revised_proposal_id?: number; revised_valid?: boolean; changes?: DiffRow[];
  newly_unscheduled?: { job: string; reason: string }[]; valid_until_label?: string | null; new_facts?: string[]; replacement_ids?: number[];
  cause?: string; cause_label?: string; changed_visits?: PlanVisit[]; blockers?: string[];
  published_by?: { version: number; actor: string; at: string | null; reason: string | null } | null; violations?: { message: string }[] }

/** After a publish or a "someone else published" conflict, ask the server what is actually settled. */
function CaseStatus({ ids }: { ids: number[] }) {
  const [rows, setRows] = useState<Disruption[] | null>(null);
  useEffect(() => {
    let live = true;
    Promise.all(ids.map((id) => api<Disruption>(`/manager/disruptions/${id}`).catch(() => null)))
      .then((r) => live && setRows(r.filter(Boolean) as Disruption[]));
    return () => { live = false; };
  }, [ids]);
  if (!ids.length) return null;
  if (!rows) return <p className="text-xs text-slate-500">Checking which cases this settled…</p>;
  return (
    <ul className="space-y-1 text-xs">
      {rows.map((d) => (
        <li key={d.id} className={cx("rounded p-1.5", d.status === "resolved" || d.status === "no_impact" ? "bg-emerald-50 text-emerald-900" : "bg-amber-50 text-amber-900")}>
          <b>{d.title}</b>: {d.status === "resolved" ? d.outcome?.label ?? "handled" :
            d.status === "needs_intervention" ? `still open — ${d.owner_label ?? "Manager"}: ${d.next_action}` :
            d.pending ? "being re-checked against the new schedule" : d.status_label}
        </li>
      ))}
    </ul>
  );
}

export function PublishDialog({ open, onClose, planId, baseVersion, onDone, onSwitch, defaultReason = "", plan }:
  { open: boolean; onClose: () => void; planId: number; baseVersion: number; onDone: () => void; onSwitch?: (id: number) => void; defaultReason?: string; plan?: PlanSummary }) {
  const [reason, setReason] = useState(defaultReason);
  const [err, setErr] = useState<PublishErr | null>(null);
  const [done, setDone] = useState<{ version: number } | null>(null);
  const [target, setTarget] = useState<{ id: number; base?: number }>({ id: planId, base: baseVersion });
  const { busy, run } = useAction();
  useEffect(() => { if (open) { setErr(null); setDone(null); setTarget({ id: planId, base: baseVersion }); setReason((r) => r || defaultReason); } }, [open, planId, baseVersion, defaultReason]);
  const ids = plan?.disruption_ids ?? [];
  const publish = async (id: number, base?: number) => {
    setErr(null);
    try {
      const r = await api<{ version: number; changes: number }>(`/manager/plans/${id}/publish`, { body: { reason, expected_version: base } });
      toast(`Published schedule v${r.version}. Technicians, parts and affected customers were notified.`, "success");
      setDone({ version: r.version });
      onDone();
    } catch (e) {
      const d = e instanceof ApiError && typeof e.detail === "object" ? (e.detail as PublishErr) : { message: e instanceof Error ? e.message : "Publish failed" };
      setErr(d);
      onDone();   // reconcile immediately with the authoritative schedule and open decisions
    }
  };
  const revised = err?.code === "REVISION_REQUIRED" && err.revised_proposal_id;
  const stale = err?.code === "STALE_PLAN";
  const otherPublished = stale && !!err?.published_by;
  const [repl, setRepl] = useState<PlanSummary | null>(null);
  useEffect(() => {
    setRepl(null);
    if (stale && err?.replacement_ids?.length) api<PlanSummary>(`/manager/plans/${err.replacement_ids[0]}`).then(setRepl).catch(() => setRepl(null));
  }, [stale, err]);
  return (
    <Modal open={open} onClose={onClose} title={done ? `Published as v${done.version}` : revised || (stale && repl && !otherPublished) ? "Plan updated – please review" : otherPublished ? "Already published" : stale ? "Plan out of date" : "Approve & publish schedule"} wide={!!revised || !!repl} footer={<>
      <Button variant="secondary" onClick={onClose}>{done || stale ? "Close" : "Cancel"}</Button>
      {(done || otherPublished) && <Button variant="secondary" onClick={() => { onClose(); window.location.href = "/manager/board"; }}>View published schedule</Button>}
      {stale && repl && !done && <>
        {onSwitch && <Button variant="secondary" onClick={() => { onClose(); onSwitch(repl.id); }}>Preview on board</Button>}
        <Button busy={busy} disabled={reason.trim().length < 3 || !repl.valid} onClick={() => run(() => publish(repl.id, repl.base_version))}>Approve updated plan</Button>
      </>}
      {revised && !done && <>
        {onSwitch && <Button variant="secondary" onClick={() => { onClose(); onSwitch(err!.revised_proposal_id!); }}>Preview on board</Button>}
        <Button busy={busy} disabled={reason.trim().length < 3 || !err!.revised_valid} onClick={() => { const rid = err!.revised_proposal_id!; setTarget({ id: rid }); void run(() => publish(rid)); }}>Approve updated plan</Button>
      </>}
      {!revised && !stale && !done && <Button busy={busy} disabled={reason.trim().length < 3} onClick={() => run(() => publish(target.id, target.base))}>Approve & notify</Button>}
    </>}>
      <div className="space-y-3 text-sm">
        {done && <><p className="text-slate-700">Schedule v{done.version} is live. Cases this settles:</p><CaseStatus ids={ids} /></>}
        {!err && !done && plan && (
          <div className="space-y-2">
            <p className="text-slate-700"><b>{plan.summary_line}</b></p>
            <VisitList visits={plan.visits} max={4} />
            <p className="text-xs text-slate-500">The server re-checks every rule against the latest facts before publishing. If anything changed, nothing is published and you will see what is different.</p>
          </div>
        )}
        {revised && (
          <div className="space-y-2">
            <div className="rounded-md bg-amber-50 p-3 text-amber-900"><b>Not published.</b> {err!.cause_label ?? err!.message}.
              {err!.reasons && err!.reasons.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{err!.reasons.slice(0, 4).map((r, i) => <li key={i}>{r}</li>)}</ul>}</div>
            <div className="text-xs font-semibold text-slate-700">Who is affected by the updated plan</div>
            {err!.changed_visits?.length ? <VisitList visits={err!.changed_visits} max={8} /> : <DiffTable diff={err!.changes || []} />}
            {!err!.revised_valid && err!.blockers && err!.blockers.length > 0 && (
              <div className="rounded-md bg-rose-50 p-3 text-xs text-rose-800"><b>No feasible replacement.</b> Blocker: {err!.blockers.slice(0, 3).join("; ")}</div>
            )}
            {err!.newly_unscheduled && err!.newly_unscheduled.length > 0 && (
              <div className="rounded-md bg-rose-50 p-3 text-xs text-rose-800"><b>No safe slot today for:</b> {err!.newly_unscheduled.map((u) => `${u.job} (${u.reason})`).join("; ")}.
                Approving leaves this work visible as needing a slot (it is not deleted).</div>
            )}
            {err!.valid_until_label && <p className="text-xs text-slate-500">Approve before {err!.valid_until_label}.</p>}
          </div>
        )}
        {stale && !done && (
          <div className="space-y-2">
            <div className="rounded-md bg-amber-50 p-3 text-amber-900"><b>Not published.</b> {err!.published_by
              ? `Schedule v${err!.published_by.version} was published by ${err!.published_by.actor}${err!.published_by.at ? ` at ${err!.published_by.at}` : ""}.`
              : err!.message}
              {err!.new_facts && err!.new_facts.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{err!.new_facts.slice(0, 4).map((r, i) => <li key={i}>{r}</li>)}</ul>}</div>
            {otherPublished && <CaseStatus ids={ids} />}
            {repl && <>
              <div className="text-xs font-semibold text-slate-700">The updated recommendation: {repl.summary_line}</div>
              <VisitList visits={repl.visits} max={8} />
              {!repl.valid && <div className="rounded-md bg-rose-50 p-2 text-xs text-rose-800">The updated plan does not pass every rule; open it on the board to fix it.</div>}
            </>}
            {!repl && !otherPublished && <p className="text-xs text-slate-600">An updated recommendation is being prepared from the new facts.</p>}
          </div>
        )}
        {err && !revised && !stale && <div className="flex items-start gap-2 rounded-md bg-rose-50 p-2 text-xs text-rose-800"><XCircle className="mt-0.5 h-4 w-4 shrink-0" />{err.message ?? "Publish failed"}{err.violations && `: ${err.violations.map((v) => v.message).join("; ")}`}</div>}
        {(!stale || (repl && !otherPublished)) && !done && <Field label="Reason (saved in version history)"><Textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Walk-in fitted with Tom" /></Field>}
      </div>
    </Modal>
  );
}

interface ApprovalArgs { planId: number; baseVersion: number; plan?: PlanSummary; defaultReason?: string; onDone: () => void; onSwitch?: (id: number) => void }
const approvalListeners = new Set<(a: ApprovalArgs | null) => void>();
export function openApproval(a: ApprovalArgs) { approvalListeners.forEach((l) => l(a)); }

/** One approval dialog per page, independent of the card that opened it. */
export function ApprovalHost() {
  const [a, setA] = useState<ApprovalArgs | null>(null);
  useEffect(() => { const l = (x: ApprovalArgs | null) => setA(x); approvalListeners.add(l); return () => { approvalListeners.delete(l); }; }, []);
  if (!a) return null;
  return <PublishDialog open onClose={() => setA(null)} planId={a.planId} baseVersion={a.baseVersion} plan={a.plan} defaultReason={a.defaultReason}
    onDone={a.onDone} onSwitch={a.onSwitch ? (id) => { setA(null); a.onSwitch!(id); } : undefined} />;
}
