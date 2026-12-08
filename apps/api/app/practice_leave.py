"""Practice fixtures for the leave & cross-day recovery story (fictional data, real calendar dates).

emergency story (today, when the workshop is open with >2 h left): Arjun's oil service (30 min) and Neha's Tata
  Nexon EV diagnostics (60 min, EV-certified technician + EV bay) are booked with Priya later today; the next open day
  the EV bay is occupied 10:00–11:00 by another car, so the first feasible EV slot with Priya is 11:00. Priya taps
  "Unable to continue now" during the demo.
planned story (a later open day): the same two visits with Priya at 10:00 and 11:00; Priya has REQUESTED leave
  10:00 AM–1:00 PM (pending), so judges at any hour see a genuine future-day decision.
completed example: one clearly labelled, already-handled case so the history view is never empty.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import timeutil
from .models import (Appointment, Bay, Customer, Dealership, Disruption, Job, RepairOrder, ServiceCatalog, Technician,
                     User, Vehicle)
from .scheduling.core import Assignment
from .services import calendar, state

EV_DIAG = dict(code="EV-DIAG", name="EV diagnostics", skill="diagnostics", min_prof=4, cert="ev_hv", bay="ev",
               minutes=60, labor=1800)
EV_CHECK = dict(code="EV-CHK", name="EV battery health check", skill="electrical", min_prof=3, cert=None, bay="ev",
                minutes=60, labor=1200)


def _service(db, did, spec) -> ServiceCatalog:
    s = db.scalars(select(ServiceCatalog).where(ServiceCatalog.dealership_id == did,
                                                ServiceCatalog.code == spec["code"])).first()
    if s is None:
        s = ServiceCatalog(dealership_id=did, code=spec["code"], name=spec["name"], required_skill=spec["skill"],
                           min_proficiency=spec["min_prof"], certification=spec["cert"], bay_capability=spec["bay"],
                           duration_min=spec["minutes"], labor_paise=spec["labor"] * 100, parts=[])
        db.add(s)
        db.flush()
    return s


def _cust(db, did, name) -> Customer:
    return db.scalars(select(Customer).where(Customer.dealership_id == did, Customer.name == name)).first()


def _vehicle(db, cust: Customer, make, model, reg, vin, mileage) -> Vehicle:
    v = db.scalars(select(Vehicle).where(Vehicle.customer_id == cust.id, Vehicle.registration == reg)).first()
    if v is None:
        v = Vehicle(customer_id=cust.id, make=make, model=model, registration=reg, vin=vin, mileage=mileage)
        db.add(v)
        db.flush()
    return v


def _visit(db, d: Dealership, mgr: User, cust, veh, svc: ServiceCatalog, date, slot_min, promise_min, number, code,
           arrived=False, waiting=False) -> tuple[RepairOrder, Job]:
    zone = timeutil.tz(d)
    slot = timeutil.from_min(slot_min, date, zone)
    ap = Appointment(dealership_id=d.id, customer_id=cust.id, vehicle_id=veh.id, service_ids=[svc.id], date=date,
                     slot_start=slot, status="arrived" if arrived else "confirmed", waiting=waiting,
                     promised_pickup=timeutil.from_min(promise_min, date, zone), concerns=svc.name, created_by=mgr.id)
    db.add(ap)
    db.flush()
    ro = RepairOrder(dealership_id=d.id, number=number, appointment_id=ap.id, customer_id=cust.id, vehicle_id=veh.id,
                     date=date, status="open", expected_arrival=slot, waiting=waiting, concerns=svc.name,
                     arrived_at=slot if arrived else None, verified_vin=veh.vin if arrived else None,
                     verified_mileage=veh.mileage if arrived else None,
                     verification_status="ok" if arrived else "pending",
                     promised_pickup=timeutil.from_min(promise_min, date, zone))
    ro.committed_pickup = ro.promised_pickup
    db.add(ro)
    db.flush()
    j = Job(dealership_id=d.id, code=code, ro_id=ro.id, service_id=svc.id, name=svc.name,
            required_skill=svc.required_skill, min_proficiency=svc.min_proficiency, certification=svc.certification,
            bay_capability=svc.bay_capability, est_minutes=svc.duration_min, remaining_minutes=svc.duration_min,
            priority=3, status="unscheduled", authorized=True, labor_paise=svc.labor_paise,
            interruptible=svc.required_skill in ("oil", "tyres", "ac"), instructions=svc.name)
    db.add(j)
    db.flush()
    return ro, j


def _publish(db, mgr: User, date, add: list[Assignment], reason: str):
    from .services import schedule as ssvc
    db.flush()
    ctx = state.build(db, mgr.dealership_id, date)
    pub = dict(state.effective_published(ctx))
    for a in add:
        pub[a.job_id] = a
    _, ver = state.published(db, mgr.dealership_id, date)
    un = {k: v for k, v in (dict(ver.unassigned) if ver else {}).items() if int(k) in ctx.snap.jobs and
          int(k) not in pub}
    for jid in ctx.snap.jobs:
        if jid not in pub and str(jid) not in un:
            un[str(jid)] = "Not yet scheduled"
    p = ssvc.new_draft(db, mgr, date, assignments=state.assignments_to_json(pub), unassigned=un,
                       label="Practice bookings", kind="manual")
    if p.validation:
        raise RuntimeError("practice fixture does not validate: " + "; ".join(v["message"] for v in p.validation))
    return ssvc.publish(db, mgr, p.id, ctx.version, reason)


def _free_start(db, did, date, tech_id, bay_ids, dur, not_before) -> tuple[int, int] | None:
    from .scheduling.heuristic import Occupancy
    ctx = state.build(db, did, date)
    occ = Occupancy()
    for a in state.effective_published(ctx).values():
        if a.job_id in ctx.snap.jobs:
            occ.add(a, -1)
    t = ctx.snap.techs.get(tech_id)
    if t is None:
        return None
    for st in range((not_before + 4) // 5 * 5, 24 * 60 - dur, 5):
        iv = (st, st + dur)
        if not any(w[0] <= iv[0] and iv[1] <= w[1] for w in t.windows):
            continue
        for b in bay_ids:
            bay = ctx.snap.bays.get(b)
            if bay and any(w[0] <= iv[0] and iv[1] <= w[1] for w in bay.windows) and occ.free(tech_id, b, -99, iv):
                return st, b
    return None


def build(db: Session, d: Dealership, *, emergency_date: dt.date | None, planned_date: dt.date,
          example_date: dt.date | None, tag: str = "") -> list[str]:
    """tag: suffix for RO numbers / job codes, so the story can be booked again on later dates (demo refresh).
    example_date=None: do not add another 'completed example' case."""
    from .services import leave as lsvc
    notes = []
    did = d.id
    mgr = db.scalars(select(User).where(User.dealership_id == did, User.role == "manager").order_by(User.id)).first()
    priya = db.scalars(select(Technician).where(Technician.dealership_id == did, Technician.name.like("Priya%"))).first()
    tom = db.scalars(select(Technician).where(Technician.dealership_id == did, Technician.name.like("Tom%"))).first()
    ev = _service(db, did, EV_DIAG)
    evc = _service(db, did, EV_CHECK)
    oil = db.scalars(select(ServiceCatalog).where(ServiceCatalog.dealership_id == did,
                                                  ServiceCatalog.code == "OIL-SVC")).first()
    neha, arjun, sana = _cust(db, did, "Neha Kapoor"), _cust(db, did, "Arjun Mehta"), _cust(db, did, "Sana Qureshi")
    nexon = _vehicle(db, neha, "Tata", "Nexon EV", "MH-01-EV-2042", "MAT62EV22MLA20421", 18400)
    swift = db.scalars(select(Vehicle).where(Vehicle.customer_id == arjun.id)).first()
    sana_ev = db.scalars(select(Vehicle).where(Vehicle.customer_id == sana.id)).first()
    bays = {b.code: b for b in db.scalars(select(Bay).where(Bay.dealership_id == did))}
    lift_ids = [b.id for b in bays.values() if "lift" in b.capabilities]
    ev_ids = [b.id for b in bays.values() if "ev" in b.capabilities]
    zone = timeutil.tz(d)

    def ev_bay_busy_10_to_11(date, number, code):
        """Another car occupies the EV bay 10:00–11:00 on the next day (with Tom, not Priya)."""
        ro, j = _visit(db, d, mgr, sana, sana_ev, evc, date, 9 * 60 + 45, 12 * 60, number, code)
        _publish(db, mgr, date, [Assignment(j.id, tom.id, ev_ids[0], 600, 660)],
                 "Practice booking: EV bay in use 10:00–11:00")

    # ---------------------------------------------------------------- emergency story (today)
    if emergency_date is not None:
        now = timeutil.now(db, did)
        nm = timeutil.to_min(now, emergency_date, zone)
        a1 = _free_start(db, did, emergency_date, priya.id, lift_ids, 30, nm + 45)
        if a1:
            a2 = _free_start(db, did, emergency_date, priya.id, ev_ids, 60, a1[0] + 30)
            if a2:
                r1, j1 = _visit(db, d, mgr, arjun, swift, oil, emergency_date, max(540, nm - 60), a1[0] + 60,
                                "RO-2101" + tag, "J-2101" + tag, arrived=True)
                r2, j2 = _visit(db, d, mgr, neha, nexon, ev, emergency_date, max(540, nm - 30), a2[0] + 90,
                                "RO-2102" + tag, "J-2102" + tag, arrived=True)
                _publish(db, mgr, emergency_date, [Assignment(j1.id, priya.id, a1[1], a1[0], a1[0] + 30),
                                                   Assignment(j2.id, priya.id, a2[1], a2[0], a2[0] + 60)],
                         "Practice bookings for the leave story")
                nxt = calendar.next_open_day(d, emergency_date + dt.timedelta(days=1))
                ev_bay_busy_10_to_11(nxt, "RO-2103" + tag, "J-2103" + tag)
                notes.append(f"Emergency story today: Arjun's oil service {a1[0] // 60:02d}:{a1[0] % 60:02d} and "
                             f"Neha's EV diagnostics {a2[0] // 60:02d}:{a2[0] % 60:02d} with Priya; on "
                             f"{nxt.strftime('%a %d %b')} the EV bay is busy 10:00–11:00. Sign in as Priya and tap "
                             f"'Unable to continue now'.")
    # ---------------------------------------------------------------- planned-leave story (future day)
    ev_bay_busy_10_to_11(planned_date, "RO-2203" + tag, "J-2203" + tag)
    r1, j1 = _visit(db, d, mgr, arjun, swift, oil, planned_date, 9 * 60 + 45, 12 * 60, "RO-2201" + tag, "J-2201" + tag)
    r2, j2 = _visit(db, d, mgr, neha, nexon, ev, planned_date, 10 * 60 + 45, 13 * 60, "RO-2202" + tag, "J-2202" + tag)
    a_oil = _free_start(db, did, planned_date, priya.id, lift_ids, 30, 600)
    _publish(db, mgr, planned_date, [Assignment(j1.id, priya.id, a_oil[1], a_oil[0], a_oil[0] + 30),
                                     Assignment(j2.id, priya.id, ev_ids[0], 660, 720)],
             "Practice bookings: Arjun and Neha with Priya")
    pu = db.get(User, priya.user_id)
    lsvc.request_planned(db, pu, priya, planned_date, 600, 780, "Family function (practice data)")
    notes.append(f"Planned-leave story {planned_date.strftime('%a %d %b')}: Priya requested 10:00 AM–1:00 PM "
                 "(pending). Open Overview → What needs my attention?")
    # ---------------------------------------------------------------- completed example
    if example_date is None:
        db.flush()
        return notes
    db.add(Disruption(dealership_id=did, date=example_date, family="parts", source="Completed example",
                      severity="low", reason="Completed example (practice data): brake pads arrived late; the "
                                             "recovery moved one job and kept every pickup promise.",
                      status="resolved", condition_key="example:completed:1", entity={"example": True}, facts=[],
                      impact={}, outcome={"kind": "handled", "label": "Completed example — handled in v1 by Anita"},
                      resolution="Completed example: handled in schedule v1", resolved_at=timeutil.real_now()))
    db.flush()
    return notes
