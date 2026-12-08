"""Operational facts. Each action writes the fact, an audit event + outbox entry and any
disruption alert in ONE transaction. Facts are immediate; schedule assignments never change here."""
from __future__ import annotations

import datetime as dt
import math

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..events import emit, next_number, notify, users_with_role
from ..models import (Appointment, Attachment, Bay, Customer, Dealership, Finding, Job, JobPart, Part, PlanProposal, Quote,
                      QuoteItem, RepairOrder, ServiceCatalog, SupplierOffer, Technician, TechnicianAvailability,
                      TimeEntry, User, Vehicle)
from ..scheduling.core import fmt_min, inside_any, subtract
from . import disruptions as dsvc
from . import ledger
from . import state

LABOR_RATE_PAISE_PER_HOUR = 1200_00


def _zone(db, did):
    return timeutil.tz(db.get(Dealership, did))


def _now(db, did):
    return timeutil.now(db, did)


def _customer_user(db, ro: RepairOrder) -> list[int]:
    c = db.get(Customer, ro.customer_id)
    return [c.user_id] if c and c.user_id else []


def _tech_user(db, tech_id: int | None) -> list[int]:
    if not tech_id:
        return []
    t = db.get(Technician, tech_id)
    return [t.user_id] if t and t.user_id else []


def assigned_tech(db: Session, job: Job) -> int | None:
    ro = db.get(RepairOrder, job.ro_id)
    _, ver = state.published(db, job.dealership_id, ro.date)
    if not ver:
        return None
    a = state.assignments_from_json(ver.assignments).get(job.id)
    return a.tech_id if a else None


def published_assignment(db: Session, job: Job):
    ro = db.get(RepairOrder, job.ro_id)
    _, ver = state.published(db, job.dealership_id, ro.date)
    if not ver:
        return None
    return state.assignments_from_json(ver.assignments).get(job.id)


# ----------------------------------------------------------------------------- booking & capacity
SLOT_STEP = 15          # drop-off times are offered every 15 minutes across opening hours
SLOT_LEAD_MIN = 15      # earliest same-day drop-off: this many minutes from now
SLOT_DROPOFFS = 2       # max vehicle drop-offs per slot (service-desk check-in capacity)
CAPACITY_FACTOR = 0.85  # bookable share of qualified productive minutes


def _qualified_techs(db, did, s) -> list[Technician]:
    return [t for t in db.scalars(select(Technician).where(Technician.dealership_id == did, Technician.active.is_(True)))
            if int((t.skills or {}).get(s.required_skill, 0)) >= s.min_proficiency
            and (not s.certification or s.certification in (t.certifications or []))]


def _qualified_minutes(techs: list[Technician], after_min: int = 0) -> int:
    """Productive shift minutes of the qualified technicians, counting only time after `after_min` (for today)."""
    total = 0
    for t in techs:
        w = [(max(t.shift_start, after_min), t.shift_end)]
        if t.break_start is not None:
            w = subtract(w, (t.break_start, t.break_end))
        total += sum(max(0, e - s) for s, e in w)
    return total


def _booked_skill_minutes(db, did, date, skill) -> int:
    q = select(func.coalesce(func.sum(Job.est_minutes), 0)).join(RepairOrder, RepairOrder.id == Job.ro_id).where(
        RepairOrder.dealership_id == did, RepairOrder.date == date, RepairOrder.status != "cancelled",
        Job.required_skill == skill, Job.status.notin_(["deferred", "declined"]))
    return int(db.scalar(q) or 0)


def pickup_estimate(slot_start: dt.datetime, total_min: int, waiting: bool,
                    closes: dt.datetime | None = None) -> dt.datetime:
    """Provisional pickup promised at booking; the planner refines it once the job is placed on a technician.
    The buffer never pushes the promise past closing time (the work itself always fits before closing)."""
    t = slot_start + dt.timedelta(minutes=total_min + (30 if waiting else 60))
    if closes is not None:
        t = max(slot_start + dt.timedelta(minutes=total_min), min(t, closes))
    return t


def calendar_close(db, did, date) -> int:
    from . import calendar
    return calendar.day_hours(db.get(Dealership, did), date)[1]


def available_slots(db: Session, did: int, date: dt.date, service_ids: list[int]) -> list[dict]:
    """Drop-off times for a date. The customer chooses when to bring the car; the workshop works out the pickup.

    A time is offered when the work can still finish within opening hours that day, a qualified technician's shift
    covers it, the day still has qualified capacity, and the check-in desk is not full for that time."""
    zone = _zone(db, did)
    now = _now(db, did)
    services = [db.get(ServiceCatalog, i) for i in service_ids]
    if not services or any(s is None or s.dealership_id != did for s in services):
        raise HTTPException(422, "Unknown service")
    from . import calendar
    hours = calendar.day_hours(db.get(Dealership, did), date)
    if hours is None:
        return [{"start": None, "label": "Closed", "available": False, "remaining": 0,
                 "reason": "The workshop is closed on this date"}]
    today = timeutil.local_date(now, zone)
    now_min = timeutil.to_min(now, date, zone) if date == today else 0
    total_min = sum(s.duration_min for s in services)
    techs = {s.id: _qualified_techs(db, did, s) for s in services}
    day_reason = None
    for s in services:
        if not techs[s.id]:
            day_reason = f"No technician is qualified for {s.name}"
            break
        cap = _qualified_minutes(techs[s.id], now_min) * CAPACITY_FACTOR
        if _booked_skill_minutes(db, did, date, s.required_skill) + s.duration_min > cap:
            day_reason = f"Fully booked for {s.name} on this date"
            break
    counts = dict(db.execute(select(Appointment.slot_start, func.count()).where(
        Appointment.dealership_id == did, Appointment.date == date,
        Appointment.status.notin_(["cancelled", "no_show"])).group_by(Appointment.slot_start)).all())
    closes = timeutil.from_min(hours[1], date, zone)
    first = hours[0] + (-hours[0]) % SLOT_STEP
    last = hours[1] - total_min          # the work must fit before closing
    out = []
    for m in range(first, last + 1, SLOT_STEP):
        t = timeutil.from_min(m, date, zone)
        used = counts.get(t, 0)
        reason = day_reason
        if reason is None and t < now + dt.timedelta(minutes=SLOT_LEAD_MIN):
            reason = "This time has passed"
        if reason is None:
            for s in services:
                if not any(tc.shift_start <= m and tc.shift_end >= m + s.duration_min for tc in techs[s.id]):
                    reason = f"No qualified technician on shift for {s.name} at this time"
                    break
        if reason is None and used >= SLOT_DROPOFFS:
            reason = "Drop-off desk full at this time"
        ok = reason is None
        out.append({"start": t.isoformat(), "label": fmt_min(m), "available": ok,
                    "remaining": max(0, SLOT_DROPOFFS - used) if ok else 0, "reason": reason,
                    "pickup_label": timeutil.fmt_time(pickup_estimate(t, total_min, False, closes), zone),
                    "pickup_label_waiting": timeutil.fmt_time(pickup_estimate(t, total_min, True, closes), zone)})
    return out


def _create_ro_with_jobs(db, did, *, customer: Customer, vehicle: Vehicle, services: list[ServiceCatalog],
                         date: dt.date, expected_arrival: dt.datetime, promised: dt.datetime | None, waiting: bool,
                         concerns: str | None, priority: int, appointment: Appointment | None) -> RepairOrder:
    n = next_number(db, did, "ro")
    while db.scalar(select(RepairOrder.id).where(RepairOrder.dealership_id == did,
                                                 RepairOrder.number == f"RO-{2000 + n}")) is not None:
        n = next_number(db, did, "ro")     # never collide with practice-data numbers (e.g. RO-2101)
    ro = RepairOrder(dealership_id=did, number=f"RO-{2000 + n}", appointment_id=appointment.id if appointment else None,
                     customer_id=customer.id, vehicle_id=vehicle.id, date=date, expected_arrival=expected_arrival,
                     promised_pickup=promised, waiting=waiting, concerns=concerns)
    db.add(ro)
    db.flush()
    prev = None
    for s in services:
        jn = next_number(db, did, "job")
        while db.scalar(select(Job.id).where(Job.dealership_id == did, Job.code == f"J-{200 + jn}")) is not None:
            jn = next_number(db, did, "job")
        job = Job(dealership_id=did, code=f"J-{200 + jn}", ro_id=ro.id, service_id=s.id, name=s.name,
                  required_skill=s.required_skill, min_proficiency=s.min_proficiency, certification=s.certification,
                  bay_capability=s.bay_capability, est_minutes=s.duration_min, remaining_minutes=s.duration_min,
                  priority=priority, status="unscheduled", authorized=True, labor_paise=s.labor_paise)
        db.add(job)
        db.flush()
        for p in s.parts or []:
            part = db.scalars(select(Part).where(Part.dealership_id == did, Part.sku == p["sku"])).one_or_none()
            if part:
                db.add(JobPart(job_id=job.id, part_id=part.id, qty=int(p.get("qty", 1)), status="needed"))
        prev = job
    return ro


