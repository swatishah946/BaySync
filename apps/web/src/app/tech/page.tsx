"use client";
import Link from "next/link";
import { JobCard, type Card as JC } from "@/components/TechJob";
import { TechLeave } from "@/components/TechLeave";
import { Badge, Card, Empty, ErrorBox, Loading } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import type { Day } from "@/lib/types";


export default function MyDay() {
  const d = useApi<Day>("/tech/day", ["schedule.", "job.", "part.", "vehicle.", "technician.", "notification.", "quote."]);
  if (d.error && !d.data) return <ErrorBox error={d.error} retry={d.reload} />;
  if (!d.data) return <Loading />;
  const x = d.data;
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <div className="rounded-2xl bg-brand-600 p-4 text-white">
        <div className="text-sm opacity-80">Good day, {x.technician.name.split(" ")[0]} · {x.now_label}</div>
        <div className="mt-1 text-xl font-semibold">{x.current ? `On ${x.current.code}` : x.queue.length ? `${x.queue.length} job(s) in your queue` : "No more jobs today"}</div>
        <div className="mt-2 flex flex-wrap gap-2 text-xs"><Badge tone="teal">Shift {x.technician.shift_label}</Badge>{x.technician.break_label && <Badge tone="teal">Break {x.technician.break_label}</Badge>}<Badge tone="teal">Workload {x.workload.pct}%</Badge><Badge tone="teal">Schedule v{x.version}</Badge></div>
        {x.availability.filter((a) => a.active_now).map((a, i) => <div key={i} className="mt-2 rounded bg-white/15 px-2 py-1 text-xs">Unavailable now: {a.kind.replace("_", " ")} {a.label}</div>)}
      </div>
      <Link href="/tech/jobs" className="inline-block rounded-lg border bg-white px-4 py-2 text-sm font-semibold text-brand-700">Open my schedule calendar</Link>
      <TechLeave />
      {x.current ? <JobCard c={x.current} current onChanged={d.reload} /> : <Card><Empty title="No active job" body="Start the next job in your queue when it shows Ready." /></Card>}
      <div>
        <h2 className="mb-2 text-sm font-semibold text-slate-700">Up next</h2>
        <div className="space-y-3">{x.queue.length === 0 ? <Empty title="Nothing else assigned" /> : x.queue.slice(0, 3).map((c) => <JobCard key={c.id} c={c} onChanged={d.reload} />)}</div>
        {x.queue.length > 3 && <Link href="/tech/jobs" className="mt-2 block text-sm text-brand-700">View all {x.queue.length} jobs →</Link>}
      </div>
    </div>
  );
}
