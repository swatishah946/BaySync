"""Cross-day recovery: search real dated calendars for a feasible slot for a WHOLE visit, hold it, offer it, and
commit it exactly once when the customer (or the desk, on the phone) accepts.

Feasibility uses the same snapshot and rules as planning and dispatch (technician skills/certifications, shift,
breaks, APPROVED leave and emergency stops, bay capability and opening hours, existing published work, parts
readiness, dependencies) plus other customers' live holds.
"""
from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..events import emit, notify, users_with_role
from ..models import (Appointment, Dealership, Disruption, Job, JobPart, Part, RepairOrder, SlotOffer, Technician, User)
from ..scheduling.core import Assignment, JobSpec, fmt_min
from . import calendar
from . import disruptions as dsvc
from . import people, state

LIVE = ("offered", "held")


def _zone(db, did):
    return timeutil.tz(db.get(Dealership, did))


def _remaining_jobs(db, ro: RepairOrder) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.ro_id == ro.id, Job.status.in_(
        ["unscheduled", "scheduled", "paused"]), Job.authorized.is_(True)).order_by(Job.id)))


def _parts_ready_min(db, job: Job, date: dt.date, zone) -> tuple[int | None, str | None]:
    """0 = ready; minute of the day = ETA on that day; None = no confirmed source (blocks the offer)."""
    worst = 0
    for jp in db.scalars(select(JobPart).where(JobPart.job_id == job.id)):
        if jp.status in ("reserved", "issued"):
            continue
        if jp.status == "needed":
            stock = db.get(Part, jp.part_id)
            if stock and stock.on_hand - stock.reserved >= jp.qty:
                continue
        if jp.eta is None:
            return None, f"waiting for a part with no confirmed ETA ({jp.status})"
        eta_date = timeutil.local_date(jp.eta, zone)
        if eta_date > date:
            return None, f"part due {eta_date.strftime('%a %d %b')}"
        if eta_date == date:
            worst = max(worst, timeutil.to_min(jp.eta, date, zone))
    return worst, None


