"""Technician leave: a REQUEST that a manager approves or declines, kept separate from physical availability.

Three distinct decisions (never merged, never auto-applied):
  1. the manager approves or declines the LEAVE (this module),
  2. the manager publishes the RECOVERY plan (schedule.publish),
  3. the customer accepts a CHANGED SERVICE DATE (offers.accept).

Planned leave    -> pending (calendar unchanged) -> approved (window blocks the calendar, recovery generated)
                                                 -> declined (nothing changes)
Emergency stop   -> the technician is UNAVAILABLE immediately (window blocks from the stop), approval pending
                 -> approved / declined: a decline never makes her available; only a recorded return does.
"""
from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..events import emit, notify, users_with_role
from ..models import Job, RepairOrder, SlotOffer, Technician, TechnicianAvailability, TimeEntry, User
from ..scheduling.core import Assignment as _A
from ..scheduling.core import fmt_min
from . import disruptions as dsvc
from . import ops, people, state


def _zone(db, did):
    from ..models import Dealership
    return timeutil.tz(db.get(Dealership, did))


def view(db: Session, av: TechnicianAvailability) -> dict:
    tech = db.get(Technician, av.technician_id)
    zone = _zone(db, tech.dealership_id)
    dec = db.get(User, av.decided_by) if av.decided_by else None
    label = f"{av.date.strftime('%a %d %b')}, {fmt_min(av.start_min)}–{fmt_min(av.end_min)}"
    status = {"pending": "Pending manager approval", "approved": "Approved", "declined": "Declined",
              "not_required": "Recorded"}[av.approval]
    if av.request_kind == "emergency" and av.active:
        status = "Unavailable now · " + ("Leave approval pending" if av.approval == "pending" else
                                         f"Leave {av.approval}")
    return {"id": av.id, "technician_id": tech.id, "technician": tech.name, "date": str(av.date),
            "start_min": av.start_min, "end_min": av.end_min, "label": label, "kind": av.request_kind or av.kind,
            "reason": av.reason, "approval": av.approval, "status_label": status, "active": av.active,
            "decided_by": dec.name.split(" (")[0] if dec else None,
            "decided_at": timeutil.fmt_dt(av.decided_at, zone), "decision_reason": av.decision_reason,
            "stopped_at": timeutil.fmt_time(av.stopped_at, zone), "progress": av.progress or {},
            "operational_status": tech.operational_status}


def request_planned(db: Session, user: User, tech: Technician, date: dt.date, start_min: int, end_min: int,
                    reason: str) -> TechnicianAvailability:
    now = timeutil.now(db, tech.dealership_id)
    zone = _zone(db, tech.dealership_id)
    today = timeutil.local_date(now, zone)
    if date < today:
        raise HTTPException(422, "Leave cannot be requested for a past date")
    if not (0 <= start_min < end_min <= 24 * 60):
        raise HTTPException(422, "Leave must end after it starts")
    if date == today and end_min <= timeutil.to_min(now, date, zone):
        raise HTTPException(422, "That time has already passed")
    dup = db.scalars(select(TechnicianAvailability).where(
        TechnicianAvailability.technician_id == tech.id, TechnicianAvailability.date == date,
        TechnicianAvailability.approval == "pending", TechnicianAvailability.start_min < end_min,
        TechnicianAvailability.end_min > start_min)).first()
    if dup is not None:
        return dup                      # a repeated tap returns the same pending request
    av = TechnicianAvailability(technician_id=tech.id, date=date, start_min=start_min, end_min=end_min, kind="leave",
                                reason=reason or "Leave", active=False, approval="pending", request_kind="planned",
                                created_by=user.id)
    db.add(av)
    db.flush()
    lbl = f"{date.strftime('%a %d %b')}, {fmt_min(start_min)}–{fmt_min(end_min)}"
    ev = emit(db, tech.dealership_id, "leave.requested", actor=user, entity="leave", entity_id=av.id,
              payload={"leave_id": av.id, "technician": tech.name, "date": str(date)}, roles=("manager",),
              users=[user.id], planning=False)
    notify(db, ev, users_with_role(db, tech.dealership_id, "manager"), "leave.requested",
           f"Leave request: {tech.name}", f"{lbl}. {reason or ''}".strip(),
           {"leave_id": av.id, "href": f"/manager?leave={av.id}&date={date}"})
    return av


