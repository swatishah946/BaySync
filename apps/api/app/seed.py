"""Schema migrations, first-manager bootstrap, and opt-in practice data (`python -m app.seed --practice`).

Practice credentials (fictional; only when practice data is loaded with --practice):
  manager@demo.tekqubit.in / Manager@123
  sara@ | mike@ | tom@ | priya@demo.tekqubit.in / Tech@123
  parts@demo.tekqubit.in / Parts@123
  neha@ | arjun@ | ... @demo.tekqubit.in / Customer@123
"""
from __future__ import annotations

import argparse
import datetime as dt
import secrets

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import demo_data as D
from . import timeutil
from .config import get_settings
from .db import Base, SessionLocal, engine
from .events import emit
from .models import (Appointment, Bay, Customer, Dealership, Job, JobPart, Part, RepairOrder,
                     ScheduleHead, ScheduleVersion, ServiceCatalog, SupplierOffer, Technician, TimeEntry, User,
                     Vehicle)
from .scheduling import guardian
from .scheduling.core import Assignment
from .security import hash_password
from .services import ledger, state

DEMO_PASSWORDS = {"manager": "Manager@123", "technician": "Tech@123", "parts": "Parts@123", "customer": "Customer@123"}


def init_schema():
    """Apply Alembic migrations (idempotent). Serialized with an advisory lock so API and worker can start together."""
    import os
    from alembic import command
    from alembic.config import Config
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "migrations"))
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_lock(777001)"))
        try:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(777001)"))


def reset_all(db: Session):
    tables = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
    db.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))  # event_delivery_seq is NOT reset (monotonic)
    db.commit()


PRACTICE_SETTINGS = {"tax_rate_bp": 1800, "labor_rate_paise_per_hour": 120000, "practice": True,
                     "tagline": "Car servicing, repairs and genuine parts",
                     "address": "Plot 14, Marol Industrial Area, Andheri East, Mumbai 400059 (fictional)",
                     "phone": "+91 22 4000 1042", "email": "service@hersheysmotors.example"}