def find_slots(db: Session, ro: RepairOrder, *, from_date: dt.date | None = None, days: int = 10, limit: int = 3,
               prefer_tech: int | None = None, not_before_min: int | None = None) -> dict:
    """Earliest feasible slots for the whole remaining visit, searching forward day by day."""
    from ..scheduling.heuristic import Occupancy, earliest_slot, eligible_bays, eligible_techs
    did = ro.dealership_id
    d = db.get(Dealership, did)
    zone = timeutil.tz(d)
    now = timeutil.now(db, did)
    today = timeutil.local_date(now, zone)
    jobs = _remaining_jobs(db, ro)
    if not jobs:
        return {"options": [], "blocker": "No remaining authorised work on this visit"}
    pref = prefer_tech or next((j.last_tech_id for j in jobs if j.last_tech_id), None)
    # by default never offer a date EARLIER than the visit was booked for (the customer planned around it)
    start_date = max(from_date or max(ro.date, today), today)
    options, blockers = [], []
    for k in range(days):
        date = start_date + dt.timedelta(days=k)
        hours = calendar.day_hours(d, date)
        if hours is None:
            blockers.append(f"{date.strftime('%a %d %b')}: workshop closed")
            continue
        ctx = state.build(db, did, date)
        snap = ctx.snap
        occ = Occupancy()
        for a in state.effective_published(ctx).values():
            if a.job_id in snap.jobs and snap.jobs[a.job_id].ro_id != ro.id:
                occ.add(a, snap.jobs[a.job_id].ro_id)
        for o in db.scalars(select(SlotOffer).where(SlotOffer.dealership_id == did, SlotOffer.date == date,
                                                    SlotOffer.status.in_(LIVE), SlotOffer.expires_at > now,
                                                    SlotOffer.ro_id != ro.id)):
            for p in o.plan:   # other customers' live holds
                occ.add(Assignment(-o.id, int(p["tech_id"]), int(p["bay_id"]), p["start"], p["end"]), -o.ro_id)
        # "not before" is a time on the FIRST day searched; later days start at opening time
        lb0 = max(hours[0], snap.now if date == today else 0, (not_before_min or 0) if date == start_date else 0)
        if date == ro.date and ro.arrived_at is None and ro.expected_arrival:
            lb0 = max(lb0, timeutil.to_min(ro.expected_arrival, date, zone))
        specs, day_block = [], None
        for j in jobs:
            pr, why = _parts_ready_min(db, j, date, zone)
            if pr is None:
                day_block = f"{j.name}: {why}"
                break
            specs.append(JobSpec(id=j.id, code=j.code, ro_id=ro.id, name=j.name, skill=j.required_skill,
                                 min_prof=j.min_proficiency, cert=j.certification, bay_cap=j.bay_capability,
                                 duration=max(5, j.remaining_minutes), dep_job_id=j.depends_on_job_id,
                                 vehicle_ready=lb0, parts_ready=pr, priority=j.priority))
        if day_block:
            blockers.append(f"{date.strftime('%a %d %b')}: {day_block}")
            if "no confirmed ETA" in day_block:
                return {"options": options, "blocker": day_block, "parts_followup": True, "searched_to": str(date)}
            continue
        first = specs[0]
        techs = eligible_techs(snap, first)
        if not techs:
            blockers.append(f"{date.strftime('%a %d %b')}: no qualified technician on shift for {first.name}")
            continue
        found_today = []
        for t in sorted(techs, key=lambda t: (t != pref, t)):
            for b in eligible_bays(snap, first):
                o2 = Occupancy()
                for k2, v in occ.tech.items():
                    o2.tech[k2] = list(v)
                for k2, v in occ.bay.items():
                    o2.bay[k2] = list(v)
                plan, lb, ok = [], max(first.vehicle_ready, first.parts_ready or 0), True
                for idx, sp in enumerate(specs):
                    tt = t if idx == 0 or t in eligible_techs(snap, sp) else None
                    cand = [tt] if tt else eligible_techs(snap, sp)
                    best = None
                    for t2 in cand:
                        for b2 in ([b] if sp.bay_cap == first.bay_cap else eligible_bays(snap, sp)):
                            st = earliest_slot(snap, sp, t2, b2, max(lb, sp.parts_ready or 0), o2)
                            if st is not None and (best is None or st < best[0]):
                                best = (st, t2, b2)
                    if best is None:
                        ok = False
                        break
                    st, t2, b2 = best
                    a = Assignment(sp.id, t2, b2, st, st + sp.duration)
                    o2.add(a, ro.id)
                    plan.append({"job_id": sp.id, "service": sp.name, "tech_id": t2, "tech": snap.techs[t2].name,
                                 "bay_id": b2, "bay": snap.bays[b2].code, "start": st, "end": st + sp.duration})
                    lb = st + sp.duration
                if ok:
                    found_today.append(plan)
                    break
        found_today.sort(key=lambda p: (p[-1]["end"], p[0]["tech_id"] != pref))
        seen = set()
        for plan in found_today:
            key = (plan[0]["start"], plan[0]["tech_id"])
            if key in seen:
                continue
            seen.add(key)
            options.append({"date": str(date), "date_label": date.strftime("%a %d %b"),
                            "start": plan[0]["start"], "start_label": fmt_min(plan[0]["start"]),
                            "finish": plan[-1]["end"], "finish_label": fmt_min(plan[-1]["end"]),
                            "dropoff_label": fmt_min(max(hours[0], plan[0]["start"] - 15)),
                            "tech_id": plan[0]["tech_id"], "tech": plan[0]["tech"], "bay": plan[0]["bay"],
                            "bay_id": plan[0]["bay_id"], "original_technician": plan[0]["tech_id"] == pref,
                            "plan": plan})
            if len(options) >= limit:
                break
        if len(options) >= limit:
            break
        if not found_today:
            blockers.append(f"{date.strftime('%a %d %b')}: no technician and bay free together for "
                            f"{sum(s.duration for s in specs)} min")
    return {"options": options[:limit], "blocker": None if options else "; ".join(blockers[-3:]) or "No slot found",
            "searched": blockers}


