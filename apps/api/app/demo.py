"""Self-initialising, restart-safe demo environment (enabled only with DEMO_MODE=true).

Startup (called from the FastAPI lifespan, before the server accepts requests):
  1. migrations, retried while the database is still waking up (Supabase / Render cold starts);
  2. with DEMO_MODE=true, under a Postgres advisory lock (overlapping deploys never initialise twice):
       empty database             -> create the fictional practice dealership, accounts and scenarios (one run);
       practice dealership, ready -> keep every row as it is (judges' actions survive restarts and redeploys);
       practice, interrupted seed -> rebuild only if nobody has used it yet, otherwise report and keep it;
       real dealership            -> never touched, no fictional data is added;
     DEMO_RESET_ID=<new value> resets the PRACTICE data exactly once (the value is remembered in the database);
  3. without DEMO_MODE: the normal first-manager bootstrap (BOOTSTRAP_MANAGER_*), unchanged.

Rolling scenarios (real dates, no fake clock): the practice story is a "scenario pack" — a fully booked workshop
day plus Priya's pending leave request on the next open day. When the newest pack's leave day is no longer in the
future, a new pack is ADDED on the next free open days (nothing is deleted or reset). This runs at startup and every
DEMO_REFRESH_MINUTES from the monitor worker, so a judge who opens the site days later still finds an upcoming day
with real decisions to make.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from . import demo_data as D
from . import timeutil
from .config import get_settings
from .db import SessionLocal, engine
from .models import (Appointment, Dealership, Event, Job, JobPart, Part, RepairOrder, ScheduleHead,
                     ScheduleVersion, Technician, TechnicianAvailability, User)

log = logging.getLogger("demo")

LOCK_KEY = 777002
DEMO_EMAILS = (["manager@demo.tekqubit.in", "parts@demo.tekqubit.in"]
               + [f"{t['key']}@demo.tekqubit.in" for t in D.TECHNICIANS]
               + [c["email"] for c in D.CUSTOMERS])

# per-process status for /api/health (no secrets)
STATUS: dict = {"enabled": False, "state": "off", "detail": "", "scenario": None, "checked_at": None}
_last_refresh = 0.0
_refresh_guard = threading.Lock()


class DemoInitError(RuntimeError):
    pass


def _safe(exc: BaseException) -> str:
    """Error text for logs with the database password removed."""
    msg = f"{type(exc).__name__}: {exc}".splitlines()[0][:400]
    try:
        pw = make_url(get_settings().database_url).password
        if pw:
            msg = msg.replace(str(pw), "***")
    except Exception:  # noqa: BLE001
        pass
    return msg


def _set(state: str, detail: str = "", **extra):
    STATUS.update(enabled=get_settings().demo_mode, state=state, detail=detail,
                  checked_at=timeutil.real_now().isoformat(), **extra)


# --------------------------------------------------------------------------------------------- migrations
def migrate_with_retry(attempts: int | None = None) -> None:
    """Apply migrations. Connection failures (database asleep, waking up, network) are retried with backoff
    (DB_CONNECT_ATTEMPTS, default 6, about 1 minute in total); migration errors are NOT retried and fail the
    startup with the real error."""
    import os
    from .seed import init_schema
    attempts = attempts or max(1, int(os.getenv("DB_CONNECT_ATTEMPTS", "6")))
    delay = 2.0
    for i in range(1, attempts + 1):
        try:
            init_schema()
            return
        except OperationalError as e:
            if i == attempts:
                log.error("Database unreachable after %d attempts: %s", attempts, _safe(e))
                raise
            log.warning("Database not reachable yet (attempt %d/%d): %s. Retrying in %.0fs.", i, attempts, _safe(e),
                        delay)
            time.sleep(delay)
            delay = min(delay * 2, 30)
        except Exception as e:  # noqa: BLE001
            log.error("Database migration failed: %s", _safe(e))
            raise


# --------------------------------------------------------------------------------------------- locking
def _with_lock(fn, *, wait_s: float = 180.0, blocking: bool = True):
    """Run fn() while holding a cluster-wide advisory lock on a dedicated connection.
    Returns (True, result) or (False, None) if the lock could not be taken (non-blocking / timeout)."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        deadline = time.monotonic() + wait_s
        while True:
            if conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar():
                break
            if not blocking or time.monotonic() > deadline:
                return False, None
            time.sleep(1.0)
        try:
            return True, fn()
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})


