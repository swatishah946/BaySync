"""Read models for the live workshop board, technician queues and overview counts."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import timeutil
from ..models import (Appointment, Bay, Customer, Disruption, Job, JobPart, Part, PlanProposal, RepairOrder,
                      Technician, TechnicianAvailability, TimeEntry, Vehicle)
from ..scheduling import planner
from ..scheduling.core import Assignment, fmt_min
from . import disruptions as dsvc
from . import state


def _parts_state(db, job_ids):
    out: dict[int, list[dict]] = {}
    if not job_ids:
        return out
    for jp, p in db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id)
                            .where(JobPart.job_id.in_(job_ids))):
        out.setdefault(jp.job_id, []).append({"id": jp.id, "part": p.name, "sku": p.sku, "qty": jp.qty,
                                              "status": jp.status, "eta": jp.eta, "supplier": jp.supplier,
                                              "note": jp.note,
                                              "available": p.on_hand - p.reserved})
    return out


def job_facts(ctx: state.PlanContext, db: Session, job: Job, ro: RepairOrder, parts: list[dict], a: Assignment | None,
              impacted: set[int], late_ros: set[int]) -> dict:
    zone = ctx.zone
    snap = ctx.snap
    spec = snap.jobs.get(job.id)
    nm = snap.now
    parts_ready = all(p["status"] in ("reserved", "issued") or (p["status"] == "needed" and p["available"] >= p["qty"])
                      for p in parts)
    dep_done = True
    if job.depends_on_job_id:
        dep = db.get(Job, job.depends_on_job_id)
        dep_done = dep is not None and dep.status == "completed"
    arrived = ro.arrived_at is not None
    blocked_reasons = []
    for p in parts:
        if p["status"] in ("delayed", "ordered"):
            blocked_reasons.append(f"{p['part']} {p['status']}" + (f" – ETA {timeutil.fmt_dt(p['eta'], zone)}" if p["eta"] else ""))
        elif p["status"] == "problem":
            blocked_reasons.append(f"{p['part']}: {p['note'] or 'problem'}")
        elif p["status"] == "needed" and p["available"] < p["qty"]:
            blocked_reasons.append(f"{p['part']} out of stock")
    status = job.status
    display = status
    if status == "scheduled":
        if blocked_reasons:
            display = "blocked"
        elif arrived and parts_ready and dep_done and job.authorized and ro.verification_status != "mismatch":
            display = "ready"
    if status in ("scheduled", "unscheduled", "paused") and (job.id in impacted or ro.id in late_ros):
        at_risk = True
    elif status == "active" and a is not None and spec is not None and job.id in snap.fixed and \
            snap.fixed[job.id].end > a.end:
        at_risk = True
    else:
        at_risk = False
    if a and status == "scheduled" and a.start < nm and not blocked_reasons:
        at_risk = True
        blocked_reasons.append("Planned start passed; not started")
    v = db.get(Vehicle, ro.vehicle_id)
    d = {
        "job_id": job.id, "code": job.code, "name": job.name, "ro_id": ro.id, "ro": ro.number,
        "vehicle": f"{v.make} {v.model}", "registration": v.registration, "status": status, "display_status": display,
        "customer": _cust_name(db, ro.customer_id), "bay_hold": bool(ro.bay_hold_id),
        "at_risk": at_risk, "priority": job.priority, "waiting": ro.waiting, "skill": job.required_skill,
        "min_proficiency": job.min_proficiency, "certification": job.certification, "bay_capability": job.bay_capability,
        "est_minutes": job.est_minutes, "remaining_minutes": spec.duration if spec else job.remaining_minutes,
        "parts": [{**p, "eta": timeutil.fmt_dt(p["eta"], zone) if p["eta"] else None} for p in parts],
        "parts_ready": parts_ready, "blocked_reasons": blocked_reasons, "vehicle_arrived": arrived,
        "verification": ro.verification_status, "authorized": job.authorized, "interruptible": job.interruptible,
        "depends_on": db.get(Job, job.depends_on_job_id).code if job.depends_on_job_id else None,
        "dependency_done": dep_done,
        "promised_pickup": timeutil.fmt_time(ro.promised_pickup, zone),
        "committed_pickup": timeutil.fmt_time(ro.committed_pickup, zone),
        "actual_start": timeutil.fmt_time(job.actual_start, zone), "actual_end": timeutil.fmt_time(job.actual_end, zone),
        "instructions": job.instructions, "defer_reason": job.defer_reason, "pause_reason": job.pause_reason,
    }
    if a:
        d.update({"tech_id": a.tech_id, "bay_id": a.bay_id, "start": a.start, "end": a.end,
                  "start_label": fmt_min(a.start), "end_label": fmt_min(a.end), "locked": False})
    return d


def board(db: Session, dealership_id: int, date: dt.date | None = None, proposal: PlanProposal | None = None) -> dict:
    ctx = state.build(db, dealership_id, date, duration_overrides=proposal.duration_overrides if proposal else None)
    snap = ctx.snap
    zone = ctx.zone
    pub = state.effective_published(ctx)
    if proposal is not None:
        plan = state.assignments_from_json(proposal.assignments)
        plan.update(snap.fixed)
        plan_un = {int(k): v for k, v in (proposal.unassigned or {}).items()}
        locks = proposal.locks or {}
    else:
        plan = pub
        _, ver = state.published(db, dealership_id, ctx.date)
        plan_un = {int(k): v for k, v in ((ver.unassigned if ver else {}) or {}).items()}
        locks = ctx.published_locks
    impact = planner.impact_of_facts(snap)
    impacted = set(impact["affected_jobs"]) | {v["job_id"] for v in impact["violations"] if v.get("job_id")}
    late_ros = {x["ro_id"] for x in impact["predicted_late"]}
    propagated = planner.propagate(snap, pub)

    all_jobs = list(db.scalars(select(Job).where(Job.ro_id.in_(list(ctx.ros) or [-1])).order_by(Job.id)))
    parts = _parts_state(db, [j.id for j in all_jobs])
    blocks, queue, completed = [], [], []
    entries = {}
    for te in db.scalars(select(TimeEntry).where(TimeEntry.job_id.in_([j.id for j in all_jobs] or [-1]))
                         .order_by(TimeEntry.started_at)):
        entries.setdefault(te.job_id, []).append(te)
    for j in all_jobs:
        ro = ctx.ros[j.ro_id]
        a = plan.get(j.id)
        f = job_facts(ctx, db, j, ro, parts.get(j.id, []), a, impacted, late_ros)
        if j.status == "completed":
            for te in entries.get(j.id, []):
                s = timeutil.to_min(te.started_at, ctx.date, zone)
                e = timeutil.to_min(te.ended_at, ctx.date, zone) if te.ended_at else s
                pa = pub.get(j.id) or snap.published.get(j.id)
                completed.append({**f, "tech_id": te.technician_id, "bay_id": pa.bay_id if pa else None,
                                  "start": s, "end": max(e, s + 1), "start_label": fmt_min(s), "end_label": fmt_min(e)})
            continue
        if j.status in ("deferred", "declined") or not j.authorized:
            continue
        if a is not None:
            f["locked"] = str(j.id) in locks
            pa = pub.get(j.id)
            if pa and j.id in propagated and propagated[j.id].end > pa.end and j.status != "active":
                f["projected_start_label"] = fmt_min(propagated[j.id].start)
                f["projected_end"] = propagated[j.id].end
                f["projected_end_label"] = fmt_min(propagated[j.id].end)
            if j.status == "active":
                orig = snap.published.get(j.id)
                if orig and a.end > orig.end:
                    f["overrun_from"] = orig.end
                    f["overrun_from_label"] = fmt_min(orig.end)
                # paused segments already worked
                f["segments"] = [{"start": timeutil.to_min(te.started_at, ctx.date, zone),
                                  "end": timeutil.to_min(te.ended_at, ctx.date, zone) if te.ended_at else snap.now}
                                 for te in entries.get(j.id, [])]
            blocks.append(f)
        else:
            f["unassigned_reason"] = plan_un.get(j.id) or ("Not yet scheduled" if j.id in snap.jobs else None)
            queue.append(f)
    # technician rows
    techs = []
    avails = {}
    for av in db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.date == ctx.date,
                                                              TechnicianAvailability.active.is_(True))):
        avails.setdefault(av.technician_id, []).append(av)
    open_te = {te.technician_id: te for te in db.scalars(select(TimeEntry).where(TimeEntry.ended_at.is_(None)))}
    for t in db.scalars(select(Technician).where(Technician.dealership_id == dealership_id).order_by(Technician.id)):
        spec = snap.techs.get(t.id)
        capacity = sum(e - s for s, e in (spec.windows if spec else []))
        allocated = sum(a.end - a.start for a in plan.values() if a.tech_id == t.id)
        remaining_cap = sum(max(0, e - max(s, snap.now)) for s, e in (spec.windows if spec else []))
        remaining_alloc = sum(max(0, a.end - max(a.start, snap.now)) for a in plan.values() if a.tech_id == t.id)
        absent_now = any(av.start_min <= snap.now < av.end_min for av in avails.get(t.id, []))
        on_break = t.break_start is not None and t.break_start <= snap.now < t.break_end
        cur = open_te.get(t.id)
        cur_job = db.get(Job, cur.job_id).code if cur else None
        techs.append({
            "id": t.id, "name": t.name, "short": t.name.split()[0], "active": t.active,
            "skills": t.skills, "certifications": t.certifications,
            "shift": [t.shift_start, t.shift_end], "shift_label": f"{fmt_min(t.shift_start)}–{fmt_min(t.shift_end)}",
            "break": [t.break_start, t.break_end] if t.break_start is not None else None,
            "break_label": f"{fmt_min(t.break_start)}–{fmt_min(t.break_end)}" if t.break_start is not None else None,
            "absences": [{"start": av.start_min, "end": av.end_min, "kind": av.kind, "reason": av.reason,
                          "label": f"{fmt_min(av.start_min)}–{fmt_min(av.end_min)}"} for av in avails.get(t.id, [])],
            "capacity_minutes": capacity, "allocated_minutes": allocated,
            "remaining_capacity_minutes": remaining_cap, "remaining_allocated_minutes": remaining_alloc,
            "load_pct": round(100 * remaining_alloc / remaining_cap) if remaining_cap else (100 if remaining_alloc else 0),
            "availability": "absent" if absent_now else ("on break" if on_break else
                                                         ("off shift" if not (t.shift_start <= snap.now < t.shift_end)
                                                          else ("busy" if cur else "available"))),
            "current_job": cur_job,
        })
    bays = []
    for b in db.scalars(select(Bay).where(Bay.dealership_id == dealership_id).order_by(Bay.code)):
        busy_now = any(a.bay_id == b.id and a.start <= snap.now < a.end for a in plan.values())
        hold = snap.bay_holds.get(b.id)
        bays.append({"id": b.id, "code": b.code, "capabilities": b.capabilities, "active": b.active,
                     "held_by": hold and {"ro_id": hold["ro_id"], "ro": hold["ro"], "reason": hold["reason"],
                                          "until_label": fmt_min(hold["until"])},
                     "hours": [b.open_min, b.close_min], "hours_label": f"{fmt_min(b.open_min)}–{fmt_min(b.close_min)}",
                     "busy_now": busy_now,
                     "allocated_minutes": sum(a.end - a.start for a in plan.values() if a.bay_id == b.id)})
    open_d = list(db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                                      Disruption.date == ctx.date,
                                                      Disruption.status.in_(dsvc.OPEN))
                             .order_by(Disruption.created_at.desc())))
    return {
        "date": str(ctx.date), "now": snap.now, "now_label": fmt_min(snap.now),
        "day_start": min([t["shift"][0] for t in techs] + [540]), "day_end": max([t["shift"][1] for t in techs] + [1080]),
        "version": ctx.version, "ops_revision": ctx.dealership.ops_revision,
        "mode": "proposal" if proposal else "published", "proposal_id": proposal.id if proposal else None,
        "technicians": techs, "bays": bays, "blocks": blocks, "completed": completed, "unassigned": queue,
        "impact": impact, "disruptions": [disruption_view(d, zone, db) for d in open_d],
        "validation": proposal.validation if proposal else [v for v in impact["violations"]],
    }


def _cust_name(db, cid) -> str | None:
    from ..models import Customer
    c = db.get(Customer, cid)
    return c.name if c else None


def disruption_view(d: Disruption, zone, db: Session | None = None) -> dict:
    from . import people
    v = people.visit(db, people.case_ro(db, d), zone) if db is not None else None
    actor = None
    if db is not None and d.resolved_by_id:
        from ..models import User as _U
        u = db.get(_U, d.resolved_by_id)
        actor = u.name.split(" (")[0] if u else None
    oc = dict(d.outcome or {})
    status_label = {"detected": "Checking impact…", "analyzing": "Checking impact…",
                    "plans_ready": "Recommendation ready", "awaiting_decision": "Action needed",
                    "needs_intervention": "Needs intervention", "resolved": oc.get("label") or "Handled",
                    "no_impact": "Keep current schedule", "superseded": "Superseded"}.get(d.status, d.status)
    if d.status in ("detected", "analyzing") and oc.get("kind") == "rechecking":
        status_label = oc.get("label") or status_label
    return {"id": d.id, "family": d.family, "family_label": dsvc.FAMILY_LABEL.get(d.family, d.family),
            "source": d.source, "severity": d.severity, "reason": d.reason, "status": d.status,
            "status_label": status_label, "pending": d.status in ("detected", "analyzing"),
            "outcome": oc, "owner": d.owner, "owner_label": dsvc.OWNER_LABEL.get(d.owner or "", None),
            "next_action": d.next_action, "resolved_version": d.resolved_version, "resolved_by": actor,
            "visit": v, "title": (people.title(v) if v else d.source),
            "impact": d.impact, "facts": d.facts, "entity": d.entity, "resolution": d.resolution,
            "date": str(d.date),
            "created_at": timeutil.fmt_dt(d.created_at, zone), "updated_at": timeutil.fmt_dt(d.updated_at, zone),
            "resolved_at": timeutil.fmt_dt(d.resolved_at, zone), "created_iso": d.created_at.isoformat()}


def overview(db: Session, dealership_id: int, date: dt.date | None = None) -> dict:
    b = board(db, dealership_id, date)
    ctx_date = dt.date.fromisoformat(b["date"])
    appts = db.scalar(select(func.count()).select_from(Appointment).where(
        Appointment.dealership_id == dealership_id, Appointment.date == ctx_date,
        Appointment.status.notin_(["cancelled"]))) or 0
    ros = list(db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == dealership_id,
                                                    RepairOrder.date == ctx_date)))
    arrived = sum(1 for r in ros if r.arrived_at is not None and r.status != "cancelled")
    in_progress = sum(1 for x in b["blocks"] if x["status"] == "active")
    blocked = sum(1 for x in b["blocks"] + b["unassigned"] if x["display_status"] == "blocked" or
                  (x["status"] == "paused"))
    late = {x["ro_id"] for x in b["impact"]["predicted_late"]}
    at_risk_ros = {x["ro_id"] for x in b["blocks"] if x["at_risk"]} | late
    pending_plans = db.scalar(select(func.count()).select_from(PlanProposal).where(
        PlanProposal.dealership_id == dealership_id, PlanProposal.date == ctx_date,
        PlanProposal.status == "ready")) or 0
    drafts = db.scalar(select(func.count()).select_from(PlanProposal).where(
        PlanProposal.dealership_id == dealership_id, PlanProposal.date == ctx_date,
        PlanProposal.status == "draft")) or 0
    ds = b["disruptions"]
    workload = [{"tech": t["short"], "load_pct": t["load_pct"], "availability": t["availability"],
                 "current_job": t["current_job"], "remaining_allocated": t["remaining_allocated_minutes"],
                 "remaining_capacity": t["remaining_capacity_minutes"]} for t in b["technicians"]]
    return {
        "date": b["date"], "now_label": b["now_label"], "version": b["version"],
        "counts": {
            "appointments_today": appts, "arrived_vehicles": arrived, "in_progress_jobs": in_progress,
            "unassigned_jobs": len(b["unassigned"]), "blocked_jobs": blocked,
            "available_technicians": sum(1 for t in b["technicians"] if t["availability"] in ("available",)),
            "busy_bays": sum(1 for x in b["bays"] if x["busy_now"]), "active_disruptions": len(b["disruptions"]),
            "pending_plans": pending_plans, "drafts": drafts, "pickups_at_risk": len(at_risk_ros),
            "open_decisions": len(ds),
            "recommendations_ready": sum(1 for d in ds if d["status"] == "plans_ready"),
            "needs_intervention": sum(1 for d in ds if d["status"] in ("needs_intervention", "awaiting_decision")),
            "checking": sum(1 for d in ds if d["pending"]),
            "parts_tasks": sum(1 for d in ds if d["owner"] == "parts"),
            "held_bays": sum(1 for x in b["bays"] if x.get("held_by")),
            "dependency_waits": sum(1 for x in b["unassigned"] if "Prerequisite" in str(x.get("reason") or "")),
            "ready_for_pickup": sum(1 for r in ros if r.status in ("ready", "invoiced") and not r.collected_at),
        },
        "workload": workload, "alerts": sorted(ds, key=lambda d: (0 if d["status"] in ("plans_ready", "needs_intervention", "awaiting_decision") else 1)),
        "pickups_at_risk": [x for x in b["impact"]["predicted_late"]],
    }