def _offer_view(db, o: SlotOffer) -> dict:
    zone = _zone(db, o.dealership_id)
    ro = db.get(RepairOrder, o.ro_id)
    v = people.visit(db, ro.id, zone)
    return {"id": o.id, "ro_id": o.ro_id, "ro": ro.number, "customer": v["customer"], "vehicle": v["vehicle"],
            "date": str(o.date), "date_label": o.date.strftime("%a %d %b %Y"),
            "start_label": fmt_min(o.start_min), "finish_label": fmt_min(o.finish_min),
            "dropoff_label": fmt_min(max(0, o.start_min - 15)),
            "services": [p["service"] for p in o.plan], "technician": o.plan[0]["tech"] if o.plan else None,
            "status": o.status, "expires_at": timeutil.fmt_dt(o.expires_at, zone),
            "expires_label": timeutil.fmt_time(o.expires_at, zone), "channel": o.channel,
            "note": o.note, "response_note": o.response_note, "overnight": o.overnight,
            "committed_version": o.committed_version}


def make_offer(db: Session, manager: User, ro: RepairOrder, option: dict, *, note: str = "",
               overnight: dict | None = None, disruption_id: int | None = None) -> SlotOffer:
    """Hold the slot and send it to the customer (consent is required before anything moves)."""
    did = ro.dealership_id
    db.refresh(ro, with_for_update=True)
    live = db.scalars(select(SlotOffer).where(SlotOffer.ro_id == ro.id, SlotOffer.status.in_(LIVE))
                      .with_for_update()).first()
    if live is not None:
        if live.date == dt.date.fromisoformat(option["date"]) and live.start_min == option["start"]:
            return live     # duplicate click
        withdraw(db, manager, live, "Replaced by a new offer")
    date = dt.date.fromisoformat(option["date"])
    # re-check the option right now (it may have been taken since it was listed)
    again = find_slots(db, ro, from_date=date, days=1, limit=10, not_before_min=option["start"])
    match = next((x for x in again["options"] if x["start"] == option["start"] and x["tech_id"] == option["tech_id"]),
                 None)
    if match is None:
        raise HTTPException(409, {"code": "SLOT_TAKEN", "message": "That time is no longer free. Choose another time.",
                                  "options": find_slots(db, ro, from_date=date)["options"]})
    now = timeutil.now(db, did)
    case_id = disruption_id or _case_for(db, ro)
    o = SlotOffer(dealership_id=did, ro_id=ro.id, disruption_id=case_id, date=date, plan=match["plan"],
                  start_min=match["start"], finish_min=match["finish"], tech_id=match["tech_id"],
                  bay_id=match["bay_id"], status="offered",
                  expires_at=now + dt.timedelta(minutes=get_settings().offer_hold_minutes), note=note or None,
                  overnight=overnight or {}, created_by=manager.id)
    db.add(o)
    db.flush()
    zone = _zone(db, did)
    ev = emit(db, did, "offer.created", actor=manager, entity="slot_offer", entity_id=o.id,
              payload={"offer_id": o.id, "ro_id": ro.id}, roles=("manager",), users=_cust(db, ro), planning=False)
    notify(db, ev, _cust(db, ro), "offer.created", f"New time offered for your {people.visit(db, ro.id, zone)['vehicle']}",
           f"{date.strftime('%a %d %b')} at {fmt_min(o.start_min)} (ready about {fmt_min(o.finish_min)}). "
           f"Please accept or choose another time by {timeutil.fmt_time(o.expires_at, zone)}.",
           {"offer_id": o.id, "ro_id": ro.id, "href": f"/customer/offers/{o.id}"})
    if case_id:
        d = db.get(Disruption, case_id)
        if d is not None and d.status in dsvc.OPEN:
            dsvc.set_status(db, d, "needs_intervention", owner="customer",
                            next_action=f"Awaiting {people.visit(db, ro.id, zone)['customer'].split()[0]}'s response "
                                        f"to {date.strftime('%a %d %b')} {fmt_min(o.start_min)} "
                                        f"(hold expires {timeutil.fmt_time(o.expires_at, zone)})",
                            outcome={"kind": "intervention", "owner": "customer", "offer_id": o.id})
    return o