def estimate_paise(db, services: list[ServiceCatalog], tax_bp=1800) -> dict:
    labor = sum(s.labor_paise for s in services)
    parts = 0
    for s in services:
        for p in s.parts or []:
            part = db.scalars(select(Part).where(Part.dealership_id == s.dealership_id, Part.sku == p["sku"])).one_or_none()
            if part:
                parts += part.unit_price_paise * int(p.get("qty", 1))
    tax = ledger.round_half_up((labor + parts) * tax_bp, 10000)
    return {"labor_paise": labor, "parts_paise": parts, "tax_paise": tax, "total_paise": labor + parts + tax}


def book(db: Session, user: User, *, customer: Customer, vehicle_id: int, service_ids: list[int], slot_start: dt.datetime,
         waiting: bool, concerns: str | None, priority: int = 3) -> Appointment:
    did = customer.dealership_id
    zone = _zone(db, did)
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None or vehicle.customer_id != customer.id:
        raise HTTPException(404, "Vehicle not found")
    date = timeutil.local_date(slot_start, zone)
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7_000_000 + did * 1000 + date.toordinal() % 1000})
    slots = available_slots(db, did, date, service_ids)
    match = next((x for x in slots if dt.datetime.fromisoformat(x["start"]) == slot_start.astimezone(dt.timezone.utc)), None)
    if match is None or not match["available"]:
        raise HTTPException(409, f"Slot no longer available: {(match or {}).get('reason', 'invalid slot')}")
    services = [db.get(ServiceCatalog, i) for i in service_ids]
    total_min = sum(s.duration_min for s in services)
    promised = pickup_estimate(
        slot_start, total_min, waiting, timeutil.from_min(calendar_close(db, did, date), date, zone))
    est = estimate_paise(db, services)
    appt = Appointment(dealership_id=did, customer_id=customer.id, vehicle_id=vehicle.id, service_ids=service_ids,
                       date=date, slot_start=slot_start, status="booked", waiting=waiting, priority=priority,
                       promised_pickup=promised, concerns=concerns, created_by=user.id,
                       estimate_paise=est["total_paise"])
    db.add(appt)
    db.flush()
    ro = _create_ro_with_jobs(db, did, customer=customer, vehicle=vehicle, services=services, date=date,
                              expected_arrival=slot_start, promised=promised, waiting=waiting, concerns=concerns,
                              priority=priority, appointment=appt)
    ev = emit(db, did, "appointment.booked", actor=user, entity="appointment", entity_id=appt.id,
              payload={"appointment_id": appt.id, "ro_id": ro.id, "ro": ro.number, "date": str(date)},
              roles=("manager", "parts"), users=[customer.user_id] if customer.user_id else [])
    notify(db, ev, users_with_role(db, did, "manager"), "appointment.booked", f"New booking {ro.number}",
           f"{customer.name} – {', '.join(s.name for s in services)} at {timeutil.fmt_dt(slot_start, zone)}",
           {"ro_id": ro.id})
    if customer.user_id:
        notify(db, ev, [customer.user_id], "appointment.confirmed", "Booking confirmed",
               f"{', '.join(s.name for s in services)} on {timeutil.fmt_dt(slot_start, zone)}. "
               f"Estimated total ₹{est['total_paise'] / 100:,.2f} (incl. tax). Reference {ro.number}.",
               {"appointment_id": appt.id, "ro_id": ro.id}, channels=("in_app", "email", "sms"))
    return appt


def _appt_for_customer(db, customer: Customer, appt_id: int) -> Appointment:
    a = db.get(Appointment, appt_id)
    if a is None or a.customer_id != customer.id:
        raise HTTPException(404, "Appointment not found")
    return a


def _ro_of_appt(db, a: Appointment) -> RepairOrder | None:
    return db.scalars(select(RepairOrder).where(RepairOrder.appointment_id == a.id)).one_or_none()


def confirm_attendance(db, user, customer, appt_id):
    a = _appt_for_customer(db, customer, appt_id)
    if a.status not in ("booked",):
        raise HTTPException(409, f"Cannot confirm an appointment in status {a.status}")
    a.status = "confirmed"
    a.revision += 1
    emit(db, a.dealership_id, "appointment.confirmed", actor=user, entity="appointment", entity_id=a.id,
         entity_revision=a.revision, payload={"appointment_id": a.id}, roles=("manager",), users=[user.id])
    return a


def precheck(db, user, customer, appt_id, *, mileage: int | None, vin: str | None, phone: str | None,
             concerns: str | None):
    a = _appt_for_customer(db, customer, appt_id)
    if a.status not in ("booked", "confirmed", "prechecked"):
        raise HTTPException(409, f"Pre-check-in not possible in status {a.status}")
    a.precheck_mileage, a.precheck_vin = mileage, (vin or "").strip().upper() or None
    a.contact_phone = phone or a.contact_phone
    a.concerns = concerns if concerns is not None else a.concerns
    a.status = "prechecked"
    a.revision += 1
    ro = _ro_of_appt(db, a)
    if ro and concerns:
        ro.concerns = concerns
    ev = emit(db, a.dealership_id, "appointment.prechecked", actor=user, entity="appointment", entity_id=a.id,
              entity_revision=a.revision, payload={"appointment_id": a.id}, roles=("manager",), users=[user.id])
    notify(db, ev, users_with_role(db, a.dealership_id, "manager"), "appointment.prechecked",
           f"Pre-check-in received{' – ' + ro.number if ro else ''}",
           "Customer confirmed details (vehicle not yet arrived).", {"appointment_id": a.id})
    return a


def report_late(db, user, customer, appt_id, minutes: int):
    a = _appt_for_customer(db, customer, appt_id)
    if a.status in ("arrived", "cancelled", "no_show", "completed"):
        raise HTTPException(409, "Appointment not eligible")
    if not (5 <= minutes <= 240):
        raise HTTPException(422, "Late by 5–240 minutes")
    zone = _zone(db, a.dealership_id)
    a.late_eta = max(a.slot_start, _now(db, a.dealership_id)) + dt.timedelta(minutes=minutes)
    a.revision += 1
    ro = _ro_of_appt(db, a)
    if ro:
        ro.expected_arrival = a.late_eta
        ro.revision += 1
    ev = emit(db, a.dealership_id, "appointment.late", actor=user, entity="appointment", entity_id=a.id,
              entity_revision=a.revision, payload={"appointment_id": a.id, "eta": timeutil.fmt_time(a.late_eta, zone)},
              roles=("manager",), users=[user.id])
    if ro:
        dsvc.raise_(db, dealership_id=a.dealership_id, date=ro.date, family="appointment",
                    source=f"{customer.name} running late ({ro.number})",
                    reason=f"Customer expects to arrive at {timeutil.fmt_time(a.late_eta, zone)} ({minutes} min late)",
                    condition_key=f"late:{a.id}", severity="medium", entity={"ro_id": ro.id}, fact=ev, actor=user)
    return a


def cancel(db, user, appt: Appointment, reason: str):
    if appt.status in ("arrived", "cancelled", "no_show", "completed"):
        raise HTTPException(409, f"Cannot cancel an appointment in status {appt.status}")
    appt.status = "cancelled"
    appt.revision += 1
    ro = _ro_of_appt(db, appt)
    ev = emit(db, appt.dealership_id, "appointment.cancelled", actor=user, entity="appointment", entity_id=appt.id,
              entity_revision=appt.revision, payload={"appointment_id": appt.id, "reason": reason},
              roles=("manager", "parts"), users=[c for c in [db.get(Customer, appt.customer_id).user_id] if c])
    if ro:
        ro.status = "cancelled"
        ro.close_reason = reason
        for j in db.scalars(select(Job).where(Job.ro_id == ro.id)):
            if j.status in ("unscheduled", "scheduled"):
                j.status, j.defer_reason = "deferred", f"Appointment cancelled: {reason}"
                j.revision += 1
                _release_job_parts(db, j)
        ns = dsvc.open_for(db, ro.dealership_id, condition_key=f"noshow:{ro.id}")
        if ns is not None:     # the "has the car arrived?" question is answered: the visit is cancelled
            dsvc.close(db, ns, kind="handled", label="Visit cancelled",
                       resolution=f"Appointment cancelled by {user.name}: {reason}", actor=user)
        dsvc.raise_(db, dealership_id=appt.dealership_id, date=ro.date, family="appointment",
                    source=f"Cancellation {ro.number}", reason=f"Appointment cancelled ({reason}); capacity freed",
                    condition_key=f"cancel:{appt.id}", severity="low", entity={"ro_id": ro.id, "opportunity": True},
                    fact=ev, actor=user)
    return appt


