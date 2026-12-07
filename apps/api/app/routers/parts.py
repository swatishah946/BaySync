from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..events import emit
from ..models import Job, JobPart, Part, RepairOrder, SupplierOffer, User, Vehicle
from ..scheduling.core import fmt_min
from ..security import require
from ..services import ops, state
from ..views import zone_of

router = APIRouter(prefix="/api/parts", tags=["parts"])
P = Depends(require("parts", "manager"))


@router.get("/request-dates")
def request_dates(user: User = P, db: Session = Depends(get_db)):
    days = select(RepairOrder.date).join(Job, Job.ro_id == RepairOrder.id).join(
        JobPart, JobPart.job_id == Job.id).where(
            RepairOrder.dealership_id == user.dealership_id, RepairOrder.status != "cancelled",
            Job.status.notin_(["deferred", "declined"]), JobPart.status != "issued")
    return db.scalars(days.distinct().order_by(RepairOrder.date.desc())).all()


@router.get("/requests")
def requests(date: str | None = None, user: User = P, db: Session = Depends(get_db)):
    """Job part requirements for a service date (default today). Shortages and the nearest required-by first."""
    import datetime as _dt
    zone = zone_of(db, user.dealership_id)
    now = timeutil.now(db, user.dealership_id)
    date = _dt.date.fromisoformat(date) if date else timeutil.local_date(now, zone)
    _, ver = state.published(db, user.dealership_id, date)
    pub = state.assignments_from_json(ver.assignments) if ver else {}
    offers = {}
    for o in db.scalars(select(SupplierOffer).where(SupplierOffer.dealership_id == user.dealership_id)):
        offers.setdefault(o.part_id, 0)
        offers[o.part_id] += 1
    out = []
    rows = db.execute(select(JobPart, Part, Job, RepairOrder).join(Part, Part.id == JobPart.part_id)
                      .join(Job, Job.id == JobPart.job_id).join(RepairOrder, RepairOrder.id == Job.ro_id)
                      .where(RepairOrder.dealership_id == user.dealership_id, RepairOrder.date == date,
                             RepairOrder.status != "cancelled", Job.status.notin_(["deferred", "declined"]))
                      .order_by(JobPart.id)).all()
    for jp, p, j, ro in rows:
        v = db.get(Vehicle, ro.vehicle_id)
        a = pub.get(j.id)
        nm = timeutil.to_min(now, date, zone)
        req_by = a.start if a else None
        risk = None
        if jp.status in ("ordered", "delayed") and jp.eta and req_by is not None:
            eta_m = timeutil.to_min(jp.eta, date, zone)
            if eta_m > req_by:
                risk = f"ETA {timeutil.fmt_dt(jp.eta, zone)} is after required-by {fmt_min(req_by)}"
        if jp.status in ("needed", "problem") and p.on_hand - p.reserved < jp.qty:
            risk = "No stock available"
        out.append({"id": jp.id, "job_id": j.id, "job": j.code, "job_name": j.name, "job_status": j.status,
                    "ro": ro.number, "vehicle": f"{v.make} {v.model}", "part": p.name, "sku": p.sku, "qty": jp.qty,
                    "status": jp.status, "eta": timeutil.fmt_dt(jp.eta, zone), "supplier": jp.supplier,
                    "note": jp.note, "on_hand": p.on_hand, "reserved": p.reserved,
                    "available": p.on_hand - p.reserved, "required_by": fmt_min(req_by) if req_by is not None else "Unscheduled",
                    "required_by_min": req_by, "overdue_eta": bool(jp.eta and jp.eta < now and jp.status in ("ordered", "delayed")),
                    "alternatives": offers.get(p.id, 0), "risk": risk, "revision": jp.revision,
                    "received": jp.status in ("reserved", "issued") and "Received" in (jp.note or ""),
                    "issued": jp.status == "issued", "ro_id": ro.id})
    # shortages and overdue ETAs first, then the nearest required-by time
    out.sort(key=lambda r: (0 if r["overdue_eta"] else 1 if r["risk"] else 2 if r["status"] in ("needed", "ordered",
                                                                                             "delayed", "problem") else 3,
                            r["required_by_min"] if r["required_by_min"] is not None else 99999, r["id"]))
    return out