# --------------------------------------------------------------------------------------------- classification
def _primary(db: Session) -> Dealership | None:
    return db.scalars(select(Dealership).order_by(Dealership.id)).first()


STARTER_EMAILS = DEMO_EMAILS[:2 + len(D.TECHNICIANS)]       # manager, parts counter, technicians


def expected_accounts(d: Dealership) -> list[str]:
    return STARTER_EMAILS if (d.settings or {}).get("starter") else DEMO_EMAILS


def missing_accounts(db: Session, d: Dealership) -> list[str]:
    want = expected_accounts(d)
    rows = db.scalars(select(User.email).where(User.dealership_id == d.id, User.active.is_(True),
                                               User.email.in_(want))).all()
    have = set(rows)
    return [e for e in want if e not in have]


def _has_human_activity(db: Session, d: Dealership) -> bool:
    """Has anybody signed in to this workshop yet? (Seeding itself never signs in.)"""
    return db.scalar(select(Event.id).where(Event.dealership_id == d.id, Event.type == "auth.login").limit(1)) \
        is not None


def _legacy_packs(db: Session, d: Dealership) -> list[dict]:
    """Practice data seeded before scenario packs were recorded: infer its story days from the data."""
    stories = db.scalars(select(TechnicianAvailability.date).join(
        Technician, Technician.id == TechnicianAvailability.technician_id).where(
        Technician.dealership_id == d.id, TechnicianAvailability.reason.like("%(practice data)%"))).all()
    bases = db.scalars(select(ScheduleVersion.date).where(
        ScheduleVersion.dealership_id == d.id, ScheduleVersion.version == 1,
        ScheduleVersion.reason.like("Initial day plan (practice data%"))).all()
    if not stories and not bases:
        return []
    return [{"base": str(min(bases)) if bases else None, "story": str(max(stories or bases)), "tag": "", "legacy": True}]


# --------------------------------------------------------------------------------------------- startup init
def ensure_demo(now: dt.datetime | None = None) -> dict:
    """Idempotent practice initialisation (DEMO_MODE). Safe to call on every start and from several instances."""
    s = get_settings()

    def work():
        from .seed import AlreadyLoaded, load_practice, reset_all
        with SessionLocal() as db:
            d = _primary(db)
            reset_id = (s.demo_reset_id or "").strip() or None
            if d is not None and not (d.settings or {}).get("practice"):
                _set("skipped_real_dealership", "A real dealership exists; demo data is never added to it.")
                log.warning("DEMO_MODE is on but this database holds a real dealership: no fictional data added.")
                return STATUS
            if d is not None and reset_id and (d.settings or {}).get("demo_reset_id") != reset_id:
                log.warning("DEMO_RESET_ID changed: rebuilding the PRACTICE data once (practice dealership only).")
                reset_all(db)
                d = None
            if d is not None:
                missing = missing_accounts(db, d)
                ready = (d.settings or {}).get("demo_ready")
                if not missing:
                    if not ready:     # seeded before the completion marker existed: adopt it, change nothing else
                        d.settings = {**(d.settings or {}), "demo_ready": True,
                                      "demo_packs": (d.settings or {}).get("demo_packs") or _legacy_packs(db, d)}
                        db.commit()
                    _set("ready", "Practice data present; existing data kept.")
                    log.info("Demo data present (%d demo accounts active); nothing was changed.",
                             len(expected_accounts(d)))
                    return STATUS
                if ready or _has_human_activity(db, d):
                    _set("needs_repair", f"{len(missing)} demo account(s) missing or inactive: "
                                         f"{', '.join(missing[:6])}. Data kept. Set a new DEMO_RESET_ID to rebuild.")
                    log.error("Demo data is incomplete (%s missing) and has been used; NOT overwritten. "
                              "To rebuild the practice data once, set DEMO_RESET_ID to a new value and redeploy.",
                              ", ".join(missing))
                    return STATUS
                log.warning("Interrupted practice seed detected (no activity yet): rebuilding it.")
                reset_all(db)
            try:
                msg = load_practice(db, now=now, starter=s.demo_data != "full")
            except AlreadyLoaded:            # another instance finished first (cannot happen under the lock)
                _set("ready", "Practice data present; existing data kept.")
                return STATUS
            if reset_id:
                d = _primary(db)
                d.settings = {**(d.settings or {}), "demo_reset_id": reset_id}
                db.commit()
            log.info("Practice workshop created. %s", msg.replace("\n", " | "))
            _set("created", "Practice dealership and demo accounts created.")
            return STATUS

    got, result = _with_lock(work, wait_s=180)
    if not got:
        raise DemoInitError("Timed out waiting for another instance to finish demo initialisation.")
    refresh_scenarios(now=now, blocking=True)
    return result