def reschedule(db, user, customer, appt_id, new_slot: dt.datetime):
    a = _appt_for_customer(db, customer, appt_id)
    if a.status not in ("booked", "confirmed", "prechecked"):
        raise HTTPException(409, "Only upcoming appointments can be rescheduled")
    zone = _zone(db, a.dealership_id)
    date = timeutil.local_date(new_slot, zone)
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 7_000_000 + a.dealership_id * 1000 + date.toordinal() % 1000})
    slots = available_slots(db, a.dealership_id, date, list(a.service_ids))
    m = next((x for x in slots if dt.datetime.fromisoformat(x["start"]) == new_slot.astimezone(dt.timezone.utc)), None)
    if not m or not m["available"]:
        raise HTTPException(409, "Selected slot is not available")
    old_date = a.date
    shift = new_slot - a.slot_start
    a.slot_start, a.date = new_slot, date
    a.promised_pickup = a.promised_pickup + shift if a.promised_pickup else None
    a.revision += 1
    ro = _ro_of_appt(db, a)
    if ro:
        ro.date, ro.expected_arrival, ro.promised_pickup = date, new_slot, a.promised_pickup
        ro.committed_pickup = None
        ro.revision += 1
        for j in db.scalars(select(Job).where(Job.ro_id == ro.id)):
            if j.status == "scheduled":
                j.status = "unscheduled"
    ev = emit(db, a.dealership_id, "appointment.rescheduled", actor=user, entity="appointment", entity_id=a.id,
              entity_revision=a.revision, payload={"appointment_id": a.id}, roles=("manager",), users=[user.id])
    if ro:
        dsvc.raise_(db, dealership_id=a.dealership_id, date=old_date, family="appointment",
                    source=f"Reschedule {ro.number}", reason=f"Moved to {timeutil.fmt_dt(new_slot, zone)}",
                    condition_key=f"resched:{a.id}:{a.revision}", severity="low",
                    entity={"ro_id": ro.id, "opportunity": True}, fact=ev, actor=user)
    return a


def mark_arrived(db, user, ro: RepairOrder, *, vin: str, mileage: int, mileage_source: str = "odometer (staff)"):
    db.refresh(ro, with_for_update=True)   # serialise with the monitor, a duplicate submit or a stale tab
    if ro.arrived_at is not None:
        raise HTTPException(409, {"code": "ALREADY_ARRIVED", "message": "Vehicle already marked as arrived",
                                  "arrived_at": timeutil.fmt_time(ro.arrived_at, _zone(db, ro.dealership_id))})
    returning_after_no_show = ro.status == "cancelled" and (ro.close_reason or "").startswith("No-show")
    if ro.status == "cancelled" and not returning_after_no_show:
        raise HTTPException(409, "Repair order is cancelled")
    if returning_after_no_show:
        # the slot may already be reused: re-open the visit as a LATE ARRIVAL that needs a new feasible slot
        ro.status, ro.close_reason = "open", None
        for j in db.scalars(select(Job).where(Job.ro_id == ro.id, Job.status == "deferred",
                                              Job.defer_reason == "Customer no-show")):
            j.status, j.defer_reason = "unscheduled", None
            j.revision += 1
    zone = _zone(db, ro.dealership_id)
    now = _now(db, ro.dealership_id)
    v = db.get(Vehicle, ro.vehicle_id)
    appt = db.get(Appointment, ro.appointment_id) if ro.appointment_id else None
    ro.arrived_at, ro.verified_vin, ro.verified_mileage = now, vin.strip().upper(), int(mileage)
    ro.revision += 1
    if appt:
        appt.status = "arrived"
        appt.revision += 1
    mismatches = []
    if v.vin and ro.verified_vin != v.vin.upper():
        mismatches.append(f"VIN {ro.verified_vin} ≠ record {v.vin}")
    if appt and appt.precheck_vin and ro.verified_vin != appt.precheck_vin:
        mismatches.append(f"VIN differs from customer pre-check ({appt.precheck_vin})")
    if mileage < (v.mileage or 0):
        mismatches.append(f"Mileage {mileage:,} km is below last recorded {v.mileage:,} km")
    if appt and appt.precheck_mileage and abs(mileage - appt.precheck_mileage) > 500:
        mismatches.append(f"Mileage differs from customer pre-check ({appt.precheck_mileage:,} km)")
    ro.verification_status = "mismatch" if mismatches else "ok"
    if not mismatches:
        v.mileage = max(v.mileage or 0, int(mileage))
    ro.checkin_evidence = {**(ro.checkin_evidence or {}), "mileage_source": mileage_source,
                           "recorded_by": user.name, "at": now.isoformat()}
    ev = emit(db, ro.dealership_id, "vehicle.arrived", actor=user, entity="repair_order", entity_id=ro.id,
              entity_revision=ro.revision, payload={"ro_id": ro.id, "ro": ro.number, "at": timeutil.fmt_time(now, zone)},
              roles=("manager", "technician", "parts"), users=_customer_user(db, ro))
    # arrival settles the overdue-arrival case atomically (even when no schedule is published)
    ns = dsvc.open_for(db, ro.dealership_id, condition_key=f"noshow:{ro.id}")
    late_min = int((now - ro.expected_arrival).total_seconds() // 60) if ro.expected_arrival else 0
    if ns is not None:
        dsvc.close(db, ns, kind="handled", label=f"Vehicle arrived at {timeutil.fmt_time(now, zone)}",
                   resolution=f"Arrival recorded by {user.name} at {timeutil.fmt_time(now, zone)}", actor=user)
    # proposals that assumed this vehicle was absent are no longer valid
    for p in db.scalars(select(PlanProposal).where(PlanProposal.dealership_id == ro.dealership_id,
                                                   PlanProposal.date == ro.date,
                                                   PlanProposal.status == "ready")):
        if ns is not None and ns.id in (p.disruption_ids or []):
            p.status = "stale"
            p.metrics = {**(p.metrics or {}), "superseded_reason": [f"{ro.number} arrived at "
                                                                     f"{timeutil.fmt_time(now, zone)}"]}
    if returning_after_no_show or late_min > get_settings().no_show_grace_min:
        dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="late_arrival",
                    source=f"Late arrival {ro.number}",
                    reason=(f"Arrived {late_min} min after the booked time"
                            + (" after the no-show was confirmed; the original slot may be reused, so a new "
                               "feasible slot is needed" if returning_after_no_show else "")),
                    condition_key=f"late-arrival:{ro.id}", severity="medium",
                    entity={"ro_id": ro.id}, fact=ev, actor=user)
    if mismatches:
        dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="checkin_mismatch",
                    source=f"Check-in {ro.number}", reason="; ".join(mismatches), severity="medium",
                    condition_key=f"verify:{ro.id}", entity={"ro_id": ro.id, "mismatches": mismatches}, fact=ev,
                    planning=False, actor=user)
    return ro, mismatches


def resolve_verification(db, user, ro: RepairOrder, *, action: str, note: str, duration_delta: int = 0):
    """action: 'record_correct' (update vehicle record, no replan) | 'material_change' (job duration change -> planning)."""
    from ..models import Disruption
    if ro.verification_status != "mismatch":
        raise HTTPException(409, "No open verification issue")
    if not note.strip():
        raise HTTPException(422, "A note is required")
    v = db.get(Vehicle, ro.vehicle_id)
    d = db.scalars(select(Disruption).where(Disruption.condition_key == f"verify:{ro.id}",
                                            Disruption.status.in_(dsvc.OPEN))).one_or_none()
    if action == "record_correct":
        v.vin = ro.verified_vin
        v.mileage = ro.verified_mileage
        ro.verification_status = "resolved"
        ev = emit(db, ro.dealership_id, "checkin.verified", actor=user, entity="repair_order", entity_id=ro.id,
                  payload={"ro_id": ro.id, "note": note}, roles=("manager",), planning=False)
        if d:
            dsvc.set_status(db, d, "resolved", resolution=f"Verified, vehicle record corrected: {note}")
    elif action == "material_change":
        ro.verification_status = "resolved"
        v.vin, v.mileage = ro.verified_vin, ro.verified_mileage
        changed = []
        for j in db.scalars(select(Job).where(Job.ro_id == ro.id, Job.status.in_(["unscheduled", "scheduled"]))):
            j.est_minutes = max(5, j.est_minutes + duration_delta)
            j.remaining_minutes = max(5, j.remaining_minutes + duration_delta)
            j.revision += 1
            changed.append(j.code)
        ev = emit(db, ro.dealership_id, "checkin.correction", actor=user, entity="repair_order", entity_id=ro.id,
                  payload={"ro_id": ro.id, "note": note, "jobs": changed, "delta": duration_delta},
                  roles=("manager",))
        if d:
            dsvc.set_status(db, d, "resolved", resolution=f"Material change recorded: {note}")
        dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="checkin_mismatch",
                    source=f"Verified correction {ro.number}",
                    reason=f"Corrected vehicle details change job duration by {duration_delta:+d} min ({note})",
                    condition_key=f"verify-change:{ro.id}", severity="medium", entity={"ro_id": ro.id}, fact=ev,
                    actor=user)
    else:
        raise HTTPException(422, "Unknown action")
    return ro