@router.get("/job-parts/{jp_id}/history")
def part_history(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    """Request, source, ETA revisions, reservation, receipt and issue — with actor and time."""
    from ..models import Event
    jp = ops.get_jp(db, user.dealership_id, jp_id)
    zone = zone_of(db, user.dealership_id)
    label = {"part.delayed": "ETA set / revised", "part.received": "Received", "part.reserved": "Reserved",
             "part.released": "Reservation released", "part.issued": "Issued to job", "part.ordered": "Ordered",
             "part.problem": "Problem reported", "part.eta_passed": "ETA passed (not received)"}
    rows = db.scalars(select(Event).where(Event.dealership_id == user.dealership_id,
                                          ((Event.entity == "job_part") & (Event.entity_id == jp.id)) |
                                          ((Event.entity == "job") & (Event.entity_id == jp.job_id) &
                                           Event.type.in_(["part.problem"])))
                      .order_by(Event.created_at))
    out = []
    for e in rows:
        actor = db.get(User, e.actor_id) if e.actor_id else None
        pl = e.payload or {}
        out.append({"at": timeutil.fmt_dt(e.created_at, zone), "what": label.get(e.type, e.type),
                    "actor": actor.name.split(" (")[0] if actor else "System",
                    "detail": " · ".join(str(x) for x in (pl.get("eta") and f"ETA {pl['eta']}", pl.get("supplier"),
                                                         pl.get("note")) if x)})
    return {"id": jp.id, "status": jp.status, "supplier": jp.supplier, "eta": timeutil.fmt_dt(jp.eta, zone),
            "events": out}


@router.get("/stock")
def stock(user: User = P, db: Session = Depends(get_db)):
    out = []
    for p in db.scalars(select(Part).where(Part.dealership_id == user.dealership_id).order_by(Part.name)):
        offers = [{"id": o.id, "supplier": o.supplier, "kind": o.kind, "qty": o.qty_available,
                   "unit_price_paise": o.unit_price_paise, "delivery_paise": o.delivery_paise,
                   "eta_minutes": o.eta_minutes, "reliability": o.reliability}
                  for o in db.scalars(select(SupplierOffer).where(SupplierOffer.part_id == p.id))]
        out.append({"id": p.id, "sku": p.sku, "name": p.name, "on_hand": p.on_hand, "reserved": p.reserved,
                    "available": p.on_hand - p.reserved, "unit_price_paise": p.unit_price_paise,
                    "unit_cost_paise": p.unit_cost_paise, "offers": offers})
    return out


def _jp(db, user, jp_id):
    return ops.get_jp(db, user.dealership_id, jp_id)


@router.post("/job-parts/{jp_id}/reserve")
def reserve(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    ops.reserve_part(db, user, _jp(db, user, jp_id))
    db.commit()
    return {"ok": True}


@router.post("/job-parts/{jp_id}/release")
def release(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    ops.release_part(db, user, _jp(db, user, jp_id))
    db.commit()
    return {"ok": True}


class DelayIn(BaseModel):
    eta_date: dt.date | None = None
    eta_time: dt.time | None = None
    eta_in_minutes: int | None = Field(None, ge=1, le=24 * 60)
    note: str = ""


def _eta(db, user, body: DelayIn):
    zone = zone_of(db, user.dealership_id)
    now = timeutil.now(db, user.dealership_id)
    eta = None
    if body.eta_date and body.eta_time is None:
        raise HTTPException(422, "Select a delivery time as well as a date.")
    if body.eta_time is not None:
        if body.eta_in_minutes is not None or body.eta_time.tzinfo is not None:
            raise HTTPException(422, "Enter one ETA in workshop local time.")
        day = body.eta_date or timeutil.local_date(now, zone)
        eta = dt.datetime.combine(day, body.eta_time, tzinfo=zone).astimezone(dt.timezone.utc)
    elif body.eta_in_minutes:
        eta = now + dt.timedelta(minutes=body.eta_in_minutes)
    return eta


def _open_jobs(did):
    return select(Job, RepairOrder).join(RepairOrder, RepairOrder.id == Job.ro_id).where(
        Job.dealership_id == did, RepairOrder.dealership_id == did, Job.authorized.is_(True),
        RepairOrder.status.in_(["open", "active"]),
        Job.status.in_(["active", "paused", "scheduled", "unscheduled"]))


@router.get("/request-jobs")
def request_jobs(user: User = P, db: Session = Depends(get_db)):
    rows = db.execute(_open_jobs(user.dealership_id).join(Vehicle, Vehicle.id == RepairOrder.vehicle_id)
                      .add_columns(Vehicle).order_by(RepairOrder.date, RepairOrder.number, Job.id))
    return [{"id": j.id, "date": ro.date, "label": f"{v.make} {v.model} · {j.name} · {ro.number}"}
            for j, ro, v in rows]


class RequestIn(BaseModel):
    job_id: int
    part_id: int
    qty: int = Field(ge=1, le=999)
    action: Literal["request", "delay", "receive"]
    delay: DelayIn | None = None


@router.post("/requests")
def add_request(body: RequestIn, user: User = P, db: Session = Depends(get_db)):
    row = db.execute(_open_jobs(user.dealership_id).where(Job.id == body.job_id).with_for_update()).first()
    part = db.scalar(select(Part).where(Part.id == body.part_id, Part.dealership_id == user.dealership_id))
    if row is None or part is None:
        raise HTTPException(409, "Choose an open repair job and a catalogue part from this workshop.")
    job, ro = row
    existing = db.scalar(select(JobPart).where(JobPart.job_id == job.id, JobPart.part_id == part.id))
    if existing:
        raise HTTPException(409, f"This part already has a request on {ro.date}. Open that date to update it.")
    jp = JobPart(job_id=job.id, part_id=part.id, qty=body.qty, status="needed")
    db.add(jp)
    db.flush()
    if body.action == "delay":
        if body.delay is None:
            raise HTTPException(422, "Enter the revised delivery date and time.")
        ops.mark_delayed(db, user, jp, _eta(db, user, body.delay), body.delay.note)
    elif body.action == "receive":
        ops.mark_received(db, user, jp)
    else:
        emit(db, user.dealership_id, "part.requested", actor=user, entity="job_part", entity_id=jp.id,
             roles=("parts", "manager"), payload={"job_id": job.id, "job_part_id": jp.id}, planning=True)
    db.commit()
    return {"id": jp.id, "date": ro.date}


@router.post("/job-parts/{jp_id}/delayed")
def delayed(jp_id: int, body: DelayIn, user: User = P, db: Session = Depends(get_db)):
    ops.mark_delayed(db, user, _jp(db, user, jp_id), _eta(db, user, body), body.note)
    db.commit()
    return {"ok": True}


@router.post("/job-parts/{jp_id}/received")
def received(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    ops.mark_received(db, user, _jp(db, user, jp_id))
    db.commit()
    return {"ok": True}


@router.post("/job-parts/{jp_id}/issue")
def issue(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    ops.issue_part(db, user, _jp(db, user, jp_id))
    db.commit()
    return {"ok": True}


class NoteIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)


@router.post("/job-parts/{jp_id}/problem")
def problem(jp_id: int, body: NoteIn, user: User = P, db: Session = Depends(get_db)):
    ops.report_part_problem(db, user, _jp(db, user, jp_id), body.note)
    db.commit()
    return {"ok": True}


@router.get("/job-parts/{jp_id}/sourcing")
def sourcing(jp_id: int, user: User = P, db: Session = Depends(get_db)):
    return ops.sourcing_options(db, user, _jp(db, user, jp_id))


class OrderIn(BaseModel):
    offer_id: int
    confirm: bool = False


@router.post("/job-parts/{jp_id}/order")
def order(jp_id: int, body: OrderIn, user: User = P, db: Session = Depends(get_db)):
    ops.order_from_offer(db, user, _jp(db, user, jp_id), body.offer_id, body.confirm)
    db.commit()
    return {"ok": True}
