"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Briefing, Metrics } from "@/components/Briefing";
import { DisruptionCard } from "@/components/PlanViews";
import { Badge, Button, Card, Empty, ErrorBox, Loading, PageHeader, Stat, cx } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { useServiceDate, withDate } from "@/lib/serviceDate";
import type { Disruption } from "@/lib/types";

interface Overview {
  date: string; now_label: string; version: number;
  counts: Record<string, number>;
  workload: { tech: string; load_pct: number; availability: string; current_job: string | null; remaining_allocated: number; remaining_capacity: number }[];
  alerts: Disruption[]; pickups_at_risk: { ro: string; promised_label: string; predicted_label: string; delay: number }[];
}

export default function OverviewPage() {
  return <Suspense fallback={<Loading />}><Overview /></Suspense>;
}

function Overview() {
  const sd = useServiceDate();
  const router = useRouter();
  const sp = useSearchParams();
  const leaveId = sp.get("leave") ? Number(sp.get("leave")) : null;
  const bDate = sp.get("date") || sd;
  const ov = useApi<Overview>(withDate("/manager/overview", sd), ["*"]);
  if (ov.error && !ov.data) return <ErrorBox error={ov.error} retry={ov.reload} />;
  if (!ov.data) return <Loading />;
  const c = ov.data.counts;
  const L = (p: string) => withDate(p, sd);
  const decisions = ov.data.alerts.filter((d) => ["plans_ready", "needs_intervention", "awaiting_decision"].includes(d.status));
  const other = ov.data.alerts.filter((d) => !decisions.includes(d));
  const openCase = (d: Disruption) => router.push(L(d.status === "plans_ready" ? `/manager/recovery?case=${d.id}` : `/manager/appointments?ro=${d.visit?.ro_id ?? ""}`));

  return (
    <div className="space-y-4">
      <PageHeader title="Workshop overview" sub={`Published schedule v${ov.data.version} · server time ${ov.data.now_label}`}
        actions={<Link href={L("/manager/board")}><Button size="sm">Open live workshop</Button></Link>} />
      <Card title={`Recovery cases (${decisions.length})`} actions={<Link href={L("/manager/recovery")} className="text-xs text-brand-700 hover:underline">All cases</Link>}>
        {decisions.length === 0 ? <Empty title="Nothing needs a decision" body="New cases appear here automatically when a technician, the parts counter, a customer or a monitor reports something." /> :
          <div className="grid gap-2 md:grid-cols-2">{decisions.map((d) => <DisruptionCard key={d.id} d={d} compact onOpen={() => openCase(d)} />)}</div>}
        {other.length > 0 && <div className="mt-3 text-xs text-slate-500">{other.length} other open case(s) are being checked: {other.map((d) => d.title).join("; ")}</div>}
      </Card>
      <Briefing date={bDate} leaveFromUrl={leaveId} />
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Recommendations ready" value={c.recommendations_ready} tone={c.recommendations_ready ? "teal" : "slate"} href={L("/manager/recovery")} />
        <Stat label="Need intervention" value={c.needs_intervention} tone={c.needs_intervention ? "rose" : "slate"} href={L("/manager/recovery")} />
        <Stat label="Parts tasks (counter)" value={c.parts_tasks} tone={c.parts_tasks ? "amber" : "slate"} href={L("/manager/parts")} />
        <Stat label="Pickups at risk" value={c.pickups_at_risk} tone={c.pickups_at_risk ? "rose" : "slate"} href={L("/manager/board")} />
        <Stat label="Appointments" value={c.appointments_today} href={L("/manager/appointments")} />
        <Stat label="Vehicles arrived" value={c.arrived_vehicles} href={L("/manager/appointments")} />
        <Stat label="Jobs in progress" value={c.in_progress_jobs} tone="teal" href={L("/manager/board")} />
        <Stat label="Unassigned services" value={c.unassigned_jobs} tone={c.unassigned_jobs ? "amber" : "slate"} href={L("/manager/board")} />
        <Stat label="Blocked / paused" value={c.blocked_jobs} tone={c.blocked_jobs ? "rose" : "slate"} href={L("/manager/board")} />
        <Stat label="Waiting on another job" value={c.dependency_waits} href={L("/manager/board")} />
        <Stat label="Bays held by a vehicle" value={c.held_bays} tone={c.held_bays ? "amber" : "slate"} href={L("/manager/team")} />
        <Stat label="Ready for pickup" value={c.ready_for_pickup} href={L("/manager/billing")} />
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Technician workload (remaining minutes / remaining shift)" className="lg:col-span-1">
          <ul className="space-y-2.5">
            {ov.data.workload.map((w) => (
              <li key={w.tech} className="text-sm">
                <div className="flex items-center justify-between"><span className="font-medium">{w.tech}</span><span className="text-xs text-slate-500">{w.availability}{w.current_job ? ` · ${w.current_job}` : ""}</span></div>
                <div className="mt-1 h-2 rounded bg-slate-100"><div className={cx("h-2 rounded", w.load_pct >= 90 ? "bg-rose-500" : w.load_pct >= 70 ? "bg-amber-500" : "bg-brand-500")} style={{ width: `${Math.min(100, w.load_pct)}%` }} /></div>
                <div className="text-[11px] text-slate-500">{w.remaining_allocated} of {w.remaining_capacity} available min booked ({w.load_pct}%)</div>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Pickups at risk if nothing changes" className="lg:col-span-2">
          {ov.data.pickups_at_risk.length === 0 ? <Empty title="Every published pickup estimate holds" /> :
            ov.data.pickups_at_risk.map((p) => <div key={p.ro} className="text-sm">{p.ro}: promised {p.promised_label}, projected {p.predicted_label} <Badge tone="rose">+{p.delay} min</Badge></div>)}
        </Card>
      </div>
      <Metrics date={sd} />
    </div>
  );
}