def startup() -> None:
    """Everything the API needs before it accepts requests. Raises (and logs) on genuine failures."""
    s = get_settings()
    migrate_with_retry()
    if s.demo_mode:
        try:
            ensure_demo()
        except Exception as e:
            _set("error", _safe(e))
            log.error("Demo initialisation FAILED: %s", _safe(e))
            raise
    else:
        from .seed import ensure_production_admin
        STATUS.update(enabled=False, state="off")
        with SessionLocal() as db:
            ensure_production_admin(db)   # first manager from BOOTSTRAP_MANAGER_*; never touches existing data


# --------------------------------------------------------------------------------------------- rolling scenarios
def _free_open_day(db: Session, d: Dealership, after: dt.date) -> dt.date | None:
    """First open day after `after` with no bookings, no published plan and no leave yet (never mixes a new scenario
    into a day judges already use)."""
    from .services import calendar
    day = after
    for _ in range(45):
        day = calendar.next_open_day(d, day + dt.timedelta(days=1))
        busy = (db.get(ScheduleHead, (d.id, day)) is not None
                or db.scalar(select(Appointment.id).where(Appointment.dealership_id == d.id,
                                                          Appointment.date == day).limit(1)) is not None
                or db.scalar(select(RepairOrder.id).where(RepairOrder.dealership_id == d.id,
                                                          RepairOrder.date == day).limit(1)) is not None
                or db.scalar(select(TechnicianAvailability.id).join(
                    Technician, Technician.id == TechnicianAvailability.technician_id).where(
                    Technician.dealership_id == d.id, TechnicianAvailability.date == day).limit(1)) is not None)
        if not busy:
            return day
    return None


def _release_stale_reservations(db: Session, d: Dealership, today: dt.date) -> int:
    """Practice only: stock reserved for jobs on PAST practice days that never started goes back on the shelf, so
    many scenario days do not exhaust the fictional inventory. Started/finished work is never touched."""
    rows = db.execute(select(JobPart, Part).join(Job, Job.id == JobPart.job_id).join(
        RepairOrder, RepairOrder.id == Job.ro_id).join(Part, Part.id == JobPart.part_id).where(
        RepairOrder.dealership_id == d.id, RepairOrder.date < today, JobPart.status == "reserved",
        Job.status.in_(("unscheduled", "scheduled")))).all()
    for jp, p in rows:
        p.reserved = max(0, p.reserved - jp.qty)
        jp.status = "needed"
    return len(rows)