def plan_practice(now: dt.datetime, zone) -> tuple[dt.date, int, str]:
    """Choose where the practice workload goes on the REAL calendar.

    live   — during the morning (09:00–11:40 local, Mon–Sat): today's workload is placed so that "now" is the
             moment the story starts (cars arrived, one job in progress, a parts delivery due).
    future — otherwise (before opening, afternoon, evening, Sunday): the full workload is booked for the next
             open day, nothing has arrived yet, and today stays empty and bookable. Planning, dispatch, parts
             delays, absences and customer bookings all work on that future date; live arrival/no-show/overrun
             monitoring happens on the day itself.
    """
    local = now.astimezone(zone)
    today = local.date()
    m = local.hour * 60 + local.minute
    if today.weekday() < 6 and D.DAY_START <= m <= D.DEMO_START + 120:
        return today, (m // 5) * 5 - D.DEMO_START, "live"
    nxt = today + dt.timedelta(days=1)
    if today.weekday() < 6 and m < D.DAY_START:
        nxt = today
    while nxt.weekday() == 6:
        nxt += dt.timedelta(days=1)
    return nxt, 0, "future"


def seed(db: Session, *, date: dt.date | None = None, shift: int = 0, mode: str = "live",
         sandbox: str | None = None, starter: bool = False) -> Dealership:
    """Fictional practice workshop on a REAL calendar date (never changes the clock).

    sandbox: create an ADDITIONAL isolated practice dealership (emails get '+<sandbox>'), so a new judge can try a
    fresh scenario without touching anyone else's session."""
    zone = timeutil.tz("Asia/Kolkata")
    if sandbox is None and db.scalars(select(Dealership)).first():
        return db.scalars(select(Dealership)).first()
    em = (lambda e: e.replace("@", f"+{sandbox}@")) if sandbox else (lambda e: e)  # noqa: E731
    d = Dealership(name="Hersheys Motors – Andheri Service Centre" + (f" (sandbox {sandbox})" if sandbox else ""),
                   timezone="Asia/Kolkata", settings={**PRACTICE_SETTINGS, "sandbox": sandbox, "starter": starter})
    db.add(d)
    db.flush()
    ledger.ensure_accounts(db, d.id)
    today = date or timeutil.local_date(timeutil.real_now(), zone)
    live = mode == "live"
    X = lambda m: None if m is None else m + shift  # noqa: E731  (shift the story to the real "now")
    if get_settings().test_clock and live and not starter:
        from .models import TestClock
        db.add(TestClock(dealership_id=d.id, anchor_real=timeutil.real_now(),
                         anchor_demo=timeutil.from_min(X(D.DEMO_START), today, zone), speed=0))

    def user(email, role, name, phone=None, pw=None):
        u = User(dealership_id=d.id, email=em(email), role=role, name=name, phone=phone,
                 password_hash=hash_password(pw or DEMO_PASSWORDS[role]))
        db.add(u)
        db.flush()
        return u

    mgr = user("manager@demo.tekqubit.in", "manager", "Anita Desai (Service Manager)", "+91 98200 10000")
    user("parts@demo.tekqubit.in", "parts", "Ravi Kumar (Parts Counter)")
    user("system@internal.tekqubit", "system", "Planner (system)", pw=secrets.token_urlsafe(24))
    techs = {}
    for t in D.TECHNICIANS:
        u = user(f"{t['key']}@demo.tekqubit.in", "technician", t["name"])
        tech = Technician(dealership_id=d.id, user_id=u.id, name=t["name"], skills=t["skills"],
                          certifications=t["certs"], shift_start=t["shift"][0], shift_end=t["shift"][1],
                          break_start=t["brk"][0], break_end=t["brk"][1])
        db.add(tech)
        db.flush()
        techs[t["key"]] = tech
    bays = {}
    for b in D.BAYS:
        bay = Bay(dealership_id=d.id, code=b["code"], capabilities=b["caps"], open_min=D.DAY_START, close_min=D.DAY_END)
        db.add(bay)
        db.flush()
        bays[b["code"]] = bay
    services = {}
    for s in D.SERVICES:
        sc = ServiceCatalog(dealership_id=d.id, code=s["code"], name=s["name"], required_skill=s["skill"],
                            min_proficiency=s["min_prof"], certification=s["cert"], bay_capability=s["bay"],
                            duration_min=s["minutes"], labor_paise=s["labor"] * 100,
                            parts=[{"sku": sku, "qty": q} for sku, q in s["parts"]])
        db.add(sc)
        db.flush()
        services[s["code"]] = sc
    parts = {}
    opening = 0
    for p in D.PARTS:
        part = Part(dealership_id=d.id, sku=p["sku"], name=p["name"], unit_price_paise=p["price"] * 100,
                    unit_cost_paise=p["cost"] * 100, on_hand=max(p["on_hand"], 4) if starter else p["on_hand"],
                    reserved=0)
        db.add(part)
        db.flush()
        parts[p["sku"]] = part
        opening += part.unit_cost_paise * part.on_hand
    ledger.post(db, d.id, source_type="opening", source_id=None, source_ref="OPENING-INVENTORY",
                memo="Opening parts inventory at cost", lines=[("1200", opening, 0), ("3000", 0, opening)])
    for o in D.SUPPLIER_OFFERS:
        db.add(SupplierOffer(dealership_id=d.id, part_id=parts[o["sku"]].id, supplier=o["supplier"], kind=o["kind"],
                             qty_available=o["qty"], unit_price_paise=o["price"] * 100,
                             delivery_paise=o["delivery"] * 100, eta_minutes=o["eta"], reliability=o["reliability"]))
    customers, vehicles = {}, {}
    for c in ([] if starter else D.CUSTOMERS):
        u = user(c["email"], "customer", c["name"], c["phone"])
        cust = Customer(dealership_id=d.id, user_id=u.id, name=c["name"], phone=c["phone"], email=em(c["email"]))
        db.add(cust)
        db.flush()
        customers[c["key"]] = cust
        for v in c["vehicles"]:
            veh = Vehicle(customer_id=cust.id, make=v["make"], model=v["model"], registration=v["reg"], vin=v["vin"],
                          mileage=v["mileage"])
            db.add(veh)
            db.flush()
            vehicles[v["key"]] = veh
    m = {"mgr": mgr, "techs": techs, "bays": bays, "services": services, "parts": parts, "customers": customers,
         "vehicles": vehicles}
    # ro counters for new ROs / jobs created later
    from .models import Counter
    db.add(Counter(dealership_id=d.id, name="ro", value=0))
    db.add(Counter(dealership_id=d.id, name="job", value=0))
    db.flush()
    if starter:     # timeless workshop only: EV services too; no customers, bookings, leave or scenarios
        from .practice_leave import EV_CHECK, EV_DIAG, _service
        _service(db, d.id, EV_DIAG)
        _service(db, d.id, EV_CHECK)
    else:
        book_day(db, d, m, today, shift=shift, mode=mode)
    emit(db, d.id, "practice.loaded", actor=None, payload={"date": str(today), "mode": "starter" if starter else mode},
         roles=("manager", "technician", "parts", "customer"), planning=False)
    db.commit()
    return d


def book_day(db: Session, d: Dealership, m: dict, today: dt.date, *, shift: int = 0, mode: str = "future",
             tag: str = "", reason: str = "Initial day plan (practice data, Guardian-validated)") -> None:
    """Book one fictional workshop day (12 visits, parts states, Guardian-validated schedule v1) on a REAL date.

    Used for the first practice day (tag="") and for later demo scenario days (tag like "-1210"), so RO numbers and
    job codes stay unique. Never touches other dates. The caller commits."""
    zone = timeutil.tz(d)
    live = mode == "live"
    X = lambda v: None if v is None else v + shift  # noqa: E731
    mgr, techs, bays, services, parts = m["mgr"], m["techs"], m["bays"], m["services"], m["parts"]
    customers, vehicles = m["customers"], m["vehicles"]
    if db.get(ScheduleHead, (d.id, today)) is not None:
        raise RuntimeError(f"{today} already has a published schedule; a practice day is only booked on an empty date")
    job_ids = {}
    for ro_d in D.REPAIR_ORDERS:
        cust, veh = customers[ro_d["customer"]], vehicles[ro_d["vehicle"]]
        svcs = [services[j["service"]] for j in ro_d["jobs"]]
        slot = timeutil.from_min(X(ro_d["slot"]), today, zone)
        arrived = live and ro_d["arrived"] is not None
        appt = Appointment(dealership_id=d.id, customer_id=cust.id, vehicle_id=veh.id, service_ids=[s.id for s in svcs],
                           date=today, slot_start=slot, status="arrived" if arrived else "confirmed",
                           waiting=ro_d["waiting"], promised_pickup=timeutil.from_min(X(ro_d["promise"]), today, zone),
                           concerns=ro_d["concerns"], created_by=mgr.id)
        db.add(appt)
        db.flush()
        ro = RepairOrder(dealership_id=d.id, number=ro_d["number"] + tag, appointment_id=appt.id, customer_id=cust.id,
                         vehicle_id=veh.id, date=today, status="open", expected_arrival=slot,
                         arrived_at=timeutil.from_min(X(ro_d["arrived"]), today, zone) if arrived else None,
                         verified_vin=veh.vin if arrived else None, verified_mileage=veh.mileage if arrived else None,
                         verification_status="ok" if arrived else "pending",
                         promised_pickup=timeutil.from_min(X(ro_d["promise"]), today, zone), waiting=ro_d["waiting"],
                         concerns=ro_d["concerns"])
        ro.committed_pickup = ro.promised_pickup
        db.add(ro)
        db.flush()
        for jd in ro_d["jobs"]:
            s = services[jd["service"]]
            mins = jd.get("minutes", s.duration_min)
            job = Job(dealership_id=d.id, code=jd["code"] + tag, ro_id=ro.id, service_id=s.id, name=s.name,
                      required_skill=s.required_skill, min_proficiency=s.min_proficiency, certification=s.certification,
                      bay_capability=s.bay_capability, est_minutes=mins, remaining_minutes=mins,
                      priority=jd.get("priority", 3), status="unscheduled", authorized=True,
                      labor_paise=s.labor_paise, interruptible=s.required_skill in ("oil", "tyres", "ac"),
                      depends_on_job_id=job_ids.get(jd.get("depends_on")),
                      instructions=f"{s.name}. Customer concern: {ro_d['concerns']}.")
            db.add(job)
            db.flush()
            job_ids[jd["code"]] = job.id
            plist = jd.get("parts_override") or [(p["sku"], p["qty"]) for p in s.parts]
            for sku, qty in plist:
                jp = JobPart(job_id=job.id, part_id=parts[sku].id, qty=qty, status="needed")
                st = D.JOB_PART_STATE.get(jd["code"], {}).get(sku)
                if st:
                    jp.status, jp.eta, jp.supplier = st[0], timeutil.from_min(X(st[1]), today, zone), st[2]
                    jp.reliability = 0.8
                db.add(jp)
    db.flush()
    # reserve stocked parts for the day's work (transactional stock checks)
    for jp in db.scalars(select(JobPart).where(JobPart.status == "needed",
                                               JobPart.job_id.in_(list(job_ids.values()) or [0]))):
        p = db.get(Part, jp.part_id)
        if p.on_hand - p.reserved >= jp.qty:
            p.reserved += jp.qty
            jp.status = "reserved"
    db.flush()
    # initial published schedule v1 (validated by Guardian before publication)
    a = {}
    for code, (tk, bc, s, e) in D.INITIAL_SCHEDULE.items():
        jid = job_ids[code]
        a[jid] = Assignment(jid, techs[tk].id, bays[bc].id, X(s), X(e))
    for code, st in (D.ACTIVE_JOBS.items() if live else []):
        job = db.get(Job, job_ids[code])
        tech_key = D.INITIAL_SCHEDULE[code][0]
        started = timeutil.from_min(X(st), today, zone)
        job.status, job.actual_start, job.last_tech_id = "active", started, techs[tech_key].id
        elapsed = D.DEMO_START - st
        job.remaining_minutes = job.est_minutes - elapsed
        job.remaining_at = timeutil.from_min(X(D.DEMO_START), today, zone)
        db.add(TimeEntry(job_id=job.id, technician_id=techs[tech_key].id, started_at=started))
        for jp in db.scalars(select(JobPart).where(JobPart.job_id == job.id, JobPart.status == "reserved")):
            p = db.get(Part, jp.part_id)
            p.on_hand -= jp.qty
            p.reserved -= jp.qty
            jp.status = "issued"
            ledger.post_cogs(db, d.id, jp, p)
        db.get(RepairOrder, job.ro_id).status = "active"
    for code in D.INITIAL_SCHEDULE:
        j = db.get(Job, job_ids[code])
        if j.status == "unscheduled":
            j.status = "scheduled"
    unassigned = {str(job_ids["J-105"]): f"Awaiting dispatch (vehicle due {timeutil.fmt_min_label(X(D.H(11)))})"}
    db.flush()
    db.flush()
    ctx = state.build(db, d.id, today, published_override=a)
    pub = dict(a)
    pub.update(ctx.snap.fixed)
    viol = guardian.validate(ctx.snap, pub, {int(k): v for k, v in unassigned.items()})
    if viol:
        raise RuntimeError("Seeded schedule is invalid: " + "; ".join(v.message for v in viol))
    ver = ScheduleVersion(dealership_id=d.id, date=today, version=1, assignments=state.assignments_to_json(a),
                          unassigned=unassigned, locks={}, actor_id=mgr.id,
                          reason=reason, diff=[], validation=[], metrics={},
                          triggering=[])
    db.add(ver)
    db.flush()
    db.add(ScheduleHead(dealership_id=d.id, date=today, version=1, version_id=ver.id))


def workshop_maps(db: Session, d: Dealership) -> dict | None:
    """Look up the fictional workshop's people, bays, catalogue and parts (for booking another practice day).
    Returns None when anything the practice day needs is missing (e.g. a judge deactivated a demo customer)."""
    sx = (d.settings or {}).get("sandbox")
    em = (lambda e: e.replace("@", f"+{sx}@")) if sx else (lambda e: e)  # noqa: E731

    def by_email(e):
        return db.scalars(select(User).where(User.email == em(e), User.dealership_id == d.id)).first()

    mgr = by_email("manager@demo.tekqubit.in")
    techs, customers, vehicles = {}, {}, {}
    for t in D.TECHNICIANS:
        u = by_email(f"{t['key']}@demo.tekqubit.in")
        tech = db.scalars(select(Technician).where(Technician.user_id == u.id)).first() if u else None
        if tech is None:
            return None
        techs[t["key"]] = tech
    for c in D.CUSTOMERS:
        u = by_email(c["email"])
        cust = db.scalars(select(Customer).where(Customer.user_id == u.id)).first() if u else None
        if cust is None:
            return None
        customers[c["key"]] = cust
        for v in c["vehicles"]:
            veh = db.scalars(select(Vehicle).where(Vehicle.customer_id == cust.id,
                                                   Vehicle.registration == v["reg"])).first()
            if veh is None:
                return None
            vehicles[v["key"]] = veh
    bays = {b.code: b for b in db.scalars(select(Bay).where(Bay.dealership_id == d.id))}
    services = {s.code: s for s in db.scalars(select(ServiceCatalog).where(ServiceCatalog.dealership_id == d.id))}
    parts = {p.sku: p for p in db.scalars(select(Part).where(Part.dealership_id == d.id))}
    if (mgr is None or any(b["code"] not in bays for b in D.BAYS) or any(x["code"] not in services for x in D.SERVICES)
            or any(p["sku"] not in parts for p in D.PARTS)):
        return None
    return {"mgr": mgr, "techs": techs, "bays": bays, "services": services, "parts": parts, "customers": customers,
            "vehicles": vehicles}

def ensure_production_admin(db: Session):
    s = get_settings()
    if db.scalars(select(User).where(User.role == "manager")).first():
        return
    if not s.bootstrap_manager_email or not s.bootstrap_manager_password:
        import logging
        logging.getLogger("tekqubit").warning(
            "No manager account exists and BOOTSTRAP_MANAGER_EMAIL / BOOTSTRAP_MANAGER_PASSWORD are not set: "
            "nobody can sign in. Set both and restart to create the first manager.")
        print("WARNING: no manager account; set BOOTSTRAP_MANAGER_EMAIL and BOOTSTRAP_MANAGER_PASSWORD")
        return
    d = db.scalars(select(Dealership)).first()
    if d is None:
        d = Dealership(name="My Dealership", timezone="Asia/Kolkata", settings={"tax_rate_bp": 1800})
        db.add(d)
        db.flush()
        ledger.ensure_accounts(db, d.id)
    from .security import check_password_policy
    check_password_policy(s.bootstrap_manager_password)
    db.add(User(dealership_id=d.id, email=s.bootstrap_manager_email.strip().lower(), role="manager", name="Administrator",
                password_hash=hash_password(s.bootstrap_manager_password)))
    # starter service & parts catalogue (no people, vehicles or bookings); stock starts at zero
    if not db.scalars(select(ServiceCatalog).where(ServiceCatalog.dealership_id == d.id)).first():
        for sv in D.SERVICES:
            db.add(ServiceCatalog(dealership_id=d.id, code=sv["code"], name=sv["name"], required_skill=sv["skill"],
                                  min_proficiency=sv["min_prof"], certification=sv["cert"], bay_capability=sv["bay"],
                                  duration_min=sv["minutes"], labor_paise=sv["labor"] * 100,
                                  parts=[{"sku": sku, "qty": q} for sku, q in sv["parts"]]))
        for pt in D.PARTS:
            db.add(Part(dealership_id=d.id, sku=pt["sku"], name=pt["name"], unit_price_paise=pt["price"] * 100,
                        unit_cost_paise=pt["cost"] * 100, on_hand=0, reserved=0))
    db.commit()


class AlreadyLoaded(Exception):
    """Practice data exists already. Not an error: startup and repeated runs keep the existing data."""


def load_practice(db: Session, *, replace: bool = False, now: dt.datetime | None = None,
                  sandbox: str | None = None, starter: bool = False) -> str:
    """Explicit, opt-in practice data for an ISOLATED installation. Never overwrites a real dealership."""
    from . import practice_leave
    from .services import calendar
    existing = db.scalars(select(Dealership)).first()
    if sandbox:
        if db.scalars(select(User).where(User.email == f"manager+{sandbox}@demo.tekqubit.in")).first():
            raise SystemExit(f"Sandbox '{sandbox}' already exists; choose another name.")
    elif existing is not None:
        if not (existing.settings or {}).get("practice"):
            raise SystemExit("This database already holds a real dealership. Practice data is only for an empty, "
                             "isolated installation; nothing was changed.")
        if not replace:
            raise AlreadyLoaded("Practice data is already loaded; nothing was changed. "
                                "Use --replace to rebuild it (practice data only).")
        reset_all(db)
    zone = timeutil.tz("Asia/Kolkata")
    now = now or timeutil.real_now()
    if starter:
        d = seed(db, date=timeutil.local_date(now, zone), mode="future", sandbox=sandbox, starter=True)
        d.settings = {**(d.settings or {}), "demo_ready": True, "demo_packs": []}
        db.commit()
        return ("Starter workshop created: manager, parts counter, 4 technicians, 4 bays, services and parts in "
                "stock. No customers or bookings: create them in the app.")
    date, shift, mode = plan_practice(now, zone)
    d = seed(db, date=date, shift=shift, mode=mode, sandbox=sandbox)
    db.flush()
    today = timeutil.local_date(now, zone)
    nm = timeutil.to_min(now, today, zone)
    hours = calendar.day_hours(d, today)
    emergency = today if (mode == "live" and hours and nm < hours[1] - 150) else None
    after = calendar.next_open_day(d, (emergency or date) + dt.timedelta(days=1))
    planned = calendar.next_open_day(d, after + dt.timedelta(days=1)) if emergency else after
    notes = practice_leave.build(db, d, emergency_date=emergency, planned_date=planned, example_date=date)
    # completion marker, written in the LAST commit: a practice dealership without it was interrupted mid-seed
    d.settings = {**(d.settings or {}), "demo_ready": True,
                  "demo_packs": [{"base": str(date), "story": str(planned), "tag": ""}]}
    db.commit()
    who = f" (sandbox '{sandbox}': every e-mail has +{sandbox} before the @)" if sandbox else ""
    return (f"Practice workshop loaded for {timeutil.fmt_date(date)} "
            f"({'live: the story starts now' if mode == 'live' else 'bookings for the next open day; nothing has arrived yet'})"
            f"{who}.\n" + "\n".join(notes))


def main():
    ap = argparse.ArgumentParser(description="Database setup. Without options: migrate and create the first manager "
                                             "from BOOTSTRAP_MANAGER_*. --practice: load fictional practice data.")
    ap.add_argument("--practice", action="store_true", help="load fictional practice data (empty DB only)")
    ap.add_argument("--replace", action="store_true", help="with --practice: rebuild existing PRACTICE data")
    ap.add_argument("--starter", action="store_true",
                    help="with --practice: workshop set-up only (staff, bays, services, parts stock), no bookings")
    ap.add_argument("--sandbox", help="with --practice: add a separate fictional workshop, e.g. --sandbox judge2")
    args = ap.parse_args()
    init_schema()
    with SessionLocal() as db:
        if args.practice:
            try:
                print(load_practice(db, replace=args.replace, sandbox=args.sandbox, starter=args.starter))
            except AlreadyLoaded as e:      # idempotent: a repeated run is a success, never a crash/restart loop
                print(str(e))
                print("Database ready.")
                return
            sx = f"+{args.sandbox}" if args.sandbox else ""
            print(f"Practice sign-ins (fictional): manager{sx}@demo.tekqubit.in / Manager@123, "
                  f"parts{sx}@demo.tekqubit.in / Parts@123, priya{sx}@demo.tekqubit.in / Tech@123, "
                  f"mike{sx}@demo.tekqubit.in / Tech@123, neha{sx}@demo.tekqubit.in / Customer@123")
        else:
            ensure_production_admin(db)
    print("Database ready.")


if __name__ == "__main__":
    main()