def _cust(db, ro):
    from .ops import _customer_user
    return _customer_user(db, ro)


def _case_for(db, ro: RepairOrder) -> int | None:
    """The open case that is about THIS visit only. A shared case (e.g. a technician's absence that affects several
    customers) is never taken over by one customer's offer: its recovery plan stays visible for the others."""
    jobs = {j.id for j in db.scalars(select(Job).where(Job.ro_id == ro.id))}
    for d in db.scalars(select(Disruption).where(Disruption.dealership_id == ro.dealership_id,
                                                 Disruption.status.in_(dsvc.OPEN))):
        e = d.entity or {}
        if e.get("ro_id") == ro.id:
            return d.id
        refs = set((d.outcome or {}).get("open_job_ids") or []) | \
            {v.get("job_id") for v in (d.impact or {}).get("violations", []) if v.get("job_id")}
        if refs and refs <= jobs:
            return d.id
    return None


def withdraw(db, actor, o: SlotOffer, why: str):
    if o.status not in LIVE:
        return o
    o.status, o.response_note, o.decided_at = "withdrawn", why, timeutil.now(db, o.dealership_id)
    ro = db.get(RepairOrder, o.ro_id)
    ev = emit(db, o.dealership_id, "offer.withdrawn", actor=actor, entity="slot_offer", entity_id=o.id,
              payload={"offer_id": o.id, "ro_id": o.ro_id}, roles=("manager",), users=_cust(db, ro), planning=False)
    notify(db, ev, _cust(db, ro), "offer.withdrawn", "An offered time is no longer available",
           f"{why}. The service desk will offer another time.", {"offer_id": o.id, "ro_id": o.ro_id,
                                                                    "href": "/customer"})
    _back_to_manager(db, o, f"Offer withdrawn ({why}). Choose another time for the customer.")
    return o


def _back_to_manager(db, o: SlotOffer, action: str):
    if not o.disruption_id:
        return
    d = db.get(Disruption, o.disruption_id)
    if d is not None and d.status in dsvc.OPEN:
        dsvc.set_status(db, d, "needs_intervention", owner="manager", next_action=action,
                        outcome={"kind": "intervention", "owner": "manager", "offer_id": o.id})


