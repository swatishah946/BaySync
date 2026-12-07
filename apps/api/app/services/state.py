"""Build planning Snapshots from persisted facts (the single bridge between DB and the pure planner)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..models import (Bay, Dealership, Job, JobPart, Part, RepairOrder, ScheduleHead, ScheduleVersion, Technician,
                      TechnicianAvailability, TimeEntry)
from ..scheduling.core import Assignment, BaySpec, JobSpec, Snapshot, TechSpec, subtract

PLANNABLE = ("unscheduled", "scheduled", "active", "paused")


def assignments_from_json(rows: list[dict]) -> dict[int, Assignment]:
    return {int(r["job_id"]): Assignment(int(r["job_id"]), int(r["tech_id"]), int(r["bay_id"]), int(r["start"]),
                                         int(r["end"]), bool(r.get("locked", False))) for r in rows or []}


def assignments_to_json(a: dict[int, Assignment]) -> list[dict]:
    return [x.to_dict() for x in sorted(a.values(), key=lambda x: (x.start, x.job_id))]


def head(db: Session, dealership_id: int, date: dt.date, lock: bool = False) -> ScheduleHead:
    q = select(ScheduleHead).where(ScheduleHead.dealership_id == dealership_id, ScheduleHead.date == date)
    if lock:
        q = q.with_for_update()
    h = db.scalars(q).one_or_none()
    if h is None:
        h = ScheduleHead(dealership_id=dealership_id, date=date, version=0, version_id=None)
        db.add(h)
        db.flush()
    return h


def published(db: Session, dealership_id: int, date: dt.date) -> tuple[int, ScheduleVersion | None]:
    h = db.scalars(select(ScheduleHead).where(ScheduleHead.dealership_id == dealership_id,
                                              ScheduleHead.date == date)).one_or_none()
    if h is None or h.version_id is None:
        return 0, None
    return h.version, db.get(ScheduleVersion, h.version_id)


@dataclass
class PlanContext:
    snap: Snapshot
    dealership: Dealership
    date: dt.date
    now: dt.datetime
    version: int
    zone: object
    jobs: dict[int, Job] = field(default_factory=dict)
    ros: dict[int, RepairOrder] = field(default_factory=dict)
    not_arrived: set[int] = field(default_factory=set)
    received: set[int] = field(default_factory=set)
    reliability: dict[int, float] = field(default_factory=dict)
    active_tech: dict[int, int] = field(default_factory=dict)
    published_locks: dict = field(default_factory=dict)


def build(db: Session, dealership_id: int, date: dt.date | None = None, *, duration_overrides: dict | None = None,
          locks: dict | None = None, published_override: dict[int, Assignment] | None = None) -> PlanContext:
    d = db.get(Dealership, dealership_id)
    zone = timeutil.tz(d)
    now = timeutil.now(db, dealership_id)
    date = date or timeutil.local_date(now, zone)
    today = timeutil.local_date(now, zone)
    if date == today:
        now_min = timeutil.to_min(now, date, zone)
    elif date > today:
        now_min = 0
    else:
        now_min = 24 * 60
    now_min = max(0, now_min)

    version, ver = published(db, dealership_id, date)
    pub = assignments_from_json(ver.assignments) if ver else {}
    pub_locks = dict(ver.locks or {}) if ver else {}
    if published_override is not None:
        pub = published_override

    techs: dict[int, TechSpec] = {}
    for t in db.scalars(select(Technician).where(Technician.dealership_id == dealership_id,
                                                 Technician.active.is_(True))):
        wins = [(t.shift_start, t.shift_end)]
        if t.break_start is not None and t.break_end is not None:
            wins = subtract(wins, (t.break_start, t.break_end))
        for av in db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.technician_id == t.id,
                                                                  TechnicianAvailability.date == date,
                                                                  TechnicianAvailability.active.is_(True))):
            wins = subtract(wins, (av.start_min, av.end_min))
        techs[t.id] = TechSpec(t.id, t.name.split()[0], {k: int(v) for k, v in (t.skills or {}).items()},
                               set(t.certifications or []), wins, (t.shift_start, t.shift_end))
    bays = {b.id: BaySpec(b.id, b.code, set(b.capabilities or []), [(b.open_min, b.close_min)])
            for b in db.scalars(select(Bay).where(Bay.dealership_id == dealership_id, Bay.active.is_(True)))}

    ros = {r.id: r for r in db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == dealership_id,
                                                                 RepairOrder.date == date,
                                                                 RepairOrder.status.notin_(["cancelled"])))}
    all_jobs = {j.id: j for j in db.scalars(select(Job).where(Job.ro_id.in_(list(ros) or [-1])))}
    job_parts: dict[int, list[tuple[JobPart, Part]]] = {}
    if all_jobs:
        for jp, p in db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id)
                                .where(JobPart.job_id.in_(list(all_jobs)))):
            job_parts.setdefault(jp.job_id, []).append((jp, p))
    open_entries = {te.job_id: te for te in db.scalars(select(TimeEntry).where(TimeEntry.ended_at.is_(None),
                                                                               TimeEntry.job_id.in_(list(all_jobs) or [-1])))}

    ctx = PlanContext(snap=None, dealership=d, date=date, now=now, version=version, zone=zone, ros=ros,
                      published_locks=pub_locks)
    jobs: dict[int, JobSpec] = {}
    fixed: dict[int, Assignment] = {}
    completed_end: dict[int, int] = {}
    ro_completed_end: dict[int, int] = {}
    deferred: dict[int, str] = {}
    overrides = {int(k): int(v) for k, v in (duration_overrides or {}).items()}
    for j in all_jobs.values():
        ro = ros[j.ro_id]
        if j.status == "completed":
            end = timeutil.to_min(j.actual_end, date, zone) or now_min
            completed_end[j.id] = end
            ro_completed_end[j.ro_id] = max(ro_completed_end.get(j.ro_id, 0), end)
            continue
        if j.status in ("deferred", "declined") or not j.authorized or j.status == "pending_auth":
            if j.status == "deferred":
                deferred[j.id] = j.defer_reason or "deferred"
            continue
        if j.status not in PLANNABLE:
            continue
        ctx.jobs[j.id] = j
        # vehicle availability
        if ro.arrived_at is not None:
            vready = timeutil.to_min(ro.arrived_at, date, zone)
        else:
            vready = timeutil.to_min(ro.expected_arrival, date, zone) if ro.expected_arrival else now_min
            vready = max(vready, now_min)  # not here yet: cannot be earlier than now
            ctx.not_arrived.add(j.ro_id)
        # parts readiness
        pr: int | None = 0
        notes = []
        src_cost = 0
        all_received = True
        for jp, p in job_parts.get(j.id, []):
            if jp.status in ("reserved", "issued"):
                continue
            all_received = False
            if jp.status == "needed":
                if p.on_hand - p.reserved >= jp.qty:
                    continue  # reservable from stock now
                pr = None
                notes.append(f"{p.name}: out of stock, not ordered")
            elif jp.status in ("ordered", "delayed") and jp.eta is not None:
                if pr is not None:
                    pr = max(pr, timeutil.to_min(jp.eta, date, zone))
                src_cost += jp.sourcing_cost_paise or 0
                if jp.reliability:
                    ctx.reliability[j.id] = min(ctx.reliability.get(j.id, 1.0), jp.reliability)
            else:
                pr = None
                notes.append(f"{p.name}: {jp.status}{' – ' + jp.note if jp.note else ''}")
        if all_received:
            ctx.received.add(j.id)
        # duration
        remaining = overrides.get(j.id, j.remaining_minutes)
        pinned = None
        if j.status == "active" and j.id in open_entries:
            te = open_entries[j.id]
            elapsed_since = int(((now - j.remaining_at).total_seconds() // 60)) if j.remaining_at else 0
            rem_now = max(5, j.remaining_minutes - max(0, elapsed_since))
            rem_now = overrides.get(j.id, rem_now)
            start_min = timeutil.to_min(te.started_at, date, zone)
            pa = pub.get(j.id)
            bay_id = pa.bay_id if pa else next(iter(bays))
            fixed[j.id] = Assignment(j.id, te.technician_id, bay_id, start_min, now_min + rem_now)
            ctx.active_tech[j.id] = te.technician_id
            dur = now_min + rem_now - start_min
        else:
            dur = remaining
            if j.status == "paused" and not j.interruptible and j.last_tech_id:
                pinned = j.last_tech_id
            elif j.status == "paused" and j.remaining_minutes < j.est_minutes:
                dur += get_settings().handover_min     # someone else continues part-done work: handover time
        jobs[j.id] = JobSpec(
            id=j.id, code=j.code, ro_id=j.ro_id, name=j.name, skill=j.required_skill, min_prof=j.min_proficiency,
            cert=j.certification, bay_cap=j.bay_capability, duration=max(1, dur), priority=j.priority,
            status=j.status, authorized=j.authorized, interruptible=j.interruptible, vehicle_ready=vready,
            parts_ready=pr, dep_job_id=j.depends_on_job_id, waiting=ro.waiting, pinned_tech=pinned,
            parts_note="; ".join(notes), sourcing_cost_paise=src_cost)
    # physical bay occupancy: a held bay is unavailable to everyone until its vehicle can work again (or leaves)
    bay_holds = {}
    for r in ros.values():
        if r.bay_hold_id and r.bay_hold_id in bays and r.status not in ("ready", "invoiced", "closed", "cancelled"):
            own = [jobs[j.id] for j in ctx.jobs.values() if j.ro_id == r.id and j.id in jobs]
            ready = [x.parts_ready for x in own if x.status == "paused"]
            until = max(ready) if ready and all(x is not None for x in ready) else max(
                [t.shift[1] for t in techs.values()] or [1080])
            until = max(until, now_min)
            if until > now_min:
                bays[r.bay_hold_id].windows = subtract(bays[r.bay_hold_id].windows, (now_min, until))
            bay_holds[r.bay_hold_id] = {"ro_id": r.id, "ro": r.number, "until": until,
                                        "reason": r.bay_hold_reason or "vehicle on lift"}
    staged = {j.id for j in ctx.jobs.values() if j.prep_state == "staged" and j.status in ("scheduled", "unscheduled")}
    ro_moves: dict[int, int] = {}
    for v in db.scalars(select(ScheduleVersion).where(ScheduleVersion.dealership_id == dealership_id,
                                                      ScheduleVersion.date == date, ScheduleVersion.version > 1)):
        for row in (v.diff or []):
            if row.get("ro_id") and row.get("before") and row.get("after") and row.get("before") != row.get("after"):
                ro_moves[int(row["ro_id"])] = ro_moves.get(int(row["ro_id"]), 0) + 1
    # locks
    locked: dict[int, Assignment] = {}
    all_locks = dict(pub_locks)
    if locks is not None:
        all_locks = dict(locks)
    for k in all_locks:
        jid = int(k)
        if jid in pub and jid in jobs and jid not in fixed:
            locked[jid] = pub[jid]
    snap = Snapshot(
        date=str(date), now=now_min, day_start=min([t.shift[0] for t in techs.values()] or [540]),
        day_end=max([t.shift[1] for t in techs.values()] or [1080]), techs=techs, bays=bays, jobs=jobs,
        published={k: v for k, v in pub.items()}, fixed=fixed, locked=locked, completed_end=completed_end,
        ro_promise={r.id: timeutil.to_min(r.promised_pickup, date, zone) for r in ros.values()
                    if r.promised_pickup is not None and r.status not in ("ready", "invoiced", "closed")},
        ro_code={r.id: r.number for r in ros.values()}, ro_waiting={r.id: r.waiting for r in ros.values()},
        ro_completed_end=ro_completed_end, deferred=deferred, bay_holds=bay_holds, staged=staged, ro_moves=ro_moves)
    _s = get_settings()
    snap.review_buffer, snap.urgent_review_buffer = _s.review_buffer_min, _s.urgent_review_buffer_min
    ctx.snap = snap
    return ctx


def effective_published(ctx: PlanContext) -> dict[int, Assignment]:
    """Published assignments restricted to plannable work, with active work at its actual interval."""
    pub = {k: v for k, v in ctx.snap.published.items() if k in ctx.snap.jobs}
    pub.update(ctx.snap.fixed)
    return pub