def confirm_no_show(db, user, ro: RepairOrder, note: str):
    db.refresh(ro, with_for_update=True)   # a stale tab can never cancel a visit already marked arrived
    appt = db.get(Appointment, ro.appointment_id) if ro.appointment_id else None
    if ro.arrived_at is not None:
        raise HTTPException(409, {"code": "ALREADY_ARRIVED",
                                  "message": "This vehicle has already arrived, so it cannot be marked as a no-show."})
    if ro.status == "cancelled":
        raise HTTPException(409, "This visit is already closed")
    if appt:
        appt.status = "no_show"
        appt.revision += 1
    ro.status = "cancelled"
    ro.close_reason = f"No-show: {note}"
    for j in db.scalars(select(Job).where(Job.ro_id == ro.id)):
        if j.status in ("unscheduled", "scheduled"):
            j.status, j.defer_reason = "deferred", "Customer no-show"
            j.revision += 1
            _release_job_parts(db, j)
    ev = emit(db, ro.dealership_id, "appointment.no_show", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "ro": ro.number}, roles=("manager", "parts"), users=_customer_user(db, ro))
    from ..models import Disruption
    d = db.scalars(select(Disruption).where(Disruption.condition_key == f"noshow:{ro.id}",
                                            Disruption.status.in_(dsvc.OPEN))).one_or_none()
    if d:
        d.entity = {**(d.entity or {}), "opportunity": True, "ro_id": ro.id}
        d.status = "detected"
        d.outcome = {"kind": "analyzing"}
        d.reason = f"No-show confirmed for {ro.number}: slot freed – {note}"
        d.owner, d.next_action = "manager", None   # the arrival question is answered; only the freed slot remains
        d.updated_at = dt.datetime.now(dt.timezone.utc)
        d.facts = list(d.facts or []) + [{"event_id": str(ev.id), "type": ev.type, "reason": "No-show confirmed"}]
    else:
        dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="no_show", source=f"No-show {ro.number}",
                    reason=f"No-show confirmed: slot freed – {note}", condition_key=f"noshow:{ro.id}", severity="low",
                    entity={"ro_id": ro.id, "opportunity": True}, fact=ev, actor=user)
    return ro


def walk_in(db, user, *, customer: Customer, vehicle: Vehicle, service_ids: list[int], waiting: bool,
            promised_pickup: dt.datetime | None, concerns: str | None, priority: int = 5) -> RepairOrder:
    did = user.dealership_id
    zone = _zone(db, did)
    now = _now(db, did)
    services = [db.get(ServiceCatalog, i) for i in service_ids]
    if not services or any(s is None for s in services):
        raise HTTPException(422, "Unknown service")
    total = sum(s.duration_min for s in services)
    promised = promised_pickup or now + dt.timedelta(minutes=total + 45)
    date = timeutil.local_date(now, zone)
    appt = Appointment(dealership_id=did, customer_id=customer.id, vehicle_id=vehicle.id, service_ids=service_ids,
                       date=date, slot_start=now, status="arrived", waiting=waiting, priority=priority,
                       promised_pickup=promised, concerns=concerns, walk_in=True, created_by=user.id,
                       estimate_paise=estimate_paise(db, services)["total_paise"])
    db.add(appt)
    db.flush()
    ro = _create_ro_with_jobs(db, did, customer=customer, vehicle=vehicle, services=services, date=date,
                              expected_arrival=now, promised=promised, waiting=waiting, concerns=concerns,
                              priority=priority, appointment=appt)
    ro.arrived_at = now
    ro.verified_vin, ro.verified_mileage, ro.verification_status = vehicle.vin, vehicle.mileage, "ok"
    ev = emit(db, did, "ro.walk_in", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "ro": ro.number}, roles=("manager", "parts"),
              users=[customer.user_id] if customer.user_id else [])
    dsvc.raise_(db, dealership_id=did, date=date, family="walk_in", source=f"Urgent walk-in {ro.number}",
                reason=f"{customer.name}'s {vehicle.make} {vehicle.model}: {', '.join(s.name for s in services)}"
                       f"{' (customer waiting)' if waiting else ''}; promised {timeutil.fmt_time(promised, zone)}",
                condition_key=f"walkin:{ro.id}", severity="high", entity={"ro_id": ro.id}, fact=ev, actor=user)
    if customer.user_id:
        notify(db, ev, [customer.user_id], "appointment.confirmed", f"Checked in: {ro.number}",
               f"Your {vehicle.make} {vehicle.model} is checked in. We will confirm a pickup time shortly.",
               {"ro_id": ro.id})
    return ro


# ----------------------------------------------------------------------------- technician job actions
def _open_entry(db, tech_id) -> TimeEntry | None:
    return db.scalars(select(TimeEntry).where(TimeEntry.technician_id == tech_id, TimeEntry.ended_at.is_(None))).one_or_none()


def _remaining_now(job: Job, now: dt.datetime) -> int:
    if job.status == "active" and job.remaining_at:
        el = int((now - job.remaining_at).total_seconds() // 60)
        return max(1, job.remaining_minutes - max(0, el))
    return job.remaining_minutes


def _tech_available_now(db, tech: Technician, now_min: int, date) -> bool:
    wins = [(tech.shift_start, tech.shift_end)]
    if tech.break_start is not None:
        wins = subtract(wins, (tech.break_start, tech.break_end))
    for av in db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.technician_id == tech.id,
                                                              TechnicianAvailability.date == date,
                                                              TechnicianAvailability.active.is_(True))):
        wins = subtract(wins, (av.start_min, av.end_min))
    return inside_any((now_min, now_min + 1), wins)


def start_job(db, user, tech: Technician, job: Job):
    db.execute(select(Job).where(Job.id == job.id).with_for_update())
    db.refresh(job)
    now = _now(db, job.dealership_id)
    zone = _zone(db, job.dealership_id)
    ro = db.get(RepairOrder, job.ro_id)
    pa = published_assignment(db, job)
    problems = []
    if job.status not in ("scheduled", "paused"):
        problems.append(f"Job is {job.status}")
    if pa is None or pa.tech_id != tech.id:
        problems.append("Job is not in your published queue")
    if not job.authorized:
        problems.append("Work not authorized by customer")
    if ro.arrived_at is None:
        problems.append("Vehicle has not arrived (check-in not verified)")
    if ro.verification_status == "mismatch":
        problems.append("Check-in verification pending (VIN/mileage mismatch)")
    if job.depends_on_job_id:
        dep = db.get(Job, job.depends_on_job_id)
        if dep and dep.status != "completed":
            problems.append(f"Prerequisite {dep.code} not completed")
    jps = list(db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id).where(JobPart.job_id == job.id)))
    for jp, p in jps:
        if jp.status in ("reserved", "issued"):
            continue
        if jp.status == "needed" and p.on_hand - p.reserved >= jp.qty:
            continue  # physically on shelf; reserved on start
        problems.append(f"Part not physically available: {p.name} ({jp.status})")
    if not _tech_available_now(db, tech, timeutil.to_min(now, ro.date, zone), ro.date):
        problems.append("You are not within an available shift window (break/absence)")
    if _open_entry(db, tech.id) is not None:
        problems.append("You already have an active clock; pause or complete it first")
    if problems:
        raise HTTPException(409, {"code": "START_BLOCKED", "message": "Cannot start job", "reasons": problems})
    for jp, p in jps:
        if jp.status == "needed":
            reserve_part(db, user, jp, auto=True)
        if jp.status in ("reserved",):
            issue_part(db, user, jp, auto=True)
    db.add(TimeEntry(job_id=job.id, technician_id=tech.id, started_at=now))
    first = job.actual_start is None
    job.actual_start = job.actual_start or now
    job.status = "active"
    job.remaining_at = now
    job.last_tech_id = tech.id
    job.prep_state = None
    job.revision += 1
    if ro.bay_hold_id:
        ro.bay_hold_id, ro.bay_hold_reason = None, None   # work resumes on the vehicle: the hold becomes active work
    if ro.status == "open":
        ro.status = "active"
    emit(db, job.dealership_id, "job.started" if first else "job.resumed", actor=user, entity="job", entity_id=job.id,
         entity_revision=job.revision, payload={"job_id": job.id, "job": job.code, "ro_id": ro.id},
         roles=("manager",), users=[user.id], planning=False)
    return job


def _close_clock(db, job, now, reason):
    te = db.scalars(select(TimeEntry).where(TimeEntry.job_id == job.id, TimeEntry.ended_at.is_(None))).one_or_none()
    if te:
        te.ended_at, te.end_reason = now, reason


def pause_job(db, user, tech: Technician | None, job: Job, reason: str, *, planning_fact: bool = True):
    if job.status != "active":
        raise HTTPException(409, "Job is not active")
    now = _now(db, job.dealership_id)
    job.remaining_minutes = _remaining_now(job, now)
    job.remaining_at = None
    _close_clock(db, job, now, "pause")
    job.status, job.pause_reason = "paused", reason
    job.revision += 1
    ev = emit(db, job.dealership_id, "job.paused", actor=user, entity="job", entity_id=job.id,
              entity_revision=job.revision, payload={"job_id": job.id, "job": job.code, "reason": reason},
              roles=("manager",), users=[user.id], planning=planning_fact)
    return ev