def respond(db: Session, actor: User, offer_id: int, *, decision: str, note: str = "", channel: str = "app") -> dict:
    """decision: accept | decline | other_time. Customer in the app, or the desk recording a phone answer."""
    o = db.scalars(select(SlotOffer).where(SlotOffer.id == offer_id).with_for_update()).one_or_none()
    if o is None:
        raise HTTPException(404, "Offer not found")
    ro = db.get(RepairOrder, o.ro_id)
    if actor.role == "customer":
        from ..models import Customer
        c = db.get(Customer, ro.customer_id)
        if c is None or c.user_id != actor.id:
            raise HTTPException(404, "Offer not found")
    elif actor.role != "manager" or actor.dealership_id != o.dealership_id:
        raise HTTPException(403, "Not allowed")
    if o.status == "accepted" and decision == "accept":
        return {**_offer_view(db, o), "repeated": True}     # double tap: one booking, one notification
    if o.status not in LIVE:
        raise HTTPException(409, {"code": f"OFFER_{o.status.upper()}",
                                  "message": {"expired": "This offer expired. The service desk will offer a new time.",
                                              "withdrawn": "This offer was withdrawn. A new time will be offered.",
                                              "declined": "You already declined this offer.",
                                              "other_time_requested": "You asked for another time; the desk will reply.",
                                              "failed": "That time was just taken. A new time will be offered."}
                                  .get(o.status, "This offer is closed.")})
    now = timeutil.now(db, o.dealership_id)
    if o.expires_at <= now:
        o.status = "expired"
        _back_to_manager(db, o, "Offer expired without a reply. Contact the customer or offer another time.")
        db.commit()
        raise HTTPException(409, {"code": "OFFER_EXPIRED", "message": "This offer expired. The service desk will "
                                                                      "offer a new time."})
    o.decided_by, o.decided_at, o.channel, o.response_note = actor.id, now, channel, note or None
    zone = _zone(db, o.dealership_id)
    who = "by phone (recorded by " + actor.name.split(" (")[0] + ")" if channel == "phone" else "in the app"
    if decision == "decline":
        o.status = "declined"
        _back_to_manager(db, o, f"Customer declined {o.date.strftime('%a %d %b')} {fmt_min(o.start_min)} {who}. "
                                "Contact the customer or offer another time.")
        _tell_manager(db, actor, o, "declined", note)
        return _offer_view(db, o)
    if decision == "other_time":
        o.status = "other_time_requested"
        _back_to_manager(db, o, f"Customer asked for another time {who}: {note or 'no preference given'}")
        _tell_manager(db, actor, o, "asked for another time", note)
        return _offer_view(db, o)
    if decision != "accept":
        raise HTTPException(422, "decision must be accept, decline or other_time")
    return _commit(db, actor, o, who, zone)


