"use client";
import { useState } from "react";
import { JobCard } from "@/components/TechJob";
import { Badge, Card, Empty, ErrorBox, Loading, Tabs } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { useServiceDate, withDate, dateLabel } from "@/lib/serviceDate";
import type { Day } from "@/lib/types";

export default function Jobs() {
  const date = useServiceDate();
  return <Schedule key={date ?? "today"} date={date} />;
}

function Schedule({ date }: { date: string | null }) {
  const d = useApi<Day>(withDate("/tech/day", date), ["schedule.", "job.", "part.", "vehicle.", "technician."]);
  const [tab, setTab] = useState<"timeline" | "done">("timeline");
  if (d.error) return <ErrorBox error={d.error} retry={d.reload} />;
  if (!d.data) return <Loading />;
  const x = d.data;
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <Tabs value={tab} onChange={setTab} tabs={[{ value: "timeline", label: `My timeline (${x.queue.length + (x.current ? 1 : 0)})` }, { value: "done", label: `Completed (${x.completed.length})` }]} />
      {tab === "timeline" ? (
        <>
          <Card title={`Published schedule · ${dateLabel(x.date)}`}>
            {!x.current && x.queue.length === 0 && <Empty title="No upcoming assignments on this date" />}
            <ol className="relative space-y-3 border-l-2 border-brand-200 pl-4">
              {[...(x.current ? [x.current] : []), ...x.queue].map((c) => (
                <li key={c.id} className="text-sm"><span className="absolute -left-[7px] mt-1.5 h-3 w-3 rounded-full bg-brand-500" />
                  <div className="font-medium">{c.start_label ?? "—"}–{c.end_label ?? ""} · {c.code} <span className="text-slate-500">{c.vehicle} · bay {c.bay ?? "—"}</span> {c.status === "active" && <Badge tone="blue">now</Badge>}{c.blockers.length > 0 && c.status !== "active" && <Badge tone="rose">blocked</Badge>}</div>
                  <div className="text-xs text-slate-500">{c.name}</div></li>
              ))}
            </ol>
          </Card>
          {x.is_today && <div className="space-y-3">{[...(x.current ? [x.current] : []), ...x.queue].map((c) => <JobCard key={c.id} c={c} current={c.status === "active"} onChanged={d.reload} />)}</div>}
        </>
      ) : x.completed.length === 0 ? <Empty title="No completed jobs on this date" /> : (
        <div className="space-y-2">{x.completed.map((c) => <Card key={c.id}><div className="text-sm"><b>{c.code}</b> {c.vehicle} · {c.name}<div className="text-xs text-slate-500">Actual {c.actual_start}–{c.actual_end} · planned {c.start_label ?? "—"}–{c.end_label ?? ""}</div></div></Card>)}</div>
      )}
    </div>
  );
}