def complete_job(db, user, tech: Technician, job: Job, note: str | None = None):
    if job.status != "active":
        raise HTTPException(409, "Only active work can be completed")
    te = _open_entry(db, tech.id)
    if te is None or te.job_id != job.id:
        raise HTTPException(409, "Job is not clocked by you")
    now = _now(db, job.dealership_id)
    zone = _zone(db, job.dealership_id)
    ro = db.get(RepairOrder, job.ro_id)
    pa = published_assignment(db, job)
    _close_clock(db, job, now, "complete")
    job.status, job.actual_end, job.remaining_minutes, job.remaining_at = "completed", now, 0, None
    job.revision += 1
    end_min = timeutil.to_min(now, ro.date, zone)
    early_by = (pa.end - end_min) if pa else 0
    ev = emit(db, job.dealership_id, "job.completed", actor=user, entity="job", entity_id=job.id,
              entity_revision=job.revision,
              payload={"job_id": job.id, "job": job.code, "ro_id": ro.id, "early_by": early_by},
              roles=("manager",), users=[user.id], planning=early_by >= 10)
    if early_by >= 10:
        dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="duration",
                    source=f"{tech.name} finished {job.code} early",
                    reason=f"{job.code} completed {early_by} min ahead of plan; capacity reclaimed",
                    condition_key=f"early:{job.id}", severity="low",
                    entity={"job_id": job.id, "opportunity": True}, fact=ev, actor=user)
    # all work done? manager is told the RO is ready for QC
    remaining = db.scalar(select(func.count()).select_from(Job).where(
        Job.ro_id == ro.id, Job.status.in_(["unscheduled", "scheduled", "active", "paused", "pending_auth"])))
    if remaining == 0:
        rev = emit(db, job.dealership_id, "ro.work_complete", actor=user, entity="repair_order", entity_id=ro.id,
                   payload={"ro_id": ro.id, "ro": ro.number}, roles=("manager",), planning=False)
        notify(db, rev, users_with_role(db, job.dealership_id, "manager"), "ro.work_complete",
               f"{ro.number}: all work completed", "Run the quality check and mark ready for pickup.", {"ro_id": ro.id})
    return job


def report_duration(db, user, tech: Technician, job: Job, *, add_minutes: int | None = None,
                    remaining_minutes: int | None = None, note: str = ""):
    if job.status not in ("active", "paused", "scheduled"):
        raise HTTPException(409, "Job is not in progress")
    if job.status in ("active", "paused") and job.last_tech_id != tech.id:
        raise HTTPException(403, "Not your job")
    if job.status == "scheduled" and (published_assignment(db, job) or None) and published_assignment(db, job).tech_id != tech.id:
        raise HTTPException(403, "Not your job")
    now = _now(db, job.dealership_id)
    zone = _zone(db, job.dealership_id)
    ro = db.get(RepairOrder, job.ro_id)
    cur = _remaining_now(job, now)
    if remaining_minutes is not None:
        new = int(remaining_minutes)
    else:
        new = cur + int(add_minutes or 0)
    if new < 1 or new > 600:
        raise HTTPException(422, "Remaining duration must be 1–600 minutes")
    job.remaining_minutes = new
    job.remaining_at = now if job.status == "active" else None
    job.revision += 1
    delta = new - cur
    kind = "job.overrun" if delta > 0 else "job.duration_revised"
    ev = emit(db, job.dealership_id, kind, actor=user, entity="job", entity_id=job.id, entity_revision=job.revision,
              payload={"job_id": job.id, "job": job.code, "delta": delta, "remaining": new, "note": note},
              roles=("manager",), users=[user.id])
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="duration",
                source=f"{tech.name}: {job.code} {'running late' if delta > 0 else 'revised estimate'}",
                reason=f"{job.code} remaining time {cur} → {new} min ({delta:+d}){(': ' + note) if note else ''}",
                condition_key=f"duration:{job.id}", severity="high" if delta >= 30 else "medium",
                entity={"job_id": job.id, "opportunity": delta < 0}, fact=ev, actor=user)
    return job


def report_part_issue(db, user, tech: Technician, job: Job, note: str, *, vehicle_immobilised: bool = True):
    jps = list(db.scalars(select(JobPart).where(JobPart.job_id == job.id)))
    ro = db.get(RepairOrder, job.ro_id)
    if job.status == "active" and vehicle_immobilised and job.bay_capability == "lift":
        pa = published_assignment(db, job)
        if pa is not None:
            ro.bay_hold_id = pa.bay_id
            ro.bay_hold_reason = f"Vehicle on lift (dismantled), waiting for part: {note}"
    if job.status == "active":
        pause_job(db, user, tech, job, f"Waiting for part: {note}", planning_fact=False)
    for jp in jps:
        if jp.status in ("needed", "reserved", "ordered"):
            if jp.status == "reserved":
                _release_jp(db, jp)
            jp.status, jp.note = "problem", f"Technician: {note}"
            jp.revision += 1
    ev = emit(db, job.dealership_id, "part.problem", actor=user, entity="job", entity_id=job.id,
              payload={"job_id": job.id, "job": job.code, "note": note}, roles=("manager", "parts"), users=[user.id])
    notify(db, ev, users_with_role(db, job.dealership_id, "parts"), "part.request",
           f"Part issue on {job.code}", note, {"job_id": job.id})
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="parts",
                source=f"{tech.name} reports missing/wrong part on {job.code}", reason=note,
                condition_key=f"parts:{job.id}", severity="high", entity={"job_id": job.id}, fact=ev, actor=user)
    return job


def report_availability(db, user, tech: Technician, *, kind: str, minutes: int | None = None,
                        until_min: int | None = None, reason: str = ""):
    """kind: emergency_absence | break_extension | return_to_work"""
    now = _now(db, tech.dealership_id)
    zone = _zone(db, tech.dealership_id)
    date = timeutil.local_date(now, zone)
    nm = timeutil.to_min(now, date, zone)
    if kind == "return_to_work":
        n = 0
        for av in db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.technician_id == tech.id,
                                                                  TechnicianAvailability.date == date,
                                                                  TechnicianAvailability.active.is_(True))):
            if av.end_min > nm:
                if av.start_min >= nm:
                    av.active = False
                else:
                    av.end_min = nm
                n += 1
        if n == 0 and tech.operational_status != "unavailable":
            raise HTTPException(409, "No active absence to end")
        tech.operational_status, tech.unavailable_since = "available", None
        ev = emit(db, tech.dealership_id, "technician.returned", actor=user, entity="technician", entity_id=tech.id,
                  payload={"technician_id": tech.id, "name": tech.name}, roles=("manager",), users=[user.id])
        dsvc.raise_(db, dealership_id=tech.dealership_id, date=date, family="tech_absence",
                    source=f"{tech.name} returned to work", reason=f"{tech.name} available again from {fmt_min(nm)}",
                    condition_key=f"absence:{tech.id}:{date}", severity="low",
                    entity={"technician_id": tech.id, "opportunity": True}, fact=ev, actor=user)
        return None
    if kind == "break_extension":
        mins = int(minutes or 15)
        if not 5 <= mins <= 120:
            raise HTTPException(422, "Break extension 5–120 minutes")
        start = tech.break_end if tech.break_start is not None and tech.break_start <= nm <= (tech.break_end or 0) else nm
        av = TechnicianAvailability(technician_id=tech.id, date=date, start_min=start, end_min=start + mins,
                                    kind="break_extension", reason=reason or f"Break extended {mins} min",
                                    created_by=user.id)
        label = f"break extended by {mins} min ({fmt_min(start)}–{fmt_min(start + mins)})"
        etype = "technician.break_extended"
    elif kind == "emergency_absence":
        end = int(until_min) if until_min else tech.shift_end
        if end <= nm:
            raise HTTPException(422, "Absence must end in the future")
        av = TechnicianAvailability(technician_id=tech.id, date=date, start_min=nm, end_min=end,
                                    kind="emergency_absence", reason=reason or "Emergency absence", created_by=user.id)
        label = f"emergency absence {fmt_min(nm)}–{fmt_min(end)}"
        etype = "technician.absent"
    else:
        raise HTTPException(422, "Unknown availability kind")
    db.add(av)
    db.flush()
    return _apply_absence(db, user, tech, av, label, etype, reason or kind)


def _apply_absence(db, user, tech: Technician, av: TechnicianAvailability, label: str, etype: str, reason: str):
    """Shared by the technician's 'My availability' and the manager's 'Team & Bays' leave, so both entry points
    record the same operational facts: absence interval, paused active work (actual time kept), and an explicit
    handoff decision for non-interruptible work."""
    now = _now(db, tech.dealership_id)
    zone = _zone(db, tech.dealership_id)
    today = timeutil.local_date(now, zone)
    nm = timeutil.to_min(now, av.date, zone)
    escalate, paused = [], []
    if av.date == today and av.start_min <= nm < av.end_min:
        for j in db.scalars(select(Job).where(Job.last_tech_id == tech.id, Job.status == "active")).all():
            pause_job(db, user, tech, j, f"Technician unavailable: {label}", planning_fact=False)
            paused.append(j.code)
            if not j.interruptible:
                escalate.append(j.code)
    ev = emit(db, tech.dealership_id, etype, actor=user, entity="technician", entity_id=tech.id,
              payload={"technician_id": tech.id, "name": tech.name, "label": label, "paused": paused},
              roles=("manager",), users=[tech.user_id] if tech.user_id else [])
    nxt = ("Decide the handoff for " + ", ".join(escalate) + ": authorise a qualified technician to continue, or keep "
           "the vehicle on the lift until " + tech.name.split()[0] + " returns") if escalate else None
    dsvc.raise_(db, dealership_id=tech.dealership_id, date=av.date, family="tech_absence",
                source=f"{tech.name}: {label}",
                reason=f"{tech.name} unavailable ({reason}). " +
                       (f"Paused safely with time recorded: {', '.join(paused)}. " if paused else "") +
                       (f"Started work that needs a handoff decision: {', '.join(escalate)}." if escalate else ""),
                condition_key=f"absence:{tech.id}:{av.date}", severity="critical" if escalate else "high",
                entity={"technician_id": tech.id, "escalate": escalate, "paused": paused,
                        "handoff_job_ids": [j.id for j in db.scalars(select(Job).where(Job.code.in_(escalate or ["-"]),
                                                                               Job.dealership_id == tech.dealership_id))]},
                fact=ev, actor=user, owner="manager" if escalate else None, next_action=nxt)
    return av


