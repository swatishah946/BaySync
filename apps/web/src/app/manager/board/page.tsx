"use client";
import { Columns2, Eye, Lock, Minus, PanelRightClose, PanelRightOpen, Plus, RefreshCw, Search, Sparkles, Unlock, Wand2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useMemo, useState } from "react";
import { OfferPanel } from "@/components/OfferPanel";
import { Gantt } from "@/components/Gantt";
import { CandidateCard, DiffTable, DisruptionCard, Metrics, PublishDialog, VisitList, splitOptions } from "@/components/PlanViews";
import { Badge, Button, Card, Confirm, Drawer, Empty, ErrorBox, Field, Input, Loading, Modal, Select, StatusBadge, Tabs, Textarea, cx } from "@/components/ui";
import { api, fmtMin } from "@/lib/api";
import { toast, useAction, useApi, useRealtimeStatus } from "@/lib/hooks";
import { useServiceDate, withDate } from "@/lib/serviceDate";
import type { Block, Board, PlanDetail, PlanSummary } from "@/lib/types";

const TOPICS = ["schedule.", "plan.", "disruption.", "job.", "part.", "technician.", "vehicle.", "appointment.", "ro.", "quote.", "resource."];

function BoardInner({ sd }: { sd: string | null }) {
  const router = useRouter();
  const sp = useSearchParams();
  const planId = sp.get("plan") ? Number(sp.get("plan")) : null;
  const [view, setView] = useState<"tech" | "bay">("tech");
  const [ppm, setPpm] = useState(2);
  const [statusFilter, setStatusFilter] = useState("all");
  const [q, setQ] = useState("");
  const [panel, setPanel] = useState(true);
  const [compare, setCompare] = useState(true);
  const [selected, setSelected] = useState<Block | null>(null);
  const [dispatchJob, setDispatchJob] = useState<Block | null>(null);
  const [replanOpen, setReplanOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const { busy, run } = useAction();
  const rt = useRealtimeStatus();

  const board = useApi<Board>(planId ? withDate(`/manager/board?proposal_id=${planId}`, sd) : withDate("/manager/board", sd), TOPICS);
  const published = useApi<Board>(planId ? withDate("/manager/board", sd) : null, TOPICS);
  const plan = useApi<PlanDetail>(planId ? `/manager/plans/${planId}` : null, ["plan.", "schedule."]);
  const plans = useApi<PlanSummary[]>(withDate("/manager/plans", sd), ["plan.", "schedule.", "disruption."]);

  const setPlan = useCallback((id: number | null) => router.replace(withDate(id ? `/manager/board?plan=${id}` : "/manager/board", sd)), [router, sd]);
  const editable = !!plan.data && plan.data.status === "draft";

  const filter = useCallback((b: Block) => {
    const s = b.status === "completed" ? "completed" : b.display_status;
    if (statusFilter === "at_risk" && !b.at_risk) return false;
    if (statusFilter !== "all" && statusFilter !== "at_risk" && s !== statusFilter) return false;
    if (q && !`${b.code} ${b.ro} ${b.vehicle} ${b.name} ${b.registration}`.toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }, [statusFilter, q]);

  const highlight = useMemo(() => new Set((plan.data?.diff || []).map((d) => d.job_id)), [plan.data]);
  const ghosts = useMemo(() => {
    if (!planId || !compare || !published.data) return undefined;
    return published.data.blocks.filter((b) => highlight.has(b.job_id) && b.start != null)
      .map((b) => ({ job_id: b.job_id, tech_id: b.tech_id!, bay_id: b.bay_id!, start: b.start!, end: b.end! }));
  }, [planId, compare, published.data, highlight]);

  const edit = async (op: Record<string, unknown>) => {
    if (!planId) return;
    const r = await run(() => api<PlanDetail>(`/manager/plans/${planId}/edit`, { body: { ...op, draft_revision: plan.data?.status === "draft" ? plan.data.draft_revision : undefined } }));
    if (!r) return;
    if (r.id !== planId) { toast(`Candidate copied into editable draft #${r.id}`, "info"); setPlan(r.id); }
    else { plan.setData(r); board.reload(); }
    if (r.validation.length) toast(`Edit saved, but the draft is invalid:\n${r.validation.slice(0, 3).map((v) => v.message).join("\n")}`, "warning");
  };

  const onMove = (jobId: number, resourceId: number, start: number) => {
    const b = board.data?.blocks.find((x) => x.job_id === jobId);
    if (!b) return;
    void edit({ op: "move", job_id: jobId, tech_id: view === "tech" ? resourceId : b.tech_id, bay_id: view === "bay" ? resourceId : b.bay_id, start });
  };
  const newDraft = async (from?: number) => {
    const r = await run(() => api<PlanDetail>("/manager/drafts", { body: { date: board.data?.date ?? sd, from_proposal_id: from } }));
    if (r) setPlan(r.id);
  };

  if (board.error && !board.data) return <ErrorBox error={board.error} retry={board.reload} />;
  if (!board.data) return <Loading label="Loading live workshop…" />;
  const B = board.data;
  const ready = (plans.data || []).filter((p) => p.status === "ready");
  const staleCards = (plans.data || []).filter((p) => p.status === "stale");
  const { shown: options, hidden: equivalentOptions } = splitOptions(ready);
  const drafts = (plans.data || []).filter((p) => p.status === "draft");

  return (
    <div className="space-y-3">
      {/* toolbar */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="mr-2">
          <div className="text-lg font-semibold text-slate-900">Live workshop · {new Date(B.date + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short" })}</div>
          <div className="text-xs text-slate-500">Published v{B.version} · now {B.now_label} · {planId ? <>showing <b>{plan.data?.kind === "candidate" ? "proposed" : "draft"}</b> plan #{planId}</> : "showing published schedule"}</div>
        </div>
        <Tabs value={planId ? (editable ? "draft" : "proposed") : "published"} onChange={(v) => { if (v === "published") setPlan(null); else if (v === "draft") { if (plan.data?.status === "ready") newDraft(plan.data.id); else if (drafts[0]) setPlan(drafts[0].id); else newDraft(); } else if (ready[0]) setPlan(ready[0].id); else toast("No proposed plans right now", "info"); }}
          tabs={[{ value: "published", label: "Published" }, { value: "proposed", label: `Proposed${ready.length ? ` (${ready.length})` : ""}` }, { value: "draft", label: `Manual draft${drafts.length ? ` (${drafts.length})` : ""}` }]} />
        <Tabs value={view} onChange={setView} tabs={[{ value: "tech", label: "Technicians" }, { value: "bay", label: "Bays" }]} />
        <div className="flex items-center rounded-lg border bg-white">
          <button className="p-2 text-slate-600 hover:bg-slate-50" onClick={() => setPpm(Math.max(1, ppm - 0.5))} aria-label="Zoom out"><Minus className="h-4 w-4" /></button>
          <span className="px-1 text-xs text-slate-500">{Math.round(ppm * 60)}px/h</span>
          <button className="p-2 text-slate-600 hover:bg-slate-50" onClick={() => setPpm(Math.min(5, ppm + 0.5))} aria-label="Zoom in"><Plus className="h-4 w-4" /></button>
        </div>
        <div className="w-36"><Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} aria-label="Status filter">
          {["all", "scheduled", "ready", "active", "paused", "blocked", "completed", "at_risk"].map((s) => <option key={s} value={s}>{s === "all" ? "All statuses" : s.replace("_", " ")}</option>)}
        </Select></div>
        <div className="relative w-48"><Search className="absolute left-2 top-2.5 h-4 w-4 text-slate-400" /><Input className="pl-8" placeholder="RO, job, vehicle…" value={q} onChange={(e) => setQ(e.target.value)} /></div>
        <div className="ml-auto flex gap-2">
          <Button variant="secondary" size="sm" onClick={() => newDraft(plan.data?.status === "ready" ? plan.data.id : undefined)}>New draft</Button>
          <Button variant="secondary" size="sm" onClick={() => setReplanOpen(true)}><RefreshCw className="h-3.5 w-3.5" />Manual replan</Button>
          <Button variant="ghost" size="sm" onClick={() => setPanel(!panel)} aria-label="Toggle recovery panel">{panel ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}</Button>
        </div>
      </div>

      {/* alerts on board */}
      {B.disruptions.length > 0 && (
        <div className="flex gap-2 overflow-x-auto pb-1">
          {B.disruptions.map((d) => (
            <button key={d.id} onClick={() => router.push(withDate(d.status === "plans_ready" ? `/manager/recovery?case=${d.id}` : d.visit ? `/manager/appointments?ro=${d.visit.ro_id}` : "/manager/recovery", sd))}
              className={cx("min-w-[260px] max-w-sm rounded-lg border px-3 py-2 text-left text-xs shadow-sm", d.status === "needs_intervention" ? "border-rose-300 bg-rose-50" : d.status === "plans_ready" ? "border-brand-300 bg-brand-50" : "border-slate-200 bg-white")}>
              <div className="flex items-center gap-1 font-semibold text-slate-800"><span className="truncate">{d.title}</span><Badge tone={d.status === "plans_ready" ? "teal" : d.status === "needs_intervention" ? "rose" : "blue"} className="ml-auto shrink-0">{d.status_label}</Badge></div>
              <div className="truncate text-slate-700">{d.family_label}: {d.reason}</div>
              {d.status === "needs_intervention" && d.next_action && <div className="truncate text-rose-800">{d.owner_label}: {d.next_action}</div>}
              <div className="text-[10px] text-slate-500">{d.created_at}</div>
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-col gap-3 xl:flex-row">
        <div className="min-w-0 flex-1 space-y-3">
          <Legend />
          <Gantt board={B} view={view} ppm={ppm} editable={editable} filter={filter} highlight={planId ? highlight : undefined} ghosts={ghosts}
            onSelect={setSelected} onMove={onMove} onResize={(id, m) => void edit({ op: "resize", job_id: id, minutes: m })} />
          {busy && <div className="text-xs text-slate-500">Saving and validating…</div>}
          <Card title={<>Unassigned work queue <Badge tone="amber">{B.unassigned.length}</Badge></>}>
            {B.unassigned.length === 0 ? <p className="text-sm text-slate-500">{B.blocks.length ? "All plannable work is assigned in this view." : "No work to assign on this service date."}</p> : (
              <div className="grid gap-2 md:grid-cols-2">
                {B.unassigned.map((b) => (
                  <div key={b.job_id} className="rounded-lg border p-3 text-sm">
                    <div className="flex items-center gap-2"><span className="font-semibold">{b.customer ? `${b.customer} · ` : ""}{b.vehicle}</span><span className="text-xs text-slate-400">{b.ro} · {b.code}</span><StatusBadge status={b.status === "paused" ? "paused" : "unscheduled"} atRisk={b.at_risk} /></div>
                    <div className="text-xs text-slate-600">{b.name} · {b.est_minutes} min · needs {b.skill} ≥{b.min_proficiency}{b.certification ? ` + ${b.certification}` : ""} · bay: {b.bay_capability}</div>
                    <div className="text-xs text-slate-500">{b.unassigned_reason}{b.vehicle_arrived ? "" : " · vehicle not yet arrived"} · pickup {b.promised_pickup}</div>
                    <div className="mt-2 flex gap-2"><Button size="sm" onClick={() => setDispatchJob(b)}><Wand2 className="h-3.5 w-3.5" />Suggest technician & slot</Button>
                      <Button size="sm" variant="secondary" onClick={() => setSelected(b)}>Details</Button></div>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        {panel && (
          <aside className="w-full shrink-0 space-y-3 xl:w-[430px]">
            {planId && plan.data && (
              <Card title={<span className="flex items-center gap-2">{editable ? "Editing draft" : "Proposed plan"} #{plan.data.id}<Badge tone={plan.data.validation.length ? "rose" : "green"}>{plan.data.validation.length ? `${plan.data.validation.length} violations` : "Guardian: valid"}</Badge></span>}
                actions={<Button size="sm" variant="ghost" onClick={() => setPlan(null)}>Close</Button>}>
                <div className="space-y-3">
                  <div className="text-xs text-slate-500">{plan.data.label} · {plan.data.engine} · base v{plan.data.base_version}{plan.data.base_version !== B.version && <span className="ml-1 font-medium text-rose-600">(published is now v{B.version}: stale)</span>}</div>
                  <div className="font-medium">{plan.data.summary_line}</div>
                  {editable && <details open>
                    <summary className="cursor-pointer text-sm font-semibold">Jobs in this draft ({B.blocks.length} scheduled · {B.unassigned.length} unassigned)</summary>
                    <ul className="mt-2 space-y-1 text-xs">{[...B.blocks, ...B.unassigned].map((job) => (
                      <li key={job.job_id}><b>{job.customer ? job.customer + " · " : ""}{job.vehicle}</b> · {job.name} · {job.start_label ? job.start_label + "–" + job.end_label : "Unassigned"}</li>
                    ))}</ul>
                  </details>}
                  <VisitList visits={plan.data.visits} max={plan.data.visits.length} />
                  <details><summary className="cursor-pointer text-xs">Schedule metrics</summary><Metrics p={plan.data} /></details>
                  {plan.data.validation.length > 0 && (
                    <ul className="space-y-1 rounded-md bg-rose-50 p-2 text-xs text-rose-800">{plan.data.validation.map((v, i) => <li key={i}><b>{v.rule}</b>: {v.message}</li>)}</ul>
                  )}
                  <div className="flex flex-wrap gap-1.5">
                    {!editable && <Button size="sm" variant="secondary" onClick={() => newDraft(plan.data!.id)}>Edit as draft</Button>}
                    {editable && <Button size="sm" variant="secondary" busy={busy} onClick={() => run(() => api(`/manager/plans/${planId}/validate`, { method: "POST" }).then(() => plan.reload()), "Validated against current facts")}>Validate</Button>}
                    {editable && <Button size="sm" variant="secondary" busy={busy} onClick={async () => { const r = await run(() => api<PlanSummary[]>(`/manager/plans/${planId}/reoptimize`, { method: "POST" }), "Re-optimized drafts created"); if (r?.[0]) setPlan(r[0].id); }}><Sparkles className="h-3.5 w-3.5" />Re-optimize</Button>}
                    {editable && plan.data.validation.length > 0 && <Button size="sm" variant="warning" busy={busy} onClick={() => edit({ op: "repair" })} title="Keep valid assignments; re-slot only work made infeasible by new facts (overdue starts, late parts, conflicts)">Repair conflicts</Button>}
                    {editable && <Button size="sm" variant="secondary" onClick={() => run(() => api(`/manager/plans/${planId}/reset`, { method: "POST" }).then(() => plan.reload()), "Draft reset")}>Reset</Button>}
                    <Button size="sm" variant="ghost" onClick={() => setCompare(!compare)}><Columns2 className="h-3.5 w-3.5" />{compare ? "Hide" : "Show"} before</Button>
                    <Button size="sm" variant="ghost" onClick={() => run(() => api(`/manager/plans/${planId}/discard`, { method: "POST" }).then(() => setPlan(null)), "Discarded")}>Discard</Button>
                    <Button size="sm" disabled={!!plan.data.validation.length || rt.status !== "live"} title={rt.status !== "live" ? "Reconnect before publishing" : undefined} onClick={() => setPublishOpen(true)}>Approve & publish</Button>
                  </div>
                  {editable && <p className="text-[11px] text-slate-500">Drag blocks across time or rows, drag the right edge to resize, or click a block for the form editor. Every edit is persisted and validated by Guardian on the server.</p>}
                  <details><summary className="cursor-pointer text-xs font-medium text-slate-700">Technical explanation</summary>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-600">{plan.data.explanation.map((x, i) => <li key={i}>{x}</li>)}</ul></details>
                  <details><summary className="cursor-pointer text-xs font-medium text-slate-700">Exact changes vs published ({plan.data.diff.length})</summary><div className="mt-1"><DiffTable diff={plan.data.diff} /></div></details>
                </div>
                <PublishDialog open={publishOpen} onClose={() => setPublishOpen(false)} planId={plan.data.id} baseVersion={plan.data.base_version} onDone={() => setPlan(null)} onSwitch={(id) => setPlan(id)} defaultReason={plan.data.label} />
              </Card>
            )}
            <Card title="Recovery" actions={<Link href={withDate("/manager/recovery", sd)} className="text-xs text-brand-700 hover:underline">All cases</Link>}>
              <div className="space-y-2">
                {B.disruptions.length === 0 && <Empty title="No active disruptions" body="Alerts appear here automatically from technician, parts, customer and monitor events." />}
                {B.disruptions.map((d) => <DisruptionCard key={d.id} d={d} compact />)}
                {staleCards.map((p) => <CandidateCard key={p.id} p={p} previewing={false} onPreview={() => setPlan(p.id)} onEdit={() => newDraft(p.id)} onPublished={() => plans.reload()} onSwitch={(id) => { setPlan(id); plans.reload(); }} />)}
                {options.length > 0 && <div className="pt-1 text-xs font-semibold text-slate-700">Decision needed</div>}
                {options.map((p, i) => (
                  <CandidateCard key={p.id} p={p} disruptions={B.disruptions} previewing={planId === p.id} equivalent={i === 0 ? equivalentOptions.length : 0}
                    onPreview={() => setPlan(p.id)} onEdit={() => newDraft(p.id)} onPublished={() => { setPlan(null); plans.reload(); }} onSwitch={(id) => { setPlan(id); plans.reload(); }} />
                ))}
                {drafts.length > 0 && <div className="pt-1 text-xs font-semibold text-slate-700">Drafts</div>}
                {drafts.map((p) => (
                  <button key={p.id} onClick={() => setPlan(p.id)} className={cx("w-full rounded-lg border px-3 py-2 text-left text-xs hover:border-brand-300", planId === p.id && "border-brand-500")}>
                    <div className="flex items-center gap-2 font-medium">#{p.id} {p.label}<Badge tone={p.valid ? "green" : "rose"} className="ml-auto">{p.valid ? "valid" : `${p.violations} errors`}</Badge></div>
                    <div className="text-slate-500">{p.jobs_moved} moved · on-time {p.on_time} · updated {p.updated_at}</div>
                  </button>
                ))}
              </div>
            </Card>
          </aside>
        )}
      </div>

      <JobDrawer block={selected} board={B} plan={plan.data} editable={editable} onClose={() => setSelected(null)} onEdit={edit} onDispatch={(b) => { setSelected(null); setDispatchJob(b); }} />
      <DispatchModal key={dispatchJob?.job_id ?? "closed"} job={dispatchJob} planId={editable ? planId : null} draftRevision={plan.data?.draft_revision} onClose={() => setDispatchJob(null)} onDraft={(id) => { setDispatchJob(null); setPlan(id); }} />
      <Confirm open={replanOpen} title="Manual replan" body={<p>Generates fresh validated candidates from current facts. Nothing is published until you approve.</p>} requireReason="Reason" confirmLabel="Generate candidates" busy={busy} onClose={() => setReplanOpen(false)}
        onConfirm={async (reason) => { const r = await run(() => api<{ status: string; candidates: number }>(withDate("/manager/replan", B.date), { body: { reason } })); setReplanOpen(false); if (r) toast(r.status === "plans_ready" ? `${r.candidates} candidate(s) ready` : `Result: ${r.status.replace("_", " ")}`, "info"); plans.reload(); }} />
    </div>
  );
}

function Legend() {
  const items: [string, string][] = [["Scheduled", "bg-slate-200 border-slate-400"], ["Ready", "bg-brand-100 border-brand-500"], ["Active", "bg-sky-200 border-sky-600"], ["Paused", "bg-violet-100 border-violet-500"], ["Blocked", "bg-rose-100 border-rose-500"], ["Completed", "bg-emerald-100 border-emerald-500"]];
  return (
    <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-600">
      {items.map(([l, c]) => <span key={l} className="flex items-center gap-1"><span className={cx("inline-block h-3 w-4 rounded-sm border-l-4", c)} />{l}</span>)}
      <span className="flex items-center gap-1"><span className="inline-block h-3 w-4 rounded-sm ring-2 ring-amber-400" />At risk</span>
      <span className="flex items-center gap-1"><span className="inline-block h-3 w-4 rounded-sm border border-dashed border-rose-400" />Overrun</span>
      <span className="flex items-center gap-1"><span className="inline-block h-3 w-4 rounded-sm border border-dashed border-amber-500 bg-amber-50" />Projected delay</span>
      <span className="flex items-center gap-1"><span className="inline-block h-3 w-4 rounded-sm border-2 border-dashed border-slate-400" />Before (compare)</span>
      <span>Grid: 15 min · times in IST</span>
    </div>
  );
}

function JobDrawer({ block, board, plan, editable, onClose, onEdit, onDispatch }: { block: Block | null; board: Board; plan: PlanDetail | null; editable: boolean; onClose: () => void; onEdit: (op: Record<string, unknown>) => Promise<void>; onDispatch: (b: Block) => void }) {
  const [form, setForm] = useState<{ tech: string; bay: string; time: string; minutes: string }>({ tech: "", bay: "", time: "", minutes: "" });
  const [reasonFor, setReasonFor] = useState<null | "lock" | "unlock" | "unassign" | "defer">(null);
  const [swapWith, setSwapWith] = useState("");
  const [prio, setPrio] = useState<number | null>(null);
  const { busy, run } = useAction();
  const key = block ? `${block.job_id}-${block.start}-${block.tech_id}` : "";
  const [lastKey, setLastKey] = useState("");
  if (block && key !== lastKey) {
    setLastKey(key);
    setForm({ tech: String(block.tech_id ?? ""), bay: String(block.bay_id ?? ""), time: block.start != null ? `${String(Math.floor(block.start / 60)).padStart(2, "0")}:${String(block.start % 60).padStart(2, "0")}` : "", minutes: String(block.end && block.start != null ? block.end - block.start : block.remaining_minutes) });
    setPrio(block.priority);
  }
  if (!block) return null;
  const toMin = (t: string) => { const [h, m] = t.split(":").map(Number); return h * 60 + m; };
  const locked = !!plan?.locks?.[String(block.job_id)];
  const others = board.blocks.filter((b) => b.job_id !== block.job_id && b.status === "scheduled");
  return (
    <Drawer open onClose={onClose} title={[block.customer, block.vehicle, block.name].filter(Boolean).join(" · ")}>
      <div className="space-y-4 text-sm">
        <div className="flex flex-wrap items-center gap-2"><StatusBadge status={block.status === "completed" ? "completed" : block.display_status} atRisk={block.at_risk} />{block.waiting && <Badge tone="violet">Customer waiting</Badge>}{locked && <Badge tone="slate"><Lock className="h-3 w-3" />Locked</Badge>}<Badge>P{block.priority}</Badge></div>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs">
          <dt className="text-slate-500">Vehicle</dt><dd>{block.vehicle} ({block.registration})</dd>
          <dt className="text-slate-500">Service</dt><dd>{block.name}</dd>
          <dt className="text-slate-500">Planned</dt><dd>{block.start_label ? `${block.start_label}–${block.end_label}` : "Unassigned"}</dd>
          <dt className="text-slate-500">Actual</dt><dd>{block.actual_start ? `${block.actual_start}${block.actual_end ? "–" + block.actual_end : " (in progress)"}` : "Not started"}</dd>
          <dt className="text-slate-500">Estimate / remaining</dt><dd>{block.est_minutes} / {block.remaining_minutes} min</dd>
          <dt className="text-slate-500">Needs</dt><dd>{block.skill} ≥{block.min_proficiency}{block.certification ? `, ${block.certification}` : ""}; bay {block.bay_capability}</dd>
          <dt className="text-slate-500">Depends on</dt><dd>{block.depends_on ? `${block.depends_on} (${block.dependency_done ? "done" : "pending"})` : "—"}</dd>
          <dt className="text-slate-500">Vehicle arrived</dt><dd>{block.vehicle_arrived ? "Yes" : "No"} {block.verification === "mismatch" && <Badge tone="rose">verify</Badge>}</dd>
          <dt className="text-slate-500">Promised / committed pickup</dt><dd>{block.promised_pickup} / {block.committed_pickup}</dd>
          <dt className="text-slate-500">Parts</dt><dd>{block.parts.length ? block.parts.map((p) => `${p.part} ×${p.qty}: ${p.status}${p.eta ? " ETA " + p.eta : ""}`).join("; ") : "None"}</dd>
        </dl>
        {block.blocked_reasons.length > 0 && <ul className="list-disc rounded-md bg-rose-50 p-2 pl-6 text-xs text-rose-800">{block.blocked_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
        {block.projected_end_label && <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-900">If nothing changes this job is projected to run {block.projected_start_label}–{block.projected_end_label}.</p>}
        <Link href={`/manager/appointments?ro=${block.ro_id}`} className="text-xs font-medium text-brand-700 hover:underline">Open repair order</Link>

        {editable && block.status !== "active" && block.status !== "completed" ? (
          <div className="space-y-3 rounded-lg border p-3">
            <div className="text-xs font-semibold text-slate-700">Edit in draft (form fallback to drag-and-drop)</div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Technician"><Select value={form.tech} onChange={(e) => setForm({ ...form, tech: e.target.value })}>{board.technicians.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</Select></Field>
              <Field label="Bay"><Select value={form.bay} onChange={(e) => setForm({ ...form, bay: e.target.value })}>{board.bays.map((b) => <option key={b.id} value={b.id}>{b.code} ({b.capabilities.join(", ")})</option>)}</Select></Field>
              <Field label="Start"><Input type="time" step={300} value={form.time} onChange={(e) => setForm({ ...form, time: e.target.value })} /></Field>
              <Field label="Remaining duration (min)"><Input type="number" min={5} max={600} value={form.minutes} onChange={(e) => setForm({ ...form, minutes: e.target.value })} /></Field>
            </div>
            <p className="text-[11px] text-slate-500">{form.time && `Start ${fmtMin(toMin(form.time))}`}</p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" busy={busy} disabled={!form.tech || !form.bay || !form.time} onClick={() => run(async () => {
                if (block.end && block.start != null && Number(form.minutes) !== block.end - block.start) await onEdit({ op: "resize", job_id: block.job_id, minutes: Number(form.minutes) });
                await onEdit({ op: block.start == null ? "assign" : "move", job_id: block.job_id, tech_id: Number(form.tech), bay_id: Number(form.bay), start: toMin(form.time) });
                onClose();
              })}>Apply</Button>
              <Button size="sm" variant="secondary" onClick={() => onDispatch(block)}><Wand2 className="h-3.5 w-3.5" />Suggest</Button>
              {block.start != null && <Button size="sm" variant="secondary" onClick={() => setReasonFor(locked ? "unlock" : "lock")}>{locked ? <><Unlock className="h-3.5 w-3.5" />Unlock</> : <><Lock className="h-3.5 w-3.5" />Lock</>}</Button>}
              {block.start != null && <Button size="sm" variant="secondary" onClick={() => setReasonFor("unassign")}>Move to unassigned</Button>}
            </div>
            {block.start != null && (
              <div className="flex items-end gap-2">
                <Field label="Swap with"><Select value={swapWith} onChange={(e) => setSwapWith(e.target.value)}><option value="">Choose job…</option>{others.map((o) => <option key={o.job_id} value={o.job_id}>{[o.customer, o.vehicle, o.name].filter(Boolean).join(" · ")} · {o.start_label}</option>)}</Select></Field>
                <Button size="sm" variant="secondary" disabled={!swapWith} onClick={() => run(() => onEdit({ op: "swap", job_id: block.job_id, other_job_id: Number(swapWith) }).then(onClose))}>Swap</Button>
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2 rounded-lg border p-3">
            <div className="text-xs font-semibold text-slate-700">{block.status === "active" ? "Work in progress is fixed in all plans." : "Published assignments are read-only. Create a draft to change them."}</div>
            {block.start == null && <Button size="sm" onClick={() => onDispatch(block)}><Wand2 className="h-3.5 w-3.5" />Suggest technician & slot</Button>}
            {block.status !== "completed" && block.status !== "active" && (
              <div className="flex items-end gap-2">
                <Field label="Priority (soft preference)"><Select value={prio ?? 3} onChange={(e) => setPrio(Number(e.target.value))}>{[1, 2, 3, 4, 5].map((p) => <option key={p} value={p}>P{p}</option>)}</Select></Field>
                <Button size="sm" variant="secondary" busy={busy} onClick={() => run(() => api(`/manager/jobs/${block.job_id}`, { method: "PATCH", body: { priority: prio } }), "Priority updated")}>Save</Button>
                <Button size="sm" variant="secondary" onClick={() => setReasonFor("defer")}>Defer job</Button>
              </div>
            )}
          </div>
        )}
        <Confirm open={!!reasonFor} title={{ lock: "Lock job in draft", unlock: "Unlock job", unassign: "Move to unassigned", defer: "Defer job (leaves today's plan)" }[reasonFor || "lock"]} requireReason="Reason (audited)" busy={busy}
          onClose={() => setReasonFor(null)} onConfirm={async (reason) => {
            if (reasonFor === "defer") await run(() => api(`/manager/jobs/${block.job_id}/defer`, { body: { reason } }), "Job deferred explicitly");
            else await onEdit({ op: reasonFor, job_id: block.job_id, reason });
            setReasonFor(null); onClose();
          }} />
      </div>
    </Drawer>
  );
}

interface Rec { service_date: string; next_search_date: string; job: string; lower_bound_label: string; options: { rank: number; tech_id: number; tech: string; bay_id: number; bay: string; start: number; start_label: string; end_label: string; score: number; components: Record<string, number>; projected_load: number; lateness: number; reasons: string[]; summary: string }[]; rejected: { tech: string; reason: string }[]; blocked_reason?: string; weights: Record<string, number>; all_feasible: number; vehicle_arrived: boolean }

function DispatchModal({ job, planId, draftRevision, onClose, onDraft }: { job: Block | null; planId: number | null; draftRevision?: number; onClose: () => void; onDraft: (id: number) => void }) {
  const rec = useApi<Rec>(job ? `/manager/dispatch/${job.job_id}${planId ? `?proposal_id=${planId}` : ""}` : null, ["schedule.", "plan.", "part.", "job.", "technician."]);
  const [later, setLater] = useState(false);
  const { busy, run } = useAction();
  if (!job) return null;
  const use = async (o: Rec["options"][number]) => {
    const r = await run(() => api<{ id: number }>(`/manager/dispatch/${job.job_id}/draft`, { body: { tech_id: o.tech_id, bay_id: o.bay_id, start: o.start, draft_id: planId ?? undefined, draft_revision: planId ? draftRevision : undefined } }), `${job.vehicle} · ${job.name} added to draft`);
    if (r) onDraft(r.id);
  };
  const visit = [job.customer, job.vehicle].filter(Boolean).join(" · ");
  const partsHref = withDate("/manager/parts", rec.data?.service_date ?? null);
  const contactHref = `/manager/messages?ro=${job.ro_id}`;
  const waitingForPart = !!rec.data?.blocked_reason?.toLowerCase().includes("part has no confirmed");
  if (rec.data && !waitingForPart && (later || rec.data.options.length === 0)) {
    return <OfferPanel key={job.ro_id} open roId={job.ro_id} onClose={onClose} customer={visit}
      initialDate={rec.data.next_search_date} partsHref={partsHref}
      explanation={<div className="rounded-lg bg-brand-50 p-3">
        <h3 className="font-semibold">{rec.data.options.length ? "Later appointments" : "No available slot on the selected day"}</h3>
        <p>{rec.data.blocked_reason || job.name}. The calendar checks the next ten days for a technician and bay that can fit the remaining work.</p>
        {rec.data.rejected.length > 0 && <details className="mt-1"><summary>Why the original day didn’t work</summary>
          {rec.data.rejected.map(r => <p key={r.tech}>{r.tech} · {r.reason}</p>)}</details>}
        {later && rec.data.options.length > 0 && <Button size="sm" variant="ghost" onClick={() => setLater(false)}>Back to same-day slots</Button>}
      </div>} />;
  }
  return (
    <Modal open onClose={onClose} title={`${job.customer ? job.customer + " · " : ""}${job.vehicle} – ${job.name}`} wide>
      {rec.error ? <ErrorBox error={rec.error} retry={rec.reload} /> : !rec.data ? <Loading /> : waitingForPart ? (
        <div className="space-y-3 text-sm"><h3 className="font-semibold">Confirm the part delivery first</h3>
          <p>The workshop needs a delivery estimate before it can offer a repair time. Record the supplier’s ETA or receive the part, then check availability again.</p>
          <div className="flex gap-4"><Link className="underline" href={partsHref}>Open parts desk</Link><Link className="underline" href={contactHref}>Contact customer</Link>
          <Button size="sm" variant="secondary" onClick={rec.reload}>Check again</Button></div>
        </div>) : (
        <div className="space-y-3 text-sm">
          {rec.data.options.length > 0 && rec.data.options.every((o) => o.lateness > 0) && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-rose-900">
              <div className="font-semibold">{rec.data.options.length === 1 ? "This slot does not meet" : rec.data.options.length === 2 ? "Neither slot meets" : "No slot meets"} the pickup promise{job.promised_pickup ? ` (${job.promised_pickup})` : ""}.</div>
              <div className="text-xs">{rec.data.options.map((o) => `${o.tech}: starts ${o.start_label}, finishes ${o.end_label}, ${o.lateness} min late`).join(" · ")}</div>
              <div className="mt-1 text-xs">A single-technician slot is not enough. Ask the planner for a workshop-wide recovery (it may move other work), or call the customer about a new time.</div>
            </div>
          )}
          <h3 className="font-semibold">Available technicians for {job.name}</h3>
          <p className="text-sm text-slate-600">Choose a technician and time to add to the draft for manager approval.</p>
          {rec.data.options.map((o) => (
            <div key={o.tech_id} className={cx("rounded-lg border p-3", o.rank === 1 ? "border-brand-400 bg-brand-50/40" : "")}>
              <div className="flex flex-wrap items-center gap-2"><Badge tone={o.rank === 1 ? "teal" : "slate"}>#{o.rank}</Badge><span className="font-semibold">{o.tech}</span><span className="text-slate-600">bay {o.bay} · {o.start_label}–{o.end_label}</span><span className={cx("ml-auto text-xs", o.lateness > 0 ? "text-rose-700" : "text-emerald-700")}>{o.lateness > 0 ? `misses promise by ${o.lateness} min` : "meets promise"}</span></div>
              <div className="mt-1 text-xs text-slate-700">{o.summary}</div>
              <div className="mt-2"><Button size="sm" busy={busy} onClick={() => use(o)}>Use in draft</Button></div>
            </div>
          ))}
          <Button variant="secondary" size="sm" onClick={() => setLater(true)}>Find a later appointment</Button>
          {rec.data.rejected.length > 0 && (
            <div className="rounded-lg bg-slate-50 p-3 text-xs"><div className="mb-1 font-medium text-slate-700">Why other technicians are unavailable</div>{rec.data.rejected.map((r, i) => <div key={i} className="text-slate-600"><b>{r.tech}</b>: {r.reason}</div>)}</div>
          )}
        </div>
      )}
    </Modal>
  );
}

export default function BoardPage() {
  return <Suspense fallback={<Loading />}><DatedBoard /></Suspense>;
}

function DatedBoard() {
  const date = useServiceDate();
  const params = useSearchParams();
  return <BoardInner sd={date} key={`${date ?? "today"}:${params.get("plan") ?? "published"}`} />;
}
