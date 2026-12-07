"use client";
import { useState } from "react";
import { DiffTable } from "@/components/PlanViews";
import { Badge, Button, Card, Loading, PageHeader, Tabs, cx } from "@/components/ui";
import { api, fmtMin } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { DiffRow, PlanDetail } from "@/lib/types";
import { useRouter } from "next/navigation";

interface Sim {
  policy: string; jobs_total: number; jobs_completed: number; jobs_not_completed: string[]; completed_work_minutes: number;
  idle_technician_minutes: number; technician_utilisation_pct: number; bay_utilisation_pct: number; pickups_on_time: number;
  pickups_total: number; mean_pickup_delay_min: number; max_pickup_delay_min: number; moved_jobs: number; deferred_jobs: number;
  added_sourcing_cost_paise: number; replans: { t: string; trigger: string; decision: string; moved?: number }[];
  per_ro: { ro: string; promise: string; completed: string; delay_min: number }[]; timeline: { tech: string; job: string; start: number; end: number; start_label: string; end_label: string }[];
}
interface Compare { label: string; horizon: string; seed: number; disruptions: { time: string; event: string }[]; approval_policy: string; static: Sim; recovery: Sim; reclaimed_capacity_minutes: number; definitions: Record<string, string> }
interface Versions { head: number; versions: { version: number; is_head: boolean; actor: string; reason: string; at: string; changes: number; diff: DiffRow[]; triggering: { family: string; reason: string }[]; restored_from_version: number | null }[] }
interface AuditRow { id: string; seq: number | null; type: string; actor: string; entity: string | null; at: string; payload: Record<string, unknown> }

export default function Impact() {
  const [tab, setTab] = useState<"impact" | "history" | "audit">("impact");
  return (
    <div className="space-y-4">
      <PageHeader title="Impact & History" actions={<Tabs value={tab} onChange={setTab} tabs={[{ value: "impact", label: "Measured impact" }, { value: "history", label: "Version history & undo" }, { value: "audit", label: "Audit log" }]} />} />
      {tab === "impact" ? <ImpactView /> : tab === "history" ? <History /> : <Audit />}
    </div>
  );
}

function ImpactView() {
  const [seed, setSeed] = useState(7);
  const sim = useApi<Compare>(`/manager/impact?seed=${seed}`, []);
  if (!sim.data) return <Loading label="Running static vs recovery simulation (real planner, identical inputs)…" />;
  const s = sim.data.static, r = sim.data.recovery;
  const rows: [string, keyof Sim, boolean][] = [
    ["Jobs completed by 06:00 PM", "jobs_completed", true], ["On-time pickups", "pickups_on_time", true], ["Mean pickup delay (min)", "mean_pickup_delay_min", false],
    ["Max pickup delay (min)", "max_pickup_delay_min", false], ["Idle technician minutes", "idle_technician_minutes", false], ["Technician utilisation %", "technician_utilisation_pct", true],
    ["Bay utilisation %", "bay_utilisation_pct", true], ["Moved jobs", "moved_jobs", false], ["Deferred jobs", "deferred_jobs", false],
  ];
  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-violet-200 bg-violet-50 p-3 text-sm text-violet-900">
        <b>{sim.data.label}.</b> {sim.data.horizon}. Seed {sim.data.seed}. Both policies use the same workload, disruption sequence, resources and sampled durations. {sim.data.approval_policy}. Numbers are computed on request — nothing is hardcoded.
        <span className="ml-2">Seed: {[7, 11, 23].map((x) => <button key={x} onClick={() => setSeed(x)} className={cx("ml-1 rounded px-1.5", seed === x ? "bg-violet-600 text-white" : "bg-white")}>{x}</button>)}</span>
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Static vs recovery-enabled" className="lg:col-span-2">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Metric</th><th>Static</th><th>Recovery</th><th className="w-1/3"></th></tr></thead>
            <tbody>
              {rows.map(([label, k, higherBetter]) => {
                const a = Number(s[k]), b = Number(r[k]);
                const max = Math.max(a, b, 1);
                const better = higherBetter ? b > a : b < a;
                return (
                  <tr key={k} className="border-t">
                    <td className="py-1.5">{label}</td><td>{k === "pickups_on_time" ? `${a}/${s.pickups_total}` : a}</td>
                    <td className={cx("font-semibold", better ? "text-brand-700" : b === a ? "" : "text-rose-600")}>{k === "pickups_on_time" ? `${b}/${r.pickups_total}` : b}</td>
                    <td><div className="space-y-0.5"><div className="h-1.5 rounded bg-slate-300" style={{ width: `${(a / max) * 100}%` }} /><div className="h-1.5 rounded bg-brand-500" style={{ width: `${(b / max) * 100}%` }} /></div></td>
                  </tr>
                );
              })}
              <tr className="border-t"><td className="py-1.5">Reclaimed capacity (work-min)</td><td colSpan={3} className="font-semibold">{sim.data.reclaimed_capacity_minutes}</td></tr>
            </tbody>
          </table>
          <p className="mt-2 text-[11px] text-slate-500">Grey = static baseline, teal = recovery. Static respects real absences and hard constraints but waits/defers instead of resequencing.</p>
        </Card>
        <Card title="Disruption script">
          <ul className="space-y-1 text-xs">{sim.data.disruptions.map((d, i) => <li key={i}><b>{d.time}</b> {d.event}</li>)}</ul>
          <div className="mt-3 text-xs font-semibold">Recovery decisions</div>
          <ul className="mt-1 space-y-1 text-[11px] text-slate-600">{r.replans.map((x, i) => <li key={i}><b>{x.t}</b> {x.trigger} → {x.decision}{x.moved != null ? ` (${x.moved} moved)` : ""}</li>)}</ul>
        </Card>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        {[s, r].map((p) => (
          <Card key={p.policy} title={`Executed timeline – ${p.policy}`}><MiniTimeline sim={p} /></Card>
        ))}
      </div>
      <Card title="Per repair order">
        <table className="w-full text-xs"><thead><tr className="text-left text-slate-500"><th>RO</th><th>Promise</th><th>Static completed</th><th>Delay</th><th>Recovery completed</th><th>Delay</th></tr></thead>
          <tbody>{s.per_ro.map((x) => { const y = r.per_ro.find((z) => z.ro === x.ro)!; return <tr key={x.ro} className="border-t"><td className="py-1">{x.ro}</td><td>{x.promise}</td><td>{x.completed}</td><td className={x.delay_min ? "text-rose-600" : ""}>{x.delay_min}</td><td>{y?.completed}</td><td className={y?.delay_min ? "text-rose-600" : "text-brand-700"}>{y?.delay_min}</td></tr>; })}</tbody></table>
      </Card>
      <Card title="Metric definitions"><dl className="grid gap-1 text-xs md:grid-cols-2">{Object.entries(sim.data.definitions).map(([k, v]) => <div key={k}><dt className="font-medium">{k}</dt><dd className="text-slate-600">{v}</dd></div>)}</dl></Card>
    </div>
  );
}