def decide_handoff(db, user, job: Job, *, authorize: bool, keep_on_lift: bool, note: str):
    """Manager's explicit disposition for started, non-interruptible work whose technician left."""
    if job.status != "paused":
        raise HTTPException(409, "Only paused work needs a handoff decision")
    ro = db.get(RepairOrder, job.ro_id)
    if authorize:
        job.interruptible = True            # a qualified technician may continue (planner may reassign it)
        job.pause_reason = f"Handoff authorised by {user.name}: {note}"
    elif keep_on_lift:
        pa = published_assignment(db, job)
        if pa is not None and job.bay_capability == "lift":
            ro.bay_hold_id, ro.bay_hold_reason = pa.bay_id, f"Partly dismantled, waiting for original technician: {note}"
        job.pause_reason = f"Kept for original technician: {note}"
    job.revision += 1
    ev = emit(db, job.dealership_id, "job.handoff_decided", actor=user, entity="job", entity_id=job.id,
              payload={"job_id": job.id, "job": job.code, "authorize": authorize, "keep_on_lift": keep_on_lift},
              roles=("manager",))
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="tech_absence",
                source=f"Handoff decision for {job.code}", reason=("Handoff authorised" if authorize else
                                                                    "Kept for original technician") + f": {note}",
                condition_key=f"handoff:{job.id}:{job.revision}", severity="medium",
                entity={"job_id": job.id, "opportunity": True}, fact=ev, actor=user)
    return job


def manager_set_availability(db, user, tech: Technician, date: dt.date, start_min: int, end_min: int, reason: str):
    if end_min <= start_min:
        raise HTTPException(422, "End must be after start")
    av = TechnicianAvailability(technician_id=tech.id, date=date, start_min=start_min, end_min=end_min, kind="leave",
                                reason=reason, created_by=user.id)
    db.add(av)
    db.flush()
    return _apply_absence(db, user, tech, av, f"leave {fmt_min(start_min)}–{fmt_min(end_min)}", "technician.absent",
                          reason)


# ----------------------------------------------------------------------------- parts
def _lock_part(db, part_id) -> Part:
    return db.scalars(select(Part).where(Part.id == part_id).with_for_update()).one()


def _release_jp(db, jp: JobPart):
    p = _lock_part(db, jp.part_id)
    p.reserved -= jp.qty
    jp.status = "needed"


def _release_job_parts(db, job: Job):
    for jp in db.scalars(select(JobPart).where(JobPart.job_id == job.id, JobPart.status == "reserved")):
        _release_jp(db, jp)


def get_jp(db, did, jp_id) -> JobPart:
    jp = db.get(JobPart, jp_id)
    if jp is None or db.get(Job, jp.job_id).dealership_id != did:
        raise HTTPException(404, "Part request not found")
    return jp


def reserve_part(db, user, jp: JobPart, auto=False):
    db.execute(select(JobPart).where(JobPart.id == jp.id).with_for_update())
    db.refresh(jp)
    if jp.status == "reserved":
        if auto:
            return jp
        raise HTTPException(409, "Already reserved")
    if jp.status not in ("needed", "problem"):
        raise HTTPException(409, f"Cannot reserve a part in status {jp.status}")
    p = _lock_part(db, jp.part_id)
    if p.on_hand - p.reserved < jp.qty:
        raise HTTPException(409, f"Insufficient stock: {p.on_hand - p.reserved} available, {jp.qty} required")
    p.reserved += jp.qty
    jp.status, jp.note = "reserved", None
    jp.revision += 1
    if not auto:
        job = db.get(Job, jp.job_id)
        emit(db, job.dealership_id, "part.reserved", actor=user, entity="job_part", entity_id=jp.id,
             entity_revision=jp.revision, payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code,
                                                   "part": p.name}, roles=("manager", "parts"), planning=False)
    return jp


def release_part(db, user, jp: JobPart):
    if jp.status != "reserved":
        raise HTTPException(409, "Part is not reserved")
    _release_jp(db, jp)
    jp.revision += 1
    job = db.get(Job, jp.job_id)
    emit(db, job.dealership_id, "part.released", actor=user, entity="job_part", entity_id=jp.id,
         payload={"job_part_id": jp.id, "job_id": job.id}, roles=("manager", "parts"), planning=False)
    return jp


def issue_part(db, user, jp: JobPart, auto=False):
    if jp.status != "reserved":
        raise HTTPException(409, "Only reserved parts can be issued")
    p = _lock_part(db, jp.part_id)
    p.on_hand -= jp.qty
    p.reserved -= jp.qty
    jp.status = "issued"
    jp.revision += 1
    job = db.get(Job, jp.job_id)
    ledger.post_cogs(db, job.dealership_id, jp, p)
    emit(db, job.dealership_id, "part.issued", actor=user, entity="job_part", entity_id=jp.id,
         payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code, "part": p.name},
         roles=("manager", "parts"), planning=False)
    return jp


def release_bay_hold(db, user, ro: RepairOrder, note: str):
    """The vehicle can safely leave the lift (reassembled / moved to parking): the bay becomes available again."""
    if not ro.bay_hold_id:
        raise HTTPException(409, "This vehicle is not holding a bay")
    bay = db.get(Bay, ro.bay_hold_id)
    ro.bay_hold_id, ro.bay_hold_reason = None, None
    ro.revision += 1
    ev = emit(db, ro.dealership_id, "bay.released", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "bay": bay.code if bay else None, "note": note}, roles=("manager",))
    dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="manual",
                source=f"Bay {bay.code if bay else ''} released by {ro.number}",
                reason=f"{ro.number} moved off bay {bay.code if bay else ''}: {note}. The bay is free for other work.",
                condition_key=f"bay-release:{ro.id}:{ro.revision}", severity="low",
                entity={"ro_id": ro.id, "opportunity": True}, fact=ev, actor=user)
    return ro


def mark_delayed(db, user, jp: JobPart, eta: dt.datetime | None, note: str):
    if jp.status in ("issued",):
        raise HTTPException(409, "Part already issued")
    job = db.get(Job, jp.job_id)
    ro = db.get(RepairOrder, job.ro_id)
    zone = _zone(db, job.dealership_id)
    now = _now(db, job.dealership_id)
    if eta is not None and eta <= now:
        raise HTTPException(422, "Revised ETA must be in the future")
    if jp.status == "reserved":
        _release_jp(db, jp)
    jp.status, jp.eta, jp.note = "delayed", eta, note
    jp.revision += 1
    p = db.get(Part, jp.part_id)
    ev = emit(db, job.dealership_id, "part.delayed", actor=user, entity="job_part", entity_id=jp.id,
              entity_revision=jp.revision,
              payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code, "part": p.name,
                       "eta": timeutil.fmt_dt(eta, zone) if eta else None},
              roles=("manager", "parts"), users=_tech_user(db, assigned_tech(db, job)))
    t_users = _tech_user(db, assigned_tech(db, job))
    if t_users:
        notify(db, ev, t_users, "job.blocked", f"{job.code} blocked: part delayed",
               f"{p.name} now expected {timeutil.fmt_dt(eta, zone) if eta else '(no ETA)'}. Do not start until received.",
               {"job_id": job.id})
    _close_parts_task(db, user, jp, f"Revised ETA {timeutil.fmt_dt(eta, zone) if eta else '(none)'} entered by "
                                    f"{user.name.split(' (')[0]}")
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="parts",
                source=f"Parts counter: {p.name} delayed ({job.code}, {ro.number})",
                reason=f"{p.name} for {job.code} now expected {timeutil.fmt_dt(eta, zone) if eta else 'with no ETA'}"
                       f"{(' – ' + note) if note else ''}",
                condition_key=f"parts:{job.id}", severity="high", entity={"job_id": job.id, "job_part_id": jp.id},
                fact=ev, actor=user)
    return jp


def _close_parts_task(db, user, jp: JobPart, label: str) -> bool:
    d = dsvc.open_for(db, jp.job_id and db.get(Job, jp.job_id).dealership_id, condition_key=f"parts-eta:{jp.id}")
    if d is None:
        return False
    dsvc.close(db, d, kind="handled", label=label, resolution=label, actor=user)
    return True