def stop_now(db: Session, user: User, tech: Technician, reason: str, *, until_min: int | None = None,
             vehicle_occupies_bay: bool | None = None) -> TechnicianAvailability:
    """'Unable to continue now': unavailable immediately; leave approval is a separate, pending decision."""
    now = timeutil.now(db, tech.dealership_id)
    zone = _zone(db, tech.dealership_id)
    date = timeutil.local_date(now, zone)
    nm = timeutil.to_min(now, date, zone)
    end = int(until_min) if until_min else max(tech.shift_end, nm + 5)
    if end <= nm:
        raise HTTPException(422, "The absence must end in the future")
    existing = db.scalars(select(TechnicianAvailability).where(
        TechnicianAvailability.technician_id == tech.id, TechnicianAvailability.date == date,
        TechnicianAvailability.request_kind == "emergency", TechnicianAvailability.active.is_(True),
        TechnicianAvailability.end_min > nm)).first()
    if existing is not None:
        return existing                 # repeated tap: one stop, one case, one alert
    progress = {}
    for j in db.scalars(select(Job).where(Job.last_tech_id == tech.id, Job.status == "active")):
        te = db.scalars(select(TimeEntry).where(TimeEntry.job_id == j.id, TimeEntry.ended_at.is_(None))).first()
        worked = int((now - te.started_at).total_seconds() // 60) if te else 0
        ro = db.get(RepairOrder, j.ro_id)
        pa = ops.published_assignment(db, j)
        on_lift = (j.bay_capability == "lift") if vehicle_occupies_bay is None else bool(vehicle_occupies_bay)
        progress[j.code] = {"job_id": j.id, "service": j.name, "ro": ro.number, "minutes_worked": worked,
                            "remaining_minutes": max(5, j.remaining_minutes - worked),
                            "vehicle_occupies_bay": on_lift, "bay_id": pa.bay_id if pa else None}
    av = TechnicianAvailability(technician_id=tech.id, date=date, start_min=nm, end_min=end,
                                kind="emergency_absence", reason=reason or "Emergency", active=True,
                                approval="pending", request_kind="emergency", stopped_at=now, progress=progress,
                                created_by=user.id)
    db.add(av)
    db.flush()
    tech.operational_status, tech.unavailable_since = "unavailable", now
    tech.revision += 1
    ops._apply_absence(db, user, tech, av, f"unable to continue from {fmt_min(nm)}", "technician.absent",
                       reason or "Emergency")
    # record remaining work and whether the car physically stays on the lift
    for code, p in progress.items():
        j = db.get(Job, p["job_id"])
        j.remaining_minutes = p["remaining_minutes"]
        j.remaining_at = now
        if p["vehicle_occupies_bay"] and p["bay_id"]:
            ro = db.get(RepairOrder, j.ro_id)
            ro.bay_hold_id = p["bay_id"]
            ro.bay_hold_reason = f"{j.name} stopped part-way by {tech.name}"
    case = dsvc.open_for(db, tech.dealership_id, condition_key=f"absence:{tech.id}:{date}")
    if case is not None:
        case.entity = {**(case.entity or {}), "leave_request_id": av.id}
    notify(db, emit(db, tech.dealership_id, "leave.requested", actor=user, entity="leave", entity_id=av.id,
                    payload={"leave_id": av.id, "technician": tech.name, "emergency": True},
                    roles=("manager",), users=[user.id], planning=False),
           users_with_role(db, tech.dealership_id, "manager"), "leave.emergency",
           f"{tech.name} stopped work now", f"Unavailable from {fmt_min(nm)}. Leave approval pending. " +
           (f"Paused: {', '.join(p['service'] for p in progress.values())}." if progress else ""),
           {"leave_id": av.id, "href": f"/manager?leave={av.id}"})
    return av


def decide(db: Session, manager: User, leave_id: int, *, approve: bool, reason: str) -> tuple[dict, bool]:
    """Approve/decline once. Returns (view, repeated). Two managers or a double click -> one decision."""
    if manager.role != "manager":
        raise HTTPException(403, "Only a manager can decide leave")
    av = db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.id == leave_id)
                    .with_for_update()).one_or_none()
    tech = db.get(Technician, av.technician_id) if av else None
    if av is None or tech is None or tech.dealership_id != manager.dealership_id:
        raise HTTPException(404, "Leave request not found")
    if tech.user_id == manager.id:
        raise HTTPException(403, "You cannot decide your own leave")
    if av.approval in ("approved", "declined"):
        return view(db, av), True
    if av.approval != "pending":
        raise HTTPException(409, "This absence does not need approval")
    now = timeutil.now(db, tech.dealership_id)
    av.approval = "approved" if approve else "declined"
    av.decided_by, av.decided_at, av.decision_reason = manager.id, now, reason
    lbl = f"{av.date.strftime('%a %d %b')}, {fmt_min(av.start_min)}–{fmt_min(av.end_min)}"
    if approve and av.request_kind == "planned":
        av.active = True                # only now does the leave block the calendar
        db.flush()
        ops._apply_absence(db, manager, tech, av, f"approved leave {lbl}", "technician.leave_approved",
                           av.reason or "Leave")
        case = dsvc.open_for(db, tech.dealership_id, condition_key=f"absence:{tech.id}:{av.date}")
        if case is not None:
            case.entity = {**(case.entity or {}), "leave_request_id": av.id}
        _withdraw_conflicting_offers(db, manager, tech, av)
    # emergency: the window already blocks; a decline never makes her available (only a recorded return does)
    ev = emit(db, tech.dealership_id, "leave.decided", actor=manager, entity="leave", entity_id=av.id,
              payload={"leave_id": av.id, "approval": av.approval, "technician": tech.name},
              roles=("manager",), users=[tech.user_id] if tech.user_id else [], planning=False)
    if tech.user_id:
        notify(db, ev, [tech.user_id], "leave.decided", f"Leave {av.approval}: {lbl}",
               (reason or "") + ("" if approve or av.request_kind != "emergency" else
                                 " You stay marked unavailable until you record your return."),
               {"leave_id": av.id, "href": "/tech"})
    return view(db, av), False


