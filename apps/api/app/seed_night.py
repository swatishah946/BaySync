"""Isolated 24-hour practice workshop. Invoke with night-practice.ps1."""
import datetime as dt
import secrets

from sqlalchemy import select, text

from . import demo_data as demo, timeutil
from .config import get_settings
from .db import SessionLocal, engine
from .models import (Appointment, Bay, Counter, Customer, Dealership, Job, JobPart, Part, SupplierOffer, ScheduleHead, ScheduleVersion,
                     Technician, TimeEntry, User)
from .practice_leave import _service, _vehicle, _visit, EV_DIAG
from .scheduling import guardian
from .scheduling.core import Assignment
from .security import hash_password
from .seed import init_schema
from .services import calendar, ledger, state

NAME = "Night Practice · 24 hours"
DB = "tekqubit_night"
DAY = 1440


def upcoming(today, minute):
    # Keep each service inside one service date and leave time to review a plan.
    start = ((minute + 20 + 4) // 5) * 5
    if start + 100 > DAY:
        return today + dt.timedelta(days=1), 15
    return today, start


def ensure_practice_part(db, dealership_id):
    """Attach the Swift brake-pad request once, preserving subsequent staff decisions."""
    job = db.scalar(select(Job).where(Job.dealership_id == dealership_id, Job.code == "J-N2"))
    part = db.scalar(select(Part).where(Part.dealership_id == dealership_id, Part.sku == "PAD-SWF"))
    if job is None or part is None:
        return
    if not db.scalar(select(JobPart.id).where(JobPart.job_id == job.id, JobPart.part_id == part.id)):
        if job.status in ("scheduled", "unscheduled", "active", "paused"):
            db.add(JobPart(job_id=job.id, part_id=part.id, qty=1, status="needed"))
    if not db.scalar(select(SupplierOffer.id).where(SupplierOffer.part_id == part.id)):
        offer = next(o for o in demo.SUPPLIER_OFFERS if o["sku"] == part.sku)
        db.add(SupplierOffer(dealership_id=dealership_id, part_id=part.id, supplier=offer["supplier"],
                             kind=offer["kind"], qty_available=offer["qty"], unit_price_paise=offer["price"] * 100,
                             delivery_paise=offer["delivery"] * 100, eta_minutes=offer["eta"],
                             reliability=offer["reliability"]))


def create(db):
    db.execute(text("SELECT pg_advisory_xact_lock(777043)"))
    existing = db.scalars(select(Dealership)).all()
    if existing:
        if len(existing) == 1 and existing[0].settings.get("night_fixture") == 1:
            ensure_practice_part(db, existing[0].id)
            db.commit()
            print("Night workshop already exists. Keeping progress. Use Reset for a fresh schedule.")
            return
        raise SystemExit("Night seed requires an empty dedicated database.")
    d = Dealership(name=NAME, timezone="Asia/Kolkata", settings={
        "practice": True, "night_fixture": 1, "tax_rate_bp": 1800,
        "hours": {k: ["00:00", "24:00"] for k in calendar.DAYS},
    })
    db.add(d)
    db.flush()
    ledger.ensure_accounts(db, d.id)

    def user(key, role, name, password):
        u = User(dealership_id=d.id, email=f"{key}@night.example", name=name, role=role,
                 password_hash=hash_password(password))
        db.add(u)
        db.flush()
        return u

    mgr = user("manager", "manager", "Anita Desai", "Manager@123")
    user("parts", "parts", "Ravi Kumar", "Parts@123")
    user("system", "system", "Workshop planner", secrets.token_urlsafe(32))
    techs = {}
    for key, name, skills, certs in [
        ("priya", "Priya Nair", {"diagnostics": 5, "brakes": 5}, ["ev_hv", "brake_cert"]),
        ("mike", "Mike D'Souza", {"brakes": 5}, ["brake_cert"]),
    ]:
        u = user(key, "technician", name, "Tech@123")
        techs[key] = Technician(dealership_id=d.id, user_id=u.id, name=name, skills=skills,
                                certifications=certs, shift_start=0, shift_end=DAY)
        db.add(techs[key])
    lift = Bay(dealership_id=d.id, code="B1", capabilities=["lift"], open_min=0, close_min=DAY)
    ev = Bay(dealership_id=d.id, code="B4", capabilities=["ev"], open_min=0, close_min=DAY)
    db.add_all([lift, ev])
    pairs = {}
    for key, name, make, model, suffix in [
        ("neha", "Neha Kapoor", "Tata", "Nexon EV", "1001"),
        ("arjun", "Arjun Mehta", "Maruti", "Swift", "1002"),
        ("kavya", "Kavya Rao", "Honda", "City", "1003"),
    ]:
        u = user(key, "customer", name, "Customer@123")
        c = Customer(dealership_id=d.id, user_id=u.id, name=name, email=u.email)
        db.add(c)
        db.flush()
        pairs[key] = c, _vehicle(db, c, make, model, "MH-01-NT-"+suffix, "MAT62EV22MLA2"+suffix, 24000)
    stock_value = 0
    for row in demo.PARTS:
        part = Part(dealership_id=d.id, sku=row["sku"], name=row["name"],
                    unit_price_paise=row["price"] * 100, unit_cost_paise=row["cost"] * 100,
                    on_hand=row["on_hand"], reserved=0)
        db.add(part)
        stock_value += part.on_hand * part.unit_cost_paise
    ledger.post(db, d.id, source_type="opening", source_id=None, source_ref="OPENING-INVENTORY",
                memo="Night practice opening stock", lines=[("1200", stock_value, 0), ("3000", 0, stock_value)])
    brake = _service(db, d.id, next(s for s in demo.SERVICES if s["code"] == "BRK-INS"))
    diag = _service(db, d.id, EV_DIAG)
    for name in ("job", "ro"):
        db.add(Counter(dealership_id=d.id, name=name, value=0))
    zone = timeutil.tz(d)
    now = timeutil.real_now()
    today = now.astimezone(zone).date()
    minute = timeutil.to_min(now, today, zone)
    bookings = {}

    def visit(date, start, end, key, svc, person, bay, number, active=False):
        arrival = max(0, start - 5) if active or date != today else min(start, minute)
        ro, j = _visit(db, d, mgr, *pairs[key], svc, date, arrival, min(DAY-1,end+10),
                       f"RO-N{number}", f"J-N{number}", arrived=date == today)
        db.get(Appointment, ro.appointment_id).estimate_paise = svc.labor_paise * 118 // 100
        j.status = "active" if active else "scheduled"
        tech = techs[person]
        if active:
            began = timeutil.from_min(start,today,zone)
            ro.status = "active"
            j.actual_start, j.last_tech_id = began, tech.id
            j.remaining_minutes, j.remaining_at = end-minute, now
            db.add(TimeEntry(job_id=j.id, technician_id=tech.id, started_at=began))
        bookings.setdefault(date,{})[j.id] = Assignment(j.id,tech.id,bay.id,start,end)

    # Real progress is represented by a time entry; no service runs past local midnight.
    if minute <= DAY-5:
        start = max(0, min(minute-5, DAY-brake.duration_min))
        visit(today,start,start+brake.duration_min,"kavya",brake,"mike",lift,1,active=True)
    date, st = upcoming(today, minute)
    # Use a separate lift for Priya so Mike's active work can continue.
    lift2 = Bay(dealership_id=d.id, code="B2", capabilities=["lift"], open_min=0, close_min=DAY)
    db.add(lift2)
    db.flush()
    visit(date,st,st+40,"arjun",brake,"priya",lift2,2)
    visit(date,st+40,st+100,"neha",diag,"priya",ev,3)
    follow = date + dt.timedelta(days=1)
    visit(follow,600,660,"neha",diag,"priya",ev,4)
    db.flush()
    ensure_practice_part(db, d.id)
    db.flush()
    for date_key, assignments in bookings.items():
        ctx = state.build(db,d.id,date_key,published_override=assignments)
        assignments.update(ctx.snap.fixed)
        errors = guardian.validate(ctx.snap,assignments,{})
        if errors:
            raise RuntimeError("; ".join(e.message for e in errors))
        v = ScheduleVersion(dealership_id=d.id,date=date_key,version=1,
                            assignments=state.assignments_to_json(assignments),unassigned={},locks={},
                            actor_id=mgr.id,reason="24-hour night practice",diff=[],validation=[],metrics={},triggering=[])
        db.add(v)
        db.flush()
        db.add(ScheduleHead(dealership_id=d.id,date=date_key,version=1,version_id=v.id))
    db.commit()
    print(f"Priya's bookings: {date}, {timeutil.fmt_min_label(st)} IST onwards. Neha also has a visit on {follow}.")


def main():
    if engine.url.database != DB or get_settings().test_clock:
        raise SystemExit("Use the dedicated night launcher and real server time.")
    init_schema()
    with SessionLocal() as db:
        create(db)


if __name__ == "__main__":
    main()