def mark_received(db, user, jp: JobPart):
    if jp.status not in ("ordered", "delayed", "problem", "needed"):
        raise HTTPException(409, f"Cannot receive a part in status {jp.status}")
    job = db.get(Job, jp.job_id)
    ro = db.get(RepairOrder, job.ro_id)
    zone = _zone(db, job.dealership_id)
    now = _now(db, job.dealership_id)
    p = _lock_part(db, jp.part_id)
    was_eta = jp.eta
    p.on_hand += jp.qty
    p.reserved += jp.qty
    ledger.post_inventory_receipt(db, job.dealership_id, jp, p)
    jp.status, jp.eta, jp.note = "reserved", None, f"Received {timeutil.fmt_time(now, zone)}"
    jp.revision += 1
    early = was_eta is not None and was_eta > now + dt.timedelta(minutes=5)
    ev = emit(db, job.dealership_id, "part.received", actor=user, entity="job_part", entity_id=jp.id,
              entity_revision=jp.revision, payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code,
                                                    "part": p.name, "early": early},
              roles=("manager", "parts"), users=_tech_user(db, assigned_tech(db, job)), planning=True)
    t_users = _tech_user(db, assigned_tech(db, job))
    if t_users:
        notify(db, ev, t_users, "job.unblocked", f"{job.code}: part received", f"{p.name} is reserved for your job.",
               {"job_id": job.id})
    from ..models import Disruption
    overdue = _close_parts_task(db, user, jp, f"Received at {timeutil.fmt_time(now, zone)} "
                                              f"(confirmed by {user.name.split(' (')[0]})")
    open_d = db.scalars(select(Disruption).where(Disruption.condition_key == f"parts:{job.id}",
                                                 Disruption.status.in_(dsvc.OPEN))).one_or_none()
    if early or open_d or overdue:
        dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="parts",
                    source=f"Parts counter: {p.name} received ({job.code})",
                    reason=f"{p.name} received {timeutil.fmt_time(now, zone)}" +
                           (f", {int((was_eta - now).total_seconds() // 60)} min before ETA" if early else ""),
                    condition_key=f"parts:{job.id}", severity="low",
                    entity={"job_id": job.id, "opportunity": True}, fact=ev, actor=user)
    return jp


def report_part_problem(db, user, jp: JobPart, note: str):
    job = db.get(Job, jp.job_id)
    ro = db.get(RepairOrder, job.ro_id)
    if jp.status == "issued":
        raise HTTPException(409, "Part already issued; return it first")
    if jp.status == "reserved":
        _release_jp(db, jp)
    jp.status, jp.note, jp.eta = "problem", note, None
    jp.revision += 1
    p = db.get(Part, jp.part_id)
    ev = emit(db, job.dealership_id, "part.problem", actor=user, entity="job_part", entity_id=jp.id,
              payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code, "note": note},
              roles=("manager", "parts"), users=_tech_user(db, assigned_tech(db, job)))
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="parts",
                source=f"Incorrect/damaged part: {p.name} ({job.code})", reason=note, condition_key=f"parts:{job.id}",
                severity="high", entity={"job_id": job.id}, fact=ev, actor=user)
    return jp


DELAY_PENALTY_PAISE_PER_HOUR = 1000_00  # configurable expected-delay penalty used for ranking


def sourcing_options(db, user, jp: JobPart) -> dict:
    job = db.get(Job, jp.job_id)
    ro = db.get(RepairOrder, job.ro_id)
    zone = _zone(db, job.dealership_id)
    now = _now(db, job.dealership_id)
    p = db.get(Part, jp.part_id)
    pa = published_assignment(db, job)
    nm = timeutil.to_min(now, ro.date, zone)
    req_by = pa.start if pa else nm
    promise = timeutil.to_min(ro.promised_pickup, ro.date, zone) if ro.promised_pickup else None
    opts = []
    if p.on_hand - p.reserved >= jp.qty:
        opts.append({"offer_id": None, "supplier": "Own stock", "kind": "stock", "eta_min": nm, "eta_label": "Now",
                     "unit_price_paise": p.unit_price_paise, "delivery_paise": 0, "reliability": 1.0,
                     "secured": True})
    for o in db.scalars(select(SupplierOffer).where(SupplierOffer.part_id == p.id)):
        if o.qty_available < jp.qty:
            continue
        eta = nm + o.eta_minutes
        opts.append({"offer_id": o.id, "supplier": o.supplier, "kind": o.kind, "eta_min": eta, "eta_label": fmt_min(eta),
                     "unit_price_paise": o.unit_price_paise, "delivery_paise": o.delivery_paise,
                     "reliability": o.reliability, "secured": False})
    for o in opts:
        delay = max(0, o["eta_min"] - req_by)
        exp_delay = delay + (1 - o["reliability"]) * 20  # expected slip (same assumption as risk model)
        penalty = math.ceil(DELAY_PENALTY_PAISE_PER_HOUR * exp_delay / 60)
        o["parts_cost_paise"] = o["unit_price_paise"] * jp.qty
        o["delay_vs_required_min"] = delay
        o["expected_delay_min"] = round(exp_delay, 1)
        o["delay_penalty_paise"] = penalty
        o["total_score_paise"] = o["parts_cost_paise"] + o["delivery_paise"] + penalty
        if promise is not None:
            finish = max(o["eta_min"], req_by) + job.remaining_minutes
            o["projected_finish_label"] = fmt_min(finish)
            o["protects_pickup"] = finish <= promise
        o["status_label"] = "Secured stock" if o["secured"] else "Estimated arrival (not secured until received)"
    opts.sort(key=lambda o: (o["total_score_paise"], o["eta_min"]))
    for i, o in enumerate(opts):
        o["rank"] = i + 1
    return {"job_part_id": jp.id, "job": job.code, "ro": ro.number, "part": p.name, "qty": jp.qty,
            "required_by_label": fmt_min(req_by), "promised_pickup_label": fmt_min(promise) if promise else None,
            "penalty_per_hour_paise": DELAY_PENALTY_PAISE_PER_HOUR, "options": opts}


def order_from_offer(db, user, jp: JobPart, offer_id: int, confirm: bool):
    if not confirm:
        raise HTTPException(422, "Explicit confirmation is required to place an order")
    if jp.status in ("issued", "reserved"):
        raise HTTPException(409, f"Part is already {jp.status}")
    o = db.get(SupplierOffer, offer_id)
    if o is None or o.part_id != jp.part_id:
        raise HTTPException(404, "Offer not found")
    db.execute(select(SupplierOffer).where(SupplierOffer.id == o.id).with_for_update())
    if o.qty_available < jp.qty:
        raise HTTPException(409, "Supplier no longer has enough quantity")
    job = db.get(Job, jp.job_id)
    ro = db.get(RepairOrder, job.ro_id)
    zone = _zone(db, job.dealership_id)
    now = _now(db, job.dealership_id)
    o.qty_available -= jp.qty
    p = db.get(Part, jp.part_id)
    jp.status, jp.eta, jp.supplier = "ordered", now + dt.timedelta(minutes=o.eta_minutes), o.supplier
    jp.sourcing_cost_paise = o.delivery_paise + max(0, (o.unit_price_paise - p.unit_price_paise)) * jp.qty
    jp.reliability = o.reliability
    jp.note = f"Ordered from {o.supplier}"
    jp.revision += 1
    ev = emit(db, job.dealership_id, "part.ordered", actor=user, entity="job_part", entity_id=jp.id,
              payload={"job_part_id": jp.id, "job_id": job.id, "job": job.code, "supplier": o.supplier,
                       "eta": timeutil.fmt_dt(jp.eta, zone)}, roles=("manager", "parts"))
    dsvc.raise_(db, dealership_id=job.dealership_id, date=ro.date, family="parts",
                source=f"Alternative source ordered for {job.code}",
                reason=f"{p.name} ordered from {o.supplier}, ETA {timeutil.fmt_dt(jp.eta, zone)} (estimated, not secured); "
                       f"incremental sourcing cost ₹{jp.sourcing_cost_paise / 100:,.0f}",
                condition_key=f"parts:{job.id}", severity="medium", entity={"job_id": job.id, "opportunity": True},
                fact=ev, actor=user)
    return jp


# ----------------------------------------------------------------------------- findings & quotes
def create_finding(db, user, tech: Technician, job: Job, *, description, severity, est_minutes, required_skill,
                   parts: list[dict], attachment_id: int | None):
    if job.last_tech_id != tech.id and assigned_tech(db, job) != tech.id:
        raise HTTPException(403, "Not your job")
    if attachment_id:
        att = db.get(Attachment, attachment_id)
        if att is None or att.owner_user_id != user.id:
            raise HTTPException(403, "Attachment not found")
        att.ro_id = job.ro_id
    f = Finding(dealership_id=job.dealership_id, job_id=job.id, ro_id=job.ro_id, technician_id=tech.id,
                description=description, severity=severity, est_minutes=est_minutes, required_skill=required_skill,
                parts=parts, attachment_id=attachment_id)
    db.add(f)
    db.flush()
    ro = db.get(RepairOrder, job.ro_id)
    ev = emit(db, job.dealership_id, "finding.created", actor=user, entity="finding", entity_id=f.id,
              payload={"finding_id": f.id, "ro_id": ro.id, "ro": ro.number, "job": job.code},
              roles=("manager", "parts" if parts else "manager"), users=[user.id], planning=False)
    notify(db, ev, users_with_role(db, job.dealership_id, "manager"), "finding.created",
           f"Extra work found on {ro.number} ({severity})", f"{tech.name}: {description}",
           {"finding_id": f.id, "ro_id": ro.id})
    return f