function MiniTimeline({ sim }: { sim: Sim }) {
  const techs = Array.from(new Set(sim.timeline.map((t) => t.tech)));
  const s0 = 540, s1 = 1080, ppm = 0.9;
  return (
    <div className="overflow-x-auto">
      <div style={{ width: 70 + (s1 - s0) * ppm }}>
        <div className="relative ml-[70px] h-4 text-[9px] text-slate-400">{[540, 600, 660, 720, 780, 840, 900, 960, 1020, 1080].map((m) => <span key={m} className="absolute" style={{ left: (m - s0) * ppm }}>{fmtMin(m).replace(":00", "")}</span>)}</div>
        {techs.map((t) => (
          <div key={t} className="flex h-7 items-center border-t">
            <div className="w-[70px] text-xs font-medium">{t}</div>
            <div className="relative h-5" style={{ width: (s1 - s0) * ppm }}>
              {sim.timeline.filter((x) => x.tech === t).map((x, i) => (
                <div key={i} title={`${x.job} ${x.start_label}–${x.end_label}`} className="absolute top-0 h-5 overflow-hidden rounded border-l-2 border-brand-600 bg-brand-100 px-0.5 text-[9px]" style={{ left: (x.start - s0) * ppm, width: Math.max(2, (x.end - x.start) * ppm) }}>{x.job}</div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function History() {
  const router = useRouter();
  const v = useApi<Versions>("/manager/versions", ["schedule."]);
  const { busy, run } = useAction();
  const restore = async (ver: number) => {
    const r = await run(() => api<PlanDetail>(`/manager/versions/${ver}/restore`, { method: "POST" }));
    if (!r) return;
    const alt = (r.metrics as Record<string, unknown>)["suggested_feasible_draft_id"] as number | undefined;
    if (r.validation.length) {
      alert(`Restoring v${ver} as-is is not safe with current facts:\n- ${r.validation.map((x) => x.message).join("\n- ")}${alt ? `\n\nA feasible restorative draft #${alt} was prepared instead.` : ""}`);
      router.push(`/manager/board?plan=${alt ?? r.id}`);
    } else router.push(`/manager/board?plan=${r.id}`);
  };
  if (!v.data) return <Loading />;
  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-600">Immutable schedule versions. Undo creates a new restoring draft validated against current facts; it never rewrites history or undoes completed work, parts receipts or customer consent.</p>
      {v.data.versions.map((x) => (
        <Card key={x.version} title={<span className="flex items-center gap-2">v{x.version}{x.is_head && <Badge tone="teal">current</Badge>}{x.restored_from_version && <Badge>restores v{x.restored_from_version}</Badge>}</span>}
          actions={!x.is_head && <Button size="sm" variant="secondary" busy={busy} onClick={() => restore(x.version)}>Restore as draft</Button>}>
          <div className="text-sm"><b>{x.actor}</b> · {x.at} · {x.changes} change(s)</div>
          <div className="text-sm text-slate-700">Reason: {x.reason}</div>
          {x.triggering.length > 0 && <div className="mt-1 text-xs text-slate-500">Triggered by: {x.triggering.map((t) => `${t.family}: ${t.reason}`).join(" | ")}</div>}
          {x.diff.length > 0 && <details className="mt-2"><summary className="cursor-pointer text-xs font-medium">Diff vs previous version</summary><DiffTable diff={x.diff} /></details>}
        </Card>
      ))}
    </div>
  );
}

function Audit() {
  const a = useApi<AuditRow[]>("/manager/audit?limit=200", ["*"]);
  if (!a.data) return <Loading />;
  return (
    <Card title="Audit / event log (latest 200)">
      <div className="max-h-[70vh] overflow-y-auto">
        <table className="w-full text-xs"><thead className="sticky top-0 bg-white"><tr className="text-left text-slate-500"><th>Time</th><th>Seq</th><th>Event</th><th>Actor</th><th>Entity</th><th>Payload</th></tr></thead>
          <tbody>{a.data.map((e) => <tr key={e.id} className="border-t align-top"><td className="whitespace-nowrap py-1 pr-2">{e.at}</td><td>{e.seq ?? "pending"}</td><td className="font-medium">{e.type}</td><td>{e.actor}</td><td>{e.entity}</td><td className="max-w-md truncate text-slate-500" title={JSON.stringify(e.payload)}>{JSON.stringify(e.payload)}</td></tr>)}</tbody></table>
      </div>
    </Card>
  );
}