def _withdraw_conflicting_offers(db, manager, tech, av):
    """An open offer with this technician inside newly approved leave is withdrawn before it can be accepted."""
    for o in db.scalars(select(SlotOffer).where(SlotOffer.dealership_id == tech.dealership_id,
                                                SlotOffer.date == av.date,
                                                SlotOffer.status.in_(["offered", "held"])).with_for_update()):
        if any(int(p["tech_id"]) == tech.id and p["start"] < av.end_min and av.start_min < p["end"]
               for p in o.plan):
            from . import offers
            offers.withdraw(db, manager, o, f"{tech.name} has approved leave at that time")


def preview(db: Session, manager: User, leave_id: int) -> dict:
    """Who is affected and what recovery looks like, WITHOUT changing anything (works while pending)."""
    av = db.get(TechnicianAvailability, leave_id)
    tech = db.get(Technician, av.technician_id) if av else None
    if av is None or tech is None or tech.dealership_id != manager.dealership_id:
        raise HTTPException(404, "Leave request not found")
    zone = _zone(db, tech.dealership_id)
    ctx = state.build(db, tech.dealership_id, av.date)
    pub = state.effective_published(ctx)
    affected = [a for a in pub.values() if a.tech_id == tech.id and a.start < av.end_min and av.start_min < a.end
                and a.job_id in ctx.snap.jobs]
    out = []
    if affected:
        from ..scheduling.core import subtract
        from ..scheduling.heuristic import Occupancy, earliest_slot, eligible_bays, eligible_techs
        snap = ctx.snap
        if tech.id in snap.techs and not av.active:
            snap.techs[tech.id].windows = subtract(snap.techs[tech.id].windows, (av.start_min, av.end_min))
        occ = Occupancy()
        moving = {a.job_id for a in affected}
        for a in pub.values():
            if a.job_id not in moving and a.job_id in snap.jobs:
                occ.add(a, snap.jobs[a.job_id].ro_id)
        for a in sorted(affected, key=lambda x: x.start):
            job = snap.jobs[a.job_id]
            best = None
            for t in eligible_techs(snap, job):
                for b in eligible_bays(snap, job):
                    st = earliest_slot(snap, job, t, b, max(snap.now, job.vehicle_ready, a.start - 120), occ)
                    if st is not None and (best is None or st < best[0]):
                        best = (st, t, b)
            v = people.visit(db, job.ro_id, zone)
            row = {"job_id": job.id, "service": job.name, "duration": job.duration,
                   "now": f"{fmt_min(a.start)} with {tech.name}", "customer": v["customer"], "vehicle": v["vehicle"],
                   "ro_id": job.ro_id, "ro": v["ro"]}
            if best:
                st, t, b = best
                occ.add(_A(job.id, t, b, st, st + job.duration), job.ro_id)
                promise = snap.ro_promise.get(job.ro_id)
                late = promise is not None and st + job.duration > promise
                row.update(option="same_day", tech=snap.techs[t].name, same_tech=(t == tech.id),
                           option_label=(f"{snap.techs[t].name.split()[0]} can take it at {fmt_min(st)}" +
                                         (f" after the leave" if t == tech.id else "") +
                                         (f" — pickup moves from {fmt_min(promise)} to {fmt_min(st + job.duration)}"
                                          if late else " — pickup unchanged")),
                           pickup_change=late)
            else:
                row.update(option="another_day", option_label="Needs another slot (no qualified technician and "
                                                              "suitable bay free that day)")
            out.append(row)
    same = [r for r in out if r["option"] == "same_day"]
    other = [r for r in out if r["option"] != "same_day"]
    first = tech.name.split()[0]
    head = (f"{first} stopped work at {fmt_min(av.start_min)} (unable to continue; leave approval pending). "
            if av.request_kind == "emergency" and av.approval == "pending" else
            f"{first} stopped work at {fmt_min(av.start_min)}. " if av.request_kind == "emergency" else
            f"{first} requested leave {av.date.strftime('%a %d %b')}, {fmt_min(av.start_min)}–{fmt_min(av.end_min)}. ")
    summary = (head +
               f"{len(out)} visit{'s' if len(out) != 1 else ''} affected." +
               "".join(f" {r['customer'].split()[0]}'s {r['service']}: {r['option_label']}." for r in same) +
               "".join(f" {r['customer'].split()[0]}'s {r['service']} needs another slot." for r in other))
    return {**view(db, av), "affected": out, "summary": summary}


def pending(db: Session, dealership_id: int) -> list[TechnicianAvailability]:
    return list(db.scalars(select(TechnicianAvailability).join(Technician,
                                                               Technician.id == TechnicianAvailability.technician_id)
                           .where(Technician.dealership_id == dealership_id,
                                  TechnicianAvailability.approval == "pending")
                           .order_by(TechnicianAvailability.date, TechnicianAvailability.start_min)))