def _commit(db: Session, actor: User, o: SlotOffer, who: str, zone) -> dict:
    """Revalidate and book the whole visit on the offered date ONCE, then publish that date's schedule."""
    from . import schedule as ssvc
    ro = db.get(RepairOrder, o.ro_id)
    db.refresh(ro, with_for_update=True)
    o.status = "accepted"           # stop counting our own hold as a competitor during revalidation
    db.flush()
    again = find_slots(db, ro, from_date=o.date, days=1, limit=20, not_before_min=o.start_min)
    match = next((x for x in again["options"] if x["start"] == o.start_min and x["tech_id"] == o.tech_id), None)
    if match is None:
        o.status = "failed"
        _back_to_manager(db, o, "The accepted time was no longer free when the customer accepted (another booking "
                                "or leave took it). Offer another time.")
        db.commit()
        raise HTTPException(409, {"code": "SLOT_TAKEN", "message": "Sorry — that time was just taken. The service "
                                                                   "desk will offer you another time."})
    old_date = ro.date
    start_dt = timeutil.from_min(o.start_min, o.date, zone)
    ro.date = o.date
    ro.expected_arrival = timeutil.from_min(max(0, o.start_min - 15), o.date, zone)
    ro.promised_pickup = timeutil.from_min(o.finish_min, o.date, zone)   # customer consented to the new date
    ro.committed_pickup = ro.promised_pickup
    ro.revision += 1
    if ro.appointment_id:
        ap = db.get(Appointment, ro.appointment_id)
        if ap is not None:
            ap.date, ap.slot_start = o.date, start_dt
    for j in _remaining_jobs(db, ro):
        j.status = "unscheduled" if j.status != "paused" else j.status
        j.revision += 1
    db.flush()
    ctx = state.build(db, o.dealership_id, o.date)
    pub = {jid: a for jid, a in state.effective_published(ctx).items() if ctx.snap.jobs.get(jid) and
           ctx.snap.jobs[jid].ro_id != ro.id}
    for p in match["plan"]:
        pub[p["job_id"]] = Assignment(p["job_id"], p["tech_id"], p["bay_id"], p["start"], p["end"])
    _, ver0 = state.published(db, o.dealership_id, o.date)
    un = {k: v for k, v in (dict(ver0.unassigned) if ver0 else {}).items()
          if int(k) in ctx.snap.jobs and int(k) not in pub}
    booker = actor if actor.role == "manager" else _system_manager(db, o.dealership_id, actor, o)
    mine_ids = {int(x["job_id"]) for x in match["plan"]}
    p = ssvc.new_draft(db, booker, o.date, assignments=state.assignments_to_json(pub), unassigned=un,
                       label=f"Booking accepted {who}", kind="manual")
    other_bad = {int(v["job_id"]) for v in (p.validation or []) if v.get("job_id") and int(v["job_id"]) not in mine_ids}
    if other_bad and not any(v.get("job_id") and int(v["job_id"]) in mine_ids for v in p.validation):
        # other visits on that date were ALREADY broken by newer facts (e.g. approved leave): they stay with their own
        # open recovery case; this booking does not hide or "fix" them silently
        p.status = "superseded"
        for jid in other_bad:
            pub.pop(jid, None)
            msg = next(v["message"] for v in p.validation if v.get("job_id") and int(v["job_id"]) == jid)
            un[str(jid)] = f"Needs recovery: {msg}"
        p = ssvc.new_draft(db, booker, o.date, assignments=state.assignments_to_json(pub), unassigned=un,
                           label=f"Booking accepted {who}", kind="manual")
    if other_bad and not p.validation:
        # keep those visits VISIBLE: each gets an open intervention ("offer a new slot"), never a silent unassignment
        covered = set()
        for dd in db.scalars(select(Disruption).where(Disruption.dealership_id == o.dealership_id,
                                                      Disruption.date == o.date, Disruption.status.in_(dsvc.OPEN))):
            imp = dd.impact or {}
            covered |= {v.get("job_id") for v in imp.get("violations", [])}
            covered |= set(imp.get("affected_jobs") or []) | set(imp.get("unplanned_jobs") or [])
            covered |= set((dd.outcome or {}).get("open_job_ids") or [])
            if dd.condition_key and dd.condition_key.startswith("absence:"):
                tid = int(dd.condition_key.split(":")[1])     # the absent technician's own work is that case's job
                covered |= {jid for jid, a in state.effective_published(ctx).items() if a.tech_id == tid}
        for jid in other_bad:
            j = db.get(Job, jid)
            if j is None or jid in covered:      # an open case already shows this visit to the manager
                continue
            vis = people.visit(db, j.ro_id, zone)
            case = dsvc.raise_(db, dealership_id=o.dealership_id, date=o.date, family="tech_absence",
                               source=f"{vis['customer']} · {j.name}",
                               reason=f"{vis['customer']}'s {j.name} can no longer run as planned: {un[str(jid)][len('Needs recovery: '):]}",
                               condition_key=f"unplaced:{jid}:{o.date}", severity="high", planning=False,
                               entity={"ro_id": j.ro_id, "job_ids": [jid]}, actor=actor, owner="manager",
                               next_action=f"Offer {vis['customer'].split()[0]} a new slot or reassign the "
                                           f"{j.name.lower()}")
            dsvc.set_status(db, case, "needs_intervention", owner="manager", next_action=case.next_action,
                            resolution="Needs a new slot",
                            outcome={"kind": "intervention", "owner": "manager", "next_action": case.next_action,
                                     "open_job_ids": [jid]})
    if p.validation:
        db.rollback()
        o = db.get(SlotOffer, o.id)
        o.status = "failed"
        _back_to_manager(db, o, "The accepted time failed final validation. Offer another time.")
        db.commit()
        raise HTTPException(409, {"code": "SLOT_TAKEN", "message": "That time can no longer be booked. The service "
                                                                   "desk will offer another time.",
                                  "violations": [v["message"] for v in p.validation][:3]})
    if o.disruption_id:
        p.disruption_ids = [o.disruption_id]
    ver = ssvc.publish(db, booker, p.id, ctx.version,
                       f"{people.visit(db, ro.id, zone)['customer']} accepted {o.date.strftime('%a %d %b')} "
                       f"{fmt_min(o.start_min)} {who}")
    o.committed_version = ver.version
    # every other live suggestion for this visit is retired
    for other in db.scalars(select(SlotOffer).where(SlotOffer.ro_id == ro.id, SlotOffer.id != o.id,
                                                    SlotOffer.status.in_(LIVE))):
        other.status = "withdrawn"
    if o.disruption_id:
        d = db.get(Disruption, o.disruption_id)
        if d is not None and d.status in dsvc.OPEN:
            dsvc.close(db, d, kind="handled", label=f"Rebooked {o.date.strftime('%a %d %b')} {fmt_min(o.start_min)}, "
                                                   f"accepted {who}",
                       resolution=f"Customer accepted the new date {who}", actor=actor, version=ver.version)
    ev = emit(db, o.dealership_id, "offer.accepted", actor=actor, entity="slot_offer", entity_id=o.id,
              payload={"offer_id": o.id, "ro_id": ro.id, "date": str(o.date), "old_date": str(old_date)},
              roles=("manager", "technician"), users=_cust(db, ro), planning=False)
    notify(db, ev, _cust(db, ro), "offer.accepted", "Your new service time is booked",
           f"{o.date.strftime('%a %d %b')} — drop off by {fmt_min(max(0, o.start_min - 15))}, ready about "
           f"{fmt_min(o.finish_min)}.", {"offer_id": o.id, "ro_id": ro.id, "href": "/customer"})
    return _offer_view(db, o)


