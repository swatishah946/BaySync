"""Combined worker entrypoint: outbox relay, planner, monitor and notification dispatcher.

python -m app.workers.main

Each loop is independent, uses its own DB sessions and survives transient failures. Committed events
are never lost: the relay publishes from the durable outbox table and retries until Redis accepts them;
consumers dedupe by durable event id.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time

import redis
from sqlalchemy import func, select, text, update

from .. import timeutil
from ..config import get_settings
from ..db import SessionLocal
from ..events import emit, users_with_role
from ..models import (Dealership, Disruption, Event, Job, JobPart, Notification, OutboxEntry, Part, ProcessedEvent,
                      RepairOrder, ScheduleHead, Technician, TimeEntry)
from ..services import disruptions as dsvc
from ..services import planning, state

log = logging.getLogger("worker")
STREAM = "tq:events"
RELAY_LOCK = 424242


def relay_once(db, r) -> int:
    """Publish up to 200 committed outbox entries in commit order; assign delivery seq; mark published."""
    got = db.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": RELAY_LOCK}).scalar()
    if not got:
        return 0
    rows = db.execute(select(OutboxEntry, Event).join(Event, Event.id == OutboxEntry.event_id)
                      .where(OutboxEntry.published_at.is_(None)).order_by(OutboxEntry.id).limit(200)
                      .with_for_update(skip_locked=True, of=OutboxEntry)).all()
    n = 0
    for ob, ev in rows:
        if ev.seq is None:
            ev.seq = db.execute(text("SELECT nextval('event_delivery_seq')")).scalar()
        msg = {"id": str(ev.id), "seq": ev.seq, "dealership_id": ev.dealership_id, "type": ev.type,
               "payload": ev.payload, "audience": ev.audience, "schedule_version": ev.schedule_version,
               "planning": ev.planning}
        r.xadd(STREAM, {"data": json.dumps(msg, default=str)}, maxlen=20000, approximate=True)
        ob.published_at = timeutil.real_now()
        ob.attempts += 1
        n += 1
    db.commit()
    return n


def planner_once(db) -> int:
    s = get_settings()
    n = 0
    for did, date in planning.pending_dates(db, s.planner_debounce_s):
        try:
            res = planning.analyze(db, did, date)
            db.commit()
            n += 1
            log.info("planner %s %s -> %s", did, date, res.get("status"))
        except Exception as e:  # noqa: BLE001
            db.rollback()
            log.exception("planner failed: %s", e)
    return n


def monitor_once(db) -> int:
    s = get_settings()
    n = 0
    if s.demo_mode:            # keep an upcoming practice scenario on the real calendar (gated, never raises)
        from ..demo import maybe_refresh
        maybe_refresh()
    for d in db.scalars(select(Dealership)):
        zone = timeutil.tz(d)
        now = timeutil.now(db, d.id)
        date = timeutil.local_date(now, zone)
        nm = timeutil.to_min(now, date, zone)
        _, ver = state.published(db, d.id, date)
        pub = state.assignments_from_json(ver.assignments) if ver else {}

        def open_exists(key):
            return db.scalar(select(Disruption.id).where(Disruption.dealership_id == d.id,
                                                         Disruption.condition_key == key,
                                                         Disruption.status.in_(dsvc.OPEN + ("escalated",)))) is not None

        # 1) overrun: active job past planned end with no technician report
        for j in db.scalars(select(Job).join(RepairOrder, RepairOrder.id == Job.ro_id)
                            .where(Job.dealership_id == d.id, Job.status == "active", RepairOrder.date == date)):
            a = pub.get(j.id)
            if not a or nm <= a.end + s.overrun_grace_min:
                continue
            el = int((now - j.remaining_at).total_seconds() // 60) if j.remaining_at else 0
            if j.remaining_minutes - el > 0:
                continue  # technician's own revised estimate still covers it
            key = f"duration:{j.id}"
            if open_exists(key):
                continue
            j.remaining_minutes, j.remaining_at = 15, now  # system estimate: 15 more minutes from now
            j.revision += 1
            t = db.get(Technician, j.last_tech_id) if j.last_tech_id else None
            ev = emit(db, d.id, "job.overrun", entity="job", entity_id=j.id,
                      payload={"job_id": j.id, "job": j.code, "auto": True}, roles=("manager",))
            dsvc.raise_(db, dealership_id=d.id, date=date, family="duration",
                        source=f"Overrun monitor: {j.code}{' (' + t.name + ')' if t else ''}",
                        reason=f"{j.code} is {nm - a.end} min past its planned finish {timeutil.fmt_time(timeutil.from_min(a.end, date, zone), zone)} "
                               "with no update; assuming 15 more minutes (system estimate)",
                        condition_key=key, severity="medium", entity={"job_id": j.id}, fact=ev)
            n += 1
        # 1b) DEMO_MODE: fictional practice customers arrive on time (never judges' own bookings)
        if s.demo_mode:
            from ..demo import simulate_arrivals
            n += simulate_arrivals(db, d, now, date)
        # 2) suspected no-show (only for TODAY's visits; viewing another date never triggers anything)
        for ro in db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == d.id, RepairOrder.date == date,
                                                       RepairOrder.arrived_at.is_(None),
                                                       RepairOrder.status == "open")):
            if ro.expected_arrival is None or now < ro.expected_arrival + dt.timedelta(minutes=s.no_show_grace_min):
                continue
            key = f"noshow:{ro.id}"
            if open_exists(key) or db.scalar(select(Disruption.id).where(Disruption.condition_key == key)):
                continue
            ev = emit(db, d.id, "appointment.no_show_suspected", entity="repair_order", entity_id=ro.id,
                      payload={"ro_id": ro.id, "ro": ro.number}, roles=("manager",), planning=False)
            late = int((now - ro.expected_arrival).total_seconds() // 60)
            dsvc.raise_(db, dealership_id=d.id, date=date, family="no_show", source=f"Arrival monitor: {ro.number}",
                        reason=f"Vehicle not arrived {late} min after expected {timeutil.fmt_time(ro.expected_arrival, zone)}.",
                        condition_key=key, severity="medium", entity={"ro_id": ro.id}, fact=ev, planning=False,
                        fingerprint=ro.expected_arrival.isoformat(), owner="desk",
                        next_action="Confirm arrival, record a late arrival, or confirm the customer is not coming")
            n += 1
        # 2a) expiring slot holds
        from ..services import offers as _offers
        n += _offers.expire_due(db)
        # 2b) reconcile: an open overdue-arrival case can never contradict what the desk already recorded
        #     (arrival, cancellation, confirmed no-show, or the visit moved to another day)
        for dd, ro in db.execute(select(Disruption, RepairOrder).join(
                RepairOrder, Disruption.condition_key == func.concat("noshow:", RepairOrder.id))
                .where(Disruption.dealership_id == d.id, Disruption.status.in_(dsvc.OPEN))):
            if ro.arrived_at is not None and ro.status != "cancelled":
                label = f"Vehicle arrived at {timeutil.fmt_time(ro.arrived_at, zone)}"
                why = "Reconciled: the vehicle is recorded as arrived"
            elif ro.status in ("cancelled", "closed", "invoiced") and dd.status in ("needs_intervention",
                                                                                   "awaiting_decision"):
                # a confirmed no-show first re-checks the freed slot (detected/analyzing/plans_ready); once that
                # check is over, the arrival question is answered and the case must not stay open
                noshow = (ro.close_reason or "").startswith("No-show")
                label = "No-show recorded" if noshow else "Visit cancelled"
                why = f"Reconciled: {ro.close_reason or label}"
            elif ro.date != dd.date:
                label = f"Visit moved to {timeutil.fmt_date(ro.date)}"
                why = "Reconciled: the visit was rebooked on another day"
            else:
                continue
            dsvc.close(db, dd, kind="handled", label=label, resolution=why)
        # 3) parts ETA passed but not received: a PARTS COUNTER task (does not by itself replan)
        for jp, j in db.execute(select(JobPart, Job).join(Job, Job.id == JobPart.job_id)
                                .join(RepairOrder, RepairOrder.id == Job.ro_id)
                                .where(Job.dealership_id == d.id, RepairOrder.date == date,
                                       JobPart.status.in_(["ordered", "delayed"]), JobPart.eta.is_not(None),
                                       JobPart.eta < now)):
            key = f"parts-eta:{jp.id}"
            if open_exists(key):
                continue
            p = db.get(Part, jp.part_id)
            ro = db.get(RepairOrder, j.ro_id)
            fp = jp.eta.isoformat()
            if db.scalar(select(Disruption.id).where(Disruption.condition_key == key, Disruption.fingerprint == fp)):
                continue   # this exact ETA was already handled: an unchanged observation never re-opens it
            ev = emit(db, d.id, "part.eta_passed", entity="job_part", entity_id=jp.id,
                      payload={"job_part_id": jp.id, "job": j.code}, roles=("manager", "parts"), planning=False)
            dsvc.raise_(db, dealership_id=d.id, date=date, family="parts_overdue",
                        source=f"{p.name} for {ro.number}",
                        reason=f"{p.name} was expected at {timeutil.fmt_dt(jp.eta, zone)} from "
                               f"{jp.supplier or 'supplier'} and is not received yet.",
                        condition_key=key, severity="medium",
                        entity={"job_id": j.id, "ro_id": ro.id, "job_part_id": jp.id, "part": p.name,
                                "eta": timeutil.fmt_dt(jp.eta, zone), "supplier": jp.supplier},
                        fact=ev, planning=False, fingerprint=fp, owner="parts",
                        next_action="Confirm receipt, enter a revised ETA, or compare suppliers")
            n += 1
    db.commit()
    return n


def notifier_once(db) -> int:
    """Deliver coalesced/queued notifications. Customer pickup notices are only sent if their schedule version is
    still the latest published one (superseded notices are cancelled)."""
    now = timeutil.real_now()
    rows = list(db.scalars(select(Notification).where(Notification.status == "queued")
                           .where((Notification.send_after.is_(None)) | (Notification.send_after <= now))
                           .order_by(Notification.id).limit(200).with_for_update(skip_locked=True)))
    n = 0
    for nt in rows:
        if nt.type == "pickup.changed":
            ver = (nt.data or {}).get("version")
            ro_id = (nt.data or {}).get("ro_id")
            ro = db.get(RepairOrder, ro_id) if ro_id else None
            h = db.get(ScheduleHead, (nt.dealership_id, ro.date)) if ro else None
            newer = db.scalar(select(Notification.id).where(
                Notification.type == "pickup.changed", Notification.recipient_id == nt.recipient_id,
                Notification.channel == nt.channel, Notification.id > nt.id,
                Notification.data["ro_id"].as_integer() == ro_id))
            if (h and ver and h.version != ver) or newer:
                nt.status = "cancelled"
                continue
        nt.status = "delivered" if nt.channel == "in_app" else "sent"   # mock SMS/email adapter: persisted outbox
        n += 1
        if nt.channel == "in_app":
            emit(db, nt.dealership_id, "notification.delivered", entity="notification", entity_id=nt.id,
                 payload={"type": nt.type}, roles=(), users=(nt.recipient_id,), planning=False)
    db.commit()
    return n


def _loop(name, fn, interval, stop: threading.Event, needs_redis=False):
    s = get_settings()
    r = redis.Redis.from_url(s.redis_url) if needs_redis else None
    hb = redis.Redis.from_url(s.redis_url)
    while not stop.is_set():
        try:
            with SessionLocal() as db:
                fn(db, r) if needs_redis else fn(db)
            try:
                hb.set(f"tq:worker:{name}", str(time.time()), ex=120)   # worker status for /api/health
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            log.warning("%s loop error: %s", name, e)
            time.sleep(1)
        stop.wait(interval)


def start_threads(stop: threading.Event | None = None) -> threading.Event:
    s = get_settings()
    stop = stop or threading.Event()
    for name, fn, iv, rr in [("relay", relay_once, 0.15, True), ("planner", planner_once, 0.5, False),
                             ("monitor", monitor_once, s.monitor_interval_s, False),
                             ("notifier", notifier_once, 1.0, False)]:
        threading.Thread(target=_loop, args=(name, fn, iv, stop, rr), name=f"worker-{name}", daemon=True).start()
    return stop


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from ..seed import init_schema
    init_schema()
    stop = start_threads()
    log.info("workers started (relay, planner, monitor, notifier)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
