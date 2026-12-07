"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { CandidateCard, DisruptionCard, splitOptions } from "@/components/PlanViews";
import { Button, Card, Confirm, Empty, Loading, PageHeader, Tabs } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { useServiceDate, withDate } from "@/lib/serviceDate";
import type { Disruption, PlanSummary } from "@/lib/types";

type Act = { d: Disruption; kind: "escalate" | "resolve" | "handoff" | "release" };

export default function Recovery() {
  const router = useRouter();
  const sd = useServiceDate();
  const [tab, setTab] = useState<"open" | "history">("open");
  const [focus, setFocus] = useState<number | null>(null);
  useEffect(() => { const c = new URLSearchParams(window.location.search).get("case"); if (c) setFocus(Number(c)); }, []);
  const ds = useApi<Disruption[]>(withDate(`/manager/disruptions?status=${tab}`, sd), ["disruption.", "plan.", "schedule.", "vehicle.", "part."]);
  const plans = useApi<PlanSummary[]>(withDate("/manager/plans", sd), ["plan.", "schedule.", "disruption."]);
  const [act, setAct] = useState<Act | null>(null);
  const { busy, run } = useAction();
  const allPlans = plans.data || [];
  const ready = allPlans.filter((p) => p.status === "ready" && (!focus || p.disruption_ids.includes(focus)));
  const retired = allPlans.filter((p) => p.status === "stale");
  const drafts = allPlans.filter((p) => p.status === "draft");
  const { shown, hidden } = splitOptions(ready);
  const open = (id: number) => router.push(withDate(`/manager/board?plan=${id}`, sd));
  const reload = () => { ds.reload(); plans.reload(); };
  const caseActions = (d: Disruption) => {
    if (tab !== "open") return null;
    const ro = d.visit?.ro_id;
    const esc = d.entity?.escalate as string[] | undefined;
    return <>
      {d.status === "plans_ready" && <Button size="sm" onClick={() => setFocus(d.id)}>Show its recommendation</Button>}
      {d.family === "no_show" && ro && <Button size="sm" onClick={() => router.push(withDate(`/manager/appointments?ro=${ro}`, sd))}>Confirm arrival or absence</Button>}
      {d.family === "checkin_mismatch" && ro && <Button size="sm" onClick={() => router.push(withDate(`/manager/appointments?ro=${ro}`, sd))}>Verify check-in</Button>}
      {d.family === "parts_overdue" && <Button size="sm" variant="secondary" onClick={() => router.push(withDate("/manager/parts", sd))}>Open parts task</Button>}
      {esc && esc.length > 0 && d.family === "tech_absence" && <Button size="sm" onClick={() => setAct({ d, kind: "handoff" })}>Decide handoff</Button>}
      {d.visit?.bay_hold && <Button size="sm" variant="secondary" onClick={() => setAct({ d, kind: "release" })}>Vehicle can leave the bay</Button>}
      {ro && <Button size="sm" variant="ghost" onClick={() => router.push(withDate(`/manager/appointments?ro=${ro}`, sd))}>Open visit</Button>}
      <Button size="sm" variant="ghost" onClick={() => setAct({ d, kind: "resolve" })}>Keep current schedule</Button>
      {d.status !== "needs_intervention" && <Button size="sm" variant="ghost" onClick={() => setAct({ d, kind: "escalate" })}>Escalate</Button>}
    </>;
  };
  const submit = async (reason: string) => {
    const a = act!;
    if (a.kind === "handoff") {
      const jobs = ((a.d.entity?.handoff_job_ids as number[]) || []);
      for (const j of jobs) await api(`/manager/jobs/${j}/handoff`, { body: { authorize: true, note: reason } });
    } else if (a.kind === "release") {
      await api(`/manager/ros/${a.d.visit!.ro_id}/release-bay`, { body: { note: reason } });
    } else {
      await api(`/manager/disruptions/${a.d.id}/${a.kind}`, { body: { reason } });
    }
  };
  return (
    <div className="space-y-4">
      <PageHeader title="Recovery" sub="Every case ends with a recommendation, a reason to keep the current schedule, or a named owner and next action. Nothing changes until a manager approves."
        actions={<Button variant="secondary" onClick={() => router.push(withDate("/manager/board", sd))}>Open board</Button>} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Cases" actions={<Tabs value={tab} onChange={setTab} tabs={[{ value: "open", label: "Open" }, { value: "history", label: "History" }]} />}>
          {!ds.data ? <Loading /> : ds.data.length === 0 ? <Empty title={tab === "open" ? "No open cases" : "No closed cases for this date"} /> : (
            <div className="space-y-2">
              {ds.data.map((d) => <div key={d.id} className={focus === d.id ? "rounded-lg ring-2 ring-brand-400" : ""}><DisruptionCard d={d} actions={caseActions(d)} /></div>)}
            </div>
          )}
        </Card>
        <Card title={focus ? "Recommendation for the selected case" : "Recommendations awaiting approval"} actions={focus ? <Button size="sm" variant="ghost" onClick={() => setFocus(null)}>Show all</Button> : null}>
          {!plans.data ? <Loading /> : (
            <div className="space-y-3">
              {ready.length === 0 && <Empty title="No recommendation waiting" body="Options appear automatically a few seconds after a case that affects the schedule." />}
              {shown.map((p, i) => <CandidateCard key={p.id} p={p} disruptions={ds.data || []} previewing={false} equivalent={i === 0 ? hidden.length : 0} onSwitch={open}
                onPreview={() => open(p.id)} onEdit={async () => { const r = await api<{ id: number }>("/manager/drafts", { body: { from_proposal_id: p.id } }); open(r.id); }} onPublished={reload} />)}
              {drafts.map((p) => <CandidateCard key={p.id} p={p} previewing={false} onSwitch={open} onPreview={() => open(p.id)} onEdit={() => open(p.id)} onPublished={reload} />)}
              {retired.slice(0, 3).map((p) => <CandidateCard key={p.id} p={p} previewing={false} onSwitch={open} onPreview={() => open(p.id)} onEdit={() => open(p.id)} onPublished={reload} />)}
            </div>
          )}
        </Card>
      </div>
      <Confirm open={!!act} busy={busy} onClose={() => setAct(null)}
        title={act?.kind === "escalate" ? "Escalate to an owner" : act?.kind === "handoff" ? "Authorise a qualified technician to continue" : act?.kind === "release" ? "Release the bay" : "Keep the current schedule"}
        requireReason={act?.kind === "release" ? "Where is the vehicle now?" : act?.kind === "handoff" ? "Handoff note (what is done, what is left)" : "Reason"}
        onConfirm={async (reason) => { await run(() => submit(reason), "Recorded"); setAct(null); reload(); }} />
    </div>
  );
}