def _item_prices(db, did, parts: list[dict]) -> int:
    """Server-side pricing; also freezes the quoted unit price into each part line."""
    total = 0
    for p in parts or []:
        part = db.scalars(select(Part).where(Part.dealership_id == did, Part.sku == p["sku"])).one_or_none()
        if part is None:
            raise HTTPException(422, f"Unknown part {p['sku']}")
        qty = int(p.get("qty", 1))
        if qty <= 0:
            raise HTTPException(422, "Part quantity must be positive")
        p["qty"], p["unit_price_paise"], p["name"] = qty, part.unit_price_paise, part.name
        total += part.unit_price_paise * qty
    return total


def build_quote(db, user, ro: RepairOrder, items: list[dict], note: str | None) -> Quote:
    """items: [{finding_id?, description, severity, parts:[{sku,qty}], est_minutes, labor_paise?, required_skill,
    min_proficiency?, certification?, bay_capability?}] — prices computed server-side."""
    if not items:
        raise HTTPException(422, "Quote needs at least one item")
    prev = db.scalars(select(Quote).where(Quote.ro_id == ro.id).order_by(Quote.revision.desc())).first()
    rev = (prev.revision + 1) if prev else 1
    if prev and prev.status in ("draft", "sent"):
        prev.status = "superseded"
    q = Quote(dealership_id=ro.dealership_id, ro_id=ro.id, revision=rev, status="draft", note=note)
    db.add(q)
    db.flush()
    for it in items:
        parts = [dict(x) for x in (it.get("parts") or [])]
        labor = it.get("labor_paise")
        if labor is None:
            labor = math.ceil(LABOR_RATE_PAISE_PER_HOUR * int(it["est_minutes"]) / 60 / 100) * 100
        db.add(QuoteItem(quote_id=q.id, finding_id=it.get("finding_id"), description=it["description"],
                         severity=it.get("severity", "medium"), parts=parts,
                         parts_paise=_item_prices(db, ro.dealership_id, parts), labor_paise=int(labor),
                         est_minutes=int(it["est_minutes"]), required_skill=it["required_skill"],
                         min_proficiency=int(it.get("min_proficiency", 3)), certification=it.get("certification"),
                         bay_capability=it.get("bay_capability", "lift")))
        if it.get("finding_id"):
            f = db.get(Finding, it["finding_id"])
            if f and f.ro_id == ro.id:
                f.status = "quoted"
    db.flush()
    return q


def send_quote(db, user, q: Quote):
    if q.status != "draft":
        raise HTTPException(409, "Only draft quotes can be sent")
    q.status, q.sent_at = "sent", _now(db, q.dealership_id)
    ro = db.get(RepairOrder, q.ro_id)
    ev = emit(db, q.dealership_id, "quote.sent", actor=user, entity="quote", entity_id=q.id,
              payload={"quote_id": q.id, "ro_id": ro.id, "ro": ro.number}, roles=("manager",),
              users=_customer_user(db, ro), planning=False)
    items = list(db.scalars(select(QuoteItem).where(QuoteItem.quote_id == q.id)))
    for i in items:  # evidence photos become visible to this customer only once the quote is sent
        f = db.get(Finding, i.finding_id) if i.finding_id else None
        if f and f.attachment_id:
            att = db.get(Attachment, f.attachment_id)
            att.customer_visible, att.customer_id, att.ro_id = True, ro.customer_id, ro.id
    total = sum(i.parts_paise + i.labor_paise for i in items)
    notify(db, ev, _customer_user(db, ro), "quote.sent", f"Approval needed for {ro.number}",
           f"{len(items)} recommended item(s), ₹{total * (1 + q.tax_rate_bp / 10000) / 100:,.2f} incl. tax. "
           "Review photos and approve or decline each item.", {"quote_id": q.id, "ro_id": ro.id},
           channels=("in_app", "sms", "email"))
    return q


def decide_quote(db, user, q: Quote, decisions: dict[int, str], *, revision: int, method: str = "digital",
                 reason: str | None = None):
    db.execute(select(Quote).where(Quote.id == q.id).with_for_update())
    db.refresh(q)
    if q.revision != revision:
        raise HTTPException(409, "Quote was revised; please review the latest version")
    if q.status == "decided":
        raise HTTPException(409, "Quote already decided")
    if q.status != "sent":
        raise HTTPException(409, "Quote is not awaiting a decision")
    if method == "verbal" and not (reason or "").strip():
        raise HTTPException(422, "Recording verbal consent requires a reason")
    items = list(db.scalars(select(QuoteItem).where(QuoteItem.quote_id == q.id)))
    if set(decisions) != {i.id for i in items} or any(v not in ("approved", "declined") for v in decisions.values()):
        raise HTTPException(422, "A decision (approved/declined) is required for every item")
    now = _now(db, q.dealership_id)
    q.status, q.decided_at, q.consent_method, q.consent_reason, q.decided_by = "decided", now, method, reason, user.id
    ro = db.get(RepairOrder, q.ro_id)
    created = []
    for it in items:
        it.decision = decisions[it.id]
        if it.decision != "approved":
            continue
        existing = db.scalars(select(Job).where(Job.quote_item_id == it.id)).one_or_none()
        if existing:
            continue  # idempotent
        jn = next_number(db, q.dealership_id, "job")
        job = Job(dealership_id=q.dealership_id, code=f"J-{200 + jn}", ro_id=ro.id, name=it.description[:200],
                  required_skill=it.required_skill, min_proficiency=it.min_proficiency, certification=it.certification,
                  bay_capability=it.bay_capability, est_minutes=it.est_minutes, remaining_minutes=it.est_minutes,
                  priority=4 if it.severity in ("high", "safety") else 3, status="unscheduled", authorized=True,
                  labor_paise=it.labor_paise, quote_item_id=it.id)
        db.add(job)
        db.flush()
        for p in it.parts or []:
            part = db.scalars(select(Part).where(Part.dealership_id == q.dealership_id, Part.sku == p["sku"])).one()
            db.add(JobPart(job_id=job.id, part_id=part.id, qty=int(p.get("qty", 1)), status="needed"))
        created.append(job.code)
    if ro.status in ("ready",) and created:
        ro.status = "active"
    ev = emit(db, q.dealership_id, "quote.decided", actor=user, entity="quote", entity_id=q.id,
              payload={"quote_id": q.id, "ro_id": ro.id, "ro": ro.number, "created_jobs": created,
                       "approved": sum(1 for v in decisions.values() if v == "approved"),
                       "declined": sum(1 for v in decisions.values() if v == "declined"), "method": method},
              roles=("manager", "parts"), users=_customer_user(db, ro), planning=bool(created))
    notify(db, ev, users_with_role(db, q.dealership_id, "manager"), "quote.decided",
           f"Quote decision for {ro.number}",
           f"{len(created)} approved item(s) became authorized work{(': ' + ', '.join(created)) if created else ''}; "
           f"{sum(1 for v in decisions.values() if v == 'declined')} declined. Consent: {method}.",
           {"quote_id": q.id, "ro_id": ro.id})
    approved_n = sum(1 for v in decisions.values() if v == "approved")
    notify(db, ev, _customer_user(db, ro), "quote.decision_recorded", f"Decision recorded for {ro.number}",
           (f"Thank you. {approved_n} item(s) approved, {len(decisions) - approved_n} declined. " if method == "digital" else
            f"Your decision given by phone was recorded: {approved_n} approved, {len(decisions) - approved_n} declined. ") +
           ("We'll confirm your updated pickup time once the workshop schedule is updated." if created else
            "Declined items will not be performed or billed."), {"quote_id": q.id, "ro_id": ro.id})
    needs_parts = [it.description for it in items if it.decision == "approved" and it.parts]
    if needs_parts:
        notify(db, ev, users_with_role(db, q.dealership_id, "parts"), "part.request",
               f"New approved work needs parts – {ro.number}", "; ".join(needs_parts), {"ro_id": ro.id})
    tech_users = set()
    for j in db.scalars(select(Job).where(Job.ro_id == ro.id)):
        tech_users.update(_tech_user(db, j.last_tech_id))
    if tech_users:
        notify(db, ev, tech_users, "quote.decided", f"Customer decision on {ro.number}",
               f"Approved: {', '.join(created) or 'none'}. Approved work appears in your queue after the manager publishes "
               "the updated schedule. Do not start unapproved work.", {"ro_id": ro.id})
    if created:
        dsvc.raise_(db, dealership_id=q.dealership_id, date=ro.date, family="extra_work",
                    source=f"Customer approved extra work on {ro.number}",
                    reason=f"Authorized additional work: {', '.join(created)}",
                    condition_key=f"extra:{q.id}", severity="medium", entity={"ro_id": ro.id, "quote_id": q.id},
                    fact=ev, actor=user)
    return q
