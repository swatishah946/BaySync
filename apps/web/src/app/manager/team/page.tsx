"use client";
import { Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, Field, Input, Loading, Modal, PageHeader, Select } from "@/components/ui";
import { api, fmtMin } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { BayRow, TechRow } from "@/lib/types";

interface Team { technicians: TechRow[]; bays: BayRow[]; staff: { id: number; name: string; email: string; role: string; active: boolean }[] }
const toMin = (t: string) => { const [h, m] = t.split(":").map(Number); return h * 60 + m; };
const toT = (m: number | null | undefined) => m == null ? "" : `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

export default function TeamPage() {
  const team = useApi<Team>("/manager/team", ["schedule.", "technician.", "resource.", "staff.", "job."]);
  const [edit, setEdit] = useState<TechRow | null>(null);
  const [newTech, setNewTech] = useState(false);
  const [leave, setLeave] = useState<TechRow | null>(null);
  const [bayEdit, setBayEdit] = useState<BayRow | "new" | null>(null);
  const [staffOpen, setStaffOpen] = useState(false);
  const { busy, run } = useAction();
  if (!team.data) return <Loading />;
  return (
    <div className="space-y-4">
      <PageHeader title="Team & bays" sub="Skills, certifications, shifts, breaks, leave and bay capabilities. Changes that affect today's work raise a planning alert." />
      <DealershipCard />
      <Card title="Technicians" actions={<Button size="sm" onClick={() => setNewTech(true)}><Plus className="h-3.5 w-3.5" />Add technician</Button>} pad={false}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-sm">
            <thead className="bg-slate-50 text-left text-xs text-slate-500"><tr><th className="px-3 py-2">Name</th><th>Skills (proficiency 1–5)</th><th>Certifications</th><th>Shift / break</th><th>Today</th><th>Planned load</th><th></th></tr></thead>
            <tbody>{team.data.technicians.map((t) => (
              <tr key={t.id} className="border-t align-top">
                <td className="px-3 py-2 font-medium">{t.name}{!t.active && <Badge tone="rose" className="ml-1">inactive</Badge>}</td>
                <td className="py-2 text-xs">{Object.entries(t.skills).map(([k, v]) => <Badge key={k} className="mb-0.5 mr-1">{k} {v}</Badge>)}</td>
                <td className="text-xs">{t.certifications.join(", ") || "—"}</td>
                <td className="text-xs">{t.shift_label}<div className="text-slate-500">break {t.break_label ?? "—"}</div></td>
                <td className="text-xs"><Badge tone={t.availability === "available" ? "green" : t.availability === "busy" ? "blue" : "amber"}>{t.availability}</Badge>{t.absences.map((a, i) => <div key={i} className="text-rose-700">{a.kind}: {a.label}</div>)}</td>
                <td className="text-xs">{t.allocated_minutes}/{t.capacity_minutes} min<div className="text-slate-500">{t.load_pct}% of remaining</div></td>
                <td className="space-x-1 whitespace-nowrap py-2"><Button size="sm" variant="secondary" onClick={() => setEdit(t)}>Edit</Button><Button size="sm" variant="ghost" onClick={() => setLeave(t)}>Record leave</Button></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Bays" actions={<Button size="sm" onClick={() => setBayEdit("new")}><Plus className="h-3.5 w-3.5" />Add bay</Button>}>
          <ul className="divide-y text-sm">{team.data.bays.map((b) => (
            <li key={b.id} className="flex items-center justify-between py-2"><div><span className="font-medium">Bay {b.code}</span> <span className="text-xs text-slate-500">{b.capabilities.join(", ")} · {b.hours_label} · {b.allocated_minutes} min planned</span>{!b.active && <Badge tone="rose" className="ml-1">closed</Badge>}</div>
              <Button size="sm" variant="secondary" onClick={() => setBayEdit(b)}>Edit</Button></li>
          ))}</ul>
        </Card>
        <Card title="Staff accounts" actions={<Button size="sm" onClick={() => setStaffOpen(true)}><Plus className="h-3.5 w-3.5" />Add staff</Button>}>
          <ul className="divide-y text-sm">{team.data.staff.map((s) => (
            <li key={s.id} className="flex items-center justify-between py-2"><div><span className="font-medium">{s.name}</span> <span className="text-xs text-slate-500">{s.email}</span> <Badge>{s.role}</Badge></div>
              <span className="flex gap-1"><Button size="sm" variant="ghost" onClick={() => { const pw = window.prompt(`New temporary password for ${s.name} (8+ chars, letters and digits):`); if (pw) void run(() => api(`/manager/users/${s.id}/reset-password`, { body: { new_password: pw } }), "Password reset; their other sessions were signed out"); }}>Reset password</Button>
              <Button size="sm" variant="ghost" busy={busy} onClick={() => run(() => api(`/manager/users/${s.id}`, { method: "PATCH", body: { active: !s.active } }), s.active ? "Account disabled (history kept)" : "Account enabled").then(() => team.reload())}>{s.active ? "Disable" : "Enable"}</Button></span></li>
          ))}</ul>
        </Card>
      </div>
      {(edit || newTech) && <TechModal t={edit} onClose={() => { setEdit(null); setNewTech(false); }} onDone={() => { setEdit(null); setNewTech(false); team.reload(); }} />}
      {leave && <LeaveModal t={leave} onClose={() => setLeave(null)} onDone={() => { setLeave(null); team.reload(); }} />}
      {bayEdit && <BayModal b={bayEdit === "new" ? null : bayEdit} onClose={() => setBayEdit(null)} onDone={() => { setBayEdit(null); team.reload(); }} />}
      {staffOpen && <StaffModal onClose={() => setStaffOpen(false)} onDone={() => { setStaffOpen(false); team.reload(); }} />}
    </div>
  );
}

function TechModal({ t, onClose, onDone }: { t: TechRow | null; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ name: t?.name ?? "", email: "", password: "", skills: Object.entries(t?.skills ?? { oil: 3 }).map(([k, v]) => `${k}:${v}`).join(", "),
    certs: (t?.certifications ?? []).join(", "), s: toT(t?.shift[0] ?? 540), e: toT(t?.shift[1] ?? 1080), bs: toT(t?.break?.[0] ?? 780), be: toT(t?.break?.[1] ?? 810), active: t?.active ?? true });
  const { busy, run } = useAction();
  const skills = Object.fromEntries(f.skills.split(",").map((x) => x.trim()).filter(Boolean).map((x) => { const [k, v] = x.split(":"); return [k.trim(), Number(v)]; }));
  const body = { skills, certifications: f.certs.split(",").map((x) => x.trim()).filter(Boolean), shift_start: toMin(f.s), shift_end: toMin(f.e), break_start: f.bs ? toMin(f.bs) : null, break_end: f.be ? toMin(f.be) : null };
  const save = () => run(() => t ? api(`/manager/technicians/${t.id}`, { method: "PATCH", body: { ...body, active: f.active } }) : api("/manager/technicians", { body: { ...body, name: f.name, email: f.email, password: f.password } }), "Saved").then((x) => x !== undefined && onDone());
  return (
    <Modal open onClose={onClose} title={t ? `Edit ${t.name}` : "Add technician"} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={save}>Save</Button></>}>
      <div className="grid grid-cols-2 gap-3">
        {!t && <><Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field><Field label="Email (login)"><Input value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
          <Field label="Initial password"><Input type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field><div /></>}
        <div className="col-span-2"><Field label="Skills (skill:level, comma-separated)" hint="Levels 1–5. Example: brakes:4, oil:3"><Input value={f.skills} onChange={(e) => setF({ ...f, skills: e.target.value })} /></Field></div>
        <div className="col-span-2"><Field label="Certifications" hint="e.g. brake_cert, ev_hv"><Input value={f.certs} onChange={(e) => setF({ ...f, certs: e.target.value })} /></Field></div>
        <Field label="Shift start"><Input type="time" value={f.s} onChange={(e) => setF({ ...f, s: e.target.value })} /></Field>
        <Field label="Shift end"><Input type="time" value={f.e} onChange={(e) => setF({ ...f, e: e.target.value })} /></Field>
        <Field label="Break start"><Input type="time" value={f.bs} onChange={(e) => setF({ ...f, bs: e.target.value })} /></Field>
        <Field label="Break end"><Input type="time" value={f.be} onChange={(e) => setF({ ...f, be: e.target.value })} /></Field>
        {t && <label className="col-span-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={f.active} onChange={(e) => setF({ ...f, active: e.target.checked })} />Active (disabling keeps all history)</label>}
        <p className="col-span-2 text-xs text-slate-500">Shift {fmtMin(toMin(f.s))}–{fmtMin(toMin(f.e))}</p>
      </div>
    </Modal>
  );
}

function LeaveModal({ t, onClose, onDone }: { t: TechRow; onClose: () => void; onDone: () => void }) {
  const [s, setS] = useState("13:00");
  const [e, setE] = useState("15:00");
  const [reason, setReason] = useState("");
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title={`Record leave – ${t.name}`} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={reason.length < 3} onClick={() => run(() => api(`/manager/technicians/${t.id}/leave`, { body: { start_min: toMin(s), end_min: toMin(e), reason } }), "Leave recorded – impact analysis running").then((x) => x !== undefined && onDone())}>Record</Button></>}>
      <div className="grid grid-cols-2 gap-3"><Field label="From"><Input type="time" value={s} onChange={(x) => setS(x.target.value)} /></Field><Field label="Until"><Input type="time" value={e} onChange={(x) => setE(x.target.value)} /></Field>
        <div className="col-span-2"><Field label="Reason"><Input value={reason} onChange={(x) => setReason(x.target.value)} /></Field></div></div>
    </Modal>
  );
}

function BayModal({ b, onClose, onDone }: { b: BayRow | null; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ code: b?.code ?? "", caps: (b?.capabilities ?? ["lift"]).join(", "), o: toT(b?.hours[0] ?? 540), c: toT(b?.hours[1] ?? 1080), active: b?.active ?? true });
  const { busy, run } = useAction();
  const body = { capabilities: f.caps.split(",").map((x) => x.trim()).filter(Boolean), open_min: toMin(f.o), close_min: toMin(f.c), active: f.active };
  return (
    <Modal open onClose={onClose} title={b ? `Bay ${b.code}` : "Add bay"} footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={() => run(() => b ? api(`/manager/bays/${b.id}`, { method: "PATCH", body }) : api("/manager/bays", { body: { ...body, code: f.code } }), "Saved").then((x) => x !== undefined && onDone())}>Save</Button></>}>
      <div className="grid grid-cols-2 gap-3">
        {!b && <Field label="Code"><Input value={f.code} onChange={(e) => setF({ ...f, code: e.target.value })} /></Field>}
        <div className="col-span-2"><Field label="Capabilities" hint="lift, alignment, general, ev"><Input value={f.caps} onChange={(e) => setF({ ...f, caps: e.target.value })} /></Field></div>
        <Field label="Opens"><Input type="time" value={f.o} onChange={(e) => setF({ ...f, o: e.target.value })} /></Field><Field label="Closes"><Input type="time" value={f.c} onChange={(e) => setF({ ...f, c: e.target.value })} /></Field>
        <label className="col-span-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={f.active} onChange={(e) => setF({ ...f, active: e.target.checked })} />Bay available</label>
      </div>
    </Modal>
  );
}

function StaffModal({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ name: "", email: "", password: "", role: "parts" });
  const { busy, run } = useAction();
  return (
    <Modal open onClose={onClose} title="Add staff account" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={() => run(() => api("/manager/staff", { body: f }), "Account created").then((x) => x !== undefined && onDone())}>Create</Button></>}>
      <div className="grid gap-3">
        <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Email"><Input value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
        <Field label="Password"><Input type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field>
        <Field label="Role"><Select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}><option value="parts">Parts counter</option><option value="manager">Manager / front desk</option></Select></Field>
      </div>
    </Modal>
  );
}

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
type Hours = Record<(typeof DAYS)[number], [string, string] | null>;
interface Dealer { name: string; tagline: string | null; address: string | null; phone: string | null; email: string | null; hours: Hours; timezone: string; auto_apply_low_risk?: boolean }

function DealershipCard() {
  const d = useApi<Dealer>("/manager/dealership", ["dealership."]);
  const [f, setF] = useState<Dealer | null>(null);
  const { busy, run } = useAction();
  useEffect(() => { if (d.data) setF(d.data); }, [d.data]);
  if (!f) return null;
  const setDay = (k: (typeof DAYS)[number], v: [string, string] | null) => setF({ ...f, hours: { ...f.hours, [k]: v } });
  return (
    <Card title="Dealership details & opening hours (shown on the public homepage and used for bookings)">
      <div className="grid gap-2 md:grid-cols-2">
        <Field label="Dealership name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Tagline"><Input value={f.tagline ?? ""} onChange={(e) => setF({ ...f, tagline: e.target.value })} /></Field>
        <Field label="Address"><Input value={f.address ?? ""} onChange={(e) => setF({ ...f, address: e.target.value })} /></Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Phone"><Input value={f.phone ?? ""} onChange={(e) => setF({ ...f, phone: e.target.value })} /></Field>
          <Field label="Email"><Input value={f.email ?? ""} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
        </div>
      </div>
      <div className="mt-3 grid gap-1 text-sm sm:grid-cols-2 lg:grid-cols-4">
        {DAYS.map((k) => (
          <div key={k} className="flex items-center gap-1.5 rounded border p-1.5">
            <span className="w-9 font-medium capitalize">{k}</span>
            <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={!!f.hours[k]} onChange={(e) => setDay(k, e.target.checked ? ["09:00", "18:00"] : null)} />open</label>
            {f.hours[k] && <><input type="time" className="w-[5.5rem] rounded border px-1 text-xs" value={f.hours[k]![0]} onChange={(e) => setDay(k, [e.target.value, f.hours[k]![1]])} />–
              <input type="time" className="w-[5.5rem] rounded border px-1 text-xs" value={f.hours[k]![1]} onChange={(e) => setDay(k, [f.hours[k]![0], e.target.value])} /></>}
          </div>
        ))}
      </div>
      <label className="mt-3 flex items-start gap-2 rounded-lg border p-2 text-xs">
        <input type="checkbox" className="mt-0.5" checked={!!f.auto_apply_low_risk} onChange={(e) => setF({ ...f, auto_apply_low_risk: e.target.checked })} />
        <span><b>Auto-apply low-risk recovery plans</b> — only same-technician, same-bay time shifts with no pickup change, no extra cost and no unassigned work. Every auto-applied plan is audited and can be undone from the schedule history. Leave, customer consent and date changes are never auto-applied.</span>
      </label>
      <div className="mt-2 flex items-center gap-2"><Button size="sm" busy={busy} onClick={() => run(() => api("/manager/dealership", { method: "PATCH", body: f }), "Saved").then(() => d.reload())}>Save details</Button>
        <span className="text-xs text-slate-500">Times are dealership local time ({f.timezone}).</span></div>
    </Card>
  );
}