def _system_manager(db, did: int, actor: User, o: SlotOffer | None = None) -> User:
    """The customer consented; the version is published under the manager who made the offer (the reason line
    records that the customer accepted, and through which channel)."""
    m = db.get(User, o.created_by) if o is not None and o.created_by else None
    if m is None or m.role != "manager" or m.dealership_id != did:
        m = db.scalars(select(User).where(User.dealership_id == did, User.role == "manager", User.active.is_(True))
                       .order_by(User.id)).first()
    return m


def _tell_manager(db, actor, o, what, note):
    ro = db.get(RepairOrder, o.ro_id)
    zone = _zone(db, o.dealership_id)
    v = people.visit(db, ro.id, zone)
    ev = emit(db, o.dealership_id, f"offer.{what.split()[0]}", actor=actor, entity="slot_offer", entity_id=o.id,
              payload={"offer_id": o.id, "ro_id": ro.id}, roles=("manager",), planning=False)
    notify(db, ev, users_with_role(db, o.dealership_id, "manager"), "offer.reply",
           f"{v['customer']} {what}", note or f"Offer {o.date.strftime('%a %d %b')} {fmt_min(o.start_min)}",
           {"offer_id": o.id, "ro_id": ro.id, "href": f"/manager/appointments?ro={ro.id}"})


def expire_due(db: Session) -> int:
    n = 0
    for o in db.scalars(select(SlotOffer).where(SlotOffer.status.in_(LIVE)).with_for_update(skip_locked=True)):
        if o.expires_at <= timeutil.now(db, o.dealership_id):
            o.status = "expired"
            _back_to_manager(db, o, "Offer expired without a reply. Contact the customer or offer another time.")
            n += 1
    return n


def offers_for_ro(db, ro_id: int) -> list[dict]:
    return [_offer_view(db, o) for o in db.scalars(select(SlotOffer).where(SlotOffer.ro_id == ro_id)
                                                     .order_by(SlotOffer.id.desc()).limit(10))]


def view(db, o):
    return _offer_view(db, o)


def tech_name(db, tid):
    t = db.get(Technician, tid)
    return t.name if t else None