def restock_for_day(db: Session, d: Dealership, tag: str) -> int:
    """Practice only: make sure the fictional parts shelf can cover one more practice day (judges may have used the
    stock). Recorded as a stock receipt at cost in the ledger, like the opening inventory."""
    from .services import ledger
    need: dict[str, int] = {}
    svc = {x["code"]: x for x in D.SERVICES}
    for ro_d in D.REPAIR_ORDERS:
        for jd in ro_d["jobs"]:
            if jd["code"] in D.JOB_PART_STATE:
                continue                                   # that part is on order in the story (not from the shelf)
            for sku, qty in (jd.get("parts_override") or svc[jd["service"]]["parts"]):
                need[sku] = need.get(sku, 0) + qty
    cost = 0
    for sku, qty in need.items():
        p = db.scalars(select(Part).where(Part.dealership_id == d.id, Part.sku == sku).with_for_update()).first()
        if p is None:
            continue
        short = qty - (p.on_hand - p.reserved)
        if short > 0:
            p.on_hand += short
            cost += short * p.unit_cost_paise
    if cost:
        ledger.post(db, d.id, source_type="opening", source_id=None, source_ref=f"PRACTICE-RESTOCK{tag}",
                    memo="Practice data: fictional stock top-up for a new scenario day",
                    lines=[("1200", cost, 0), ("3000", 0, cost)])
    return cost


def _refresh(db: Session, now: dt.datetime | None) -> str:
    from . import practice_leave
    from .seed import book_day, workshop_maps
    d = _primary(db)
    if d is None or not (d.settings or {}).get("practice") or not (d.settings or {}).get("demo_ready"):
        return "not a ready practice dealership"
    if (d.settings or {}).get("starter"):
        return "starter workshop: no practice scenarios (bookings are made in the app)"
    zone = timeutil.tz(d)
    today = timeutil.local_date(now or timeutil.real_now(), zone)
    packs = list((d.settings or {}).get("demo_packs") or [])
    upcoming = [p for p in packs if p.get("story") and dt.date.fromisoformat(p["story"]) > today]
    if upcoming:
        STATUS["scenario"] = upcoming[-1]
        return f"upcoming scenario on {upcoming[-1]['story']}"
    m = workshop_maps(db, d)
    if m is None:
        return "demo workshop data was changed (a demo person, bay or catalogue item is missing); no new scenario"
    base = _free_open_day(db, d, today)
    story = _free_open_day(db, d, base) if base else None
    if base is None or story is None:
        return "no free open days in the next weeks"
    tag = f"-{base:%y%m%d}"
    if db.scalar(select(RepairOrder.id).where(RepairOrder.dealership_id == d.id,
                                              RepairOrder.number == "RO-1042" + tag)) is not None:
        return "scenario already booked"
    released = _release_stale_reservations(db, d, today)
    restock_for_day(db, d, tag)
    book_day(db, d, m, base, mode="future", tag=tag,
             reason="Demo scenario day (practice data, Guardian-validated)")
    db.flush()
    # the leave story publishes its own plan (that commit also stores the booked day atomically with it)
    practice_leave.build(db, d, emergency_date=None, planned_date=story, example_date=None, tag=tag)
    d = db.get(Dealership, d.id)
    pack = {"base": str(base), "story": str(story), "tag": tag, "created": timeutil.real_now().isoformat()}
    d.settings = {**(d.settings or {}), "demo_packs": (packs + [pack])[-30:]}
    db.commit()
    STATUS["scenario"] = pack
    log.info("New demo scenario: workshop day %s, Priya's leave request %s (released %d stale reservations).",
             base, story, released)
    return f"new scenario: {base} + {story}"


def refresh_scenarios(now: dt.datetime | None = None, *, blocking: bool = False) -> str:
    """Add a new scenario pack when the newest one is no longer upcoming. Never deletes or resets anything.
    Failures are logged and leave the existing data as it was (the app keeps running)."""
    if not get_settings().demo_mode:
        return "demo mode off"

    def work():
        with SessionLocal() as db:
            try:
                return _refresh(db, now)
            except Exception as e:  # noqa: BLE001
                db.rollback()
                log.warning("Demo scenario refresh skipped: %s", _safe(e))
                return f"refresh failed: {_safe(e)}"

    try:
        got, res = _with_lock(work, wait_s=60 if blocking else 0, blocking=blocking)
    except Exception as e:  # noqa: BLE001
        log.warning("Demo scenario refresh skipped: %s", _safe(e))
        return f"refresh failed: {_safe(e)}"
    return res if got else "another instance is refreshing"


# --------------------------------------------------------------------------------------------- simulated arrivals
import re as _re

_PRACTICE_RO = {r["number"] for r in D.REPAIR_ORDERS} | {"RO-2101", "RO-2102", "RO-2103", "RO-2201", "RO-2202",
                                                          "RO-2203"}
_RO_RX = _re.compile(r"^(RO-\d{4})(-\d{6})?$")


def is_practice_visit(number: str | None) -> bool:
    m = _RO_RX.match(number or "")
    return bool(m) and m.group(1) in _PRACTICE_RO


def simulate_arrivals(db: Session, d: Dealership, now: dt.datetime, date: dt.date) -> int:
    """DEMO_MODE only. The practice customers are fictional and cannot check themselves in, so on a scenario day
    their cars "arrive" at the booked time (recorded as a simulated check-in with the vehicle's own VIN and
    mileage). Without this, every fictional booking turns into a no-show case once its time passes and nobody is at
    the service desk. Judges' own bookings, cancelled visits and recorded no-shows are never touched."""
    from .events import emit
    from .models import Vehicle
    s = get_settings()
    if not (s.demo_mode and s.demo_simulate_arrivals and (d.settings or {}).get("practice")):
        return 0
    zone = timeutil.tz(d)
    n = 0
    for ro in db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == d.id, RepairOrder.date == date,
                                                   RepairOrder.arrived_at.is_(None), RepairOrder.status == "open",
                                                   RepairOrder.expected_arrival.is_not(None),
                                                   RepairOrder.expected_arrival <= now).with_for_update(
                                                       skip_locked=True)):
        if not is_practice_visit(ro.number):
            continue
        from .models import Disruption, SlotOffer
        if db.scalar(select(SlotOffer.id).where(SlotOffer.ro_id == ro.id).limit(1)) is not None:
            continue                       # someone already offered this customer another time: leave it to them
        handled = db.scalar(select(Disruption.id).where(Disruption.condition_key == f"noshow:{ro.id}",
                                                         Disruption.owner != "desk").limit(1))
        if handled is not None:
            continue                       # a person took over the arrival question for this visit
        appt = db.get(Appointment, ro.appointment_id) if ro.appointment_id else None
        if appt is not None and appt.status not in ("booked", "confirmed", "prechecked"):
            continue
        v = db.get(Vehicle, ro.vehicle_id)
        ro.arrived_at = ro.expected_arrival
        ro.verified_vin, ro.verified_mileage, ro.verification_status = v.vin, v.mileage, "ok"
        ro.checkin_evidence = {**(ro.checkin_evidence or {}), "mileage_source": "simulated (practice data)",
                               "recorded_by": "Practice data: fictional customer arrived on time",
                               "at": ro.expected_arrival.isoformat()}
        ro.revision += 1
        if appt is not None:
            appt.status = "arrived"
            appt.revision += 1
        emit(db, d.id, "vehicle.arrived", entity="repair_order", entity_id=ro.id, entity_revision=ro.revision,
             payload={"ro_id": ro.id, "ro": ro.number, "at": timeutil.fmt_time(ro.expected_arrival, zone),
                      "simulated": True}, roles=("manager", "technician", "parts"), planning=False)
        n += 1
    return n


def maybe_refresh(now: dt.datetime | None = None) -> None:
    """Called from the monitor worker: at most once every DEMO_REFRESH_MINUTES per process."""
    global _last_refresh
    s = get_settings()
    if not s.demo_mode:
        return
    with _refresh_guard:
        if time.monotonic() - _last_refresh < s.demo_refresh_minutes * 60:
            return
        _last_refresh = time.monotonic()
    refresh_scenarios(now=now)
