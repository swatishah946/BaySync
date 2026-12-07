from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..models import (Appointment, IdempotencyKey, Invoice, Job, Notification, Quote, RepairOrder, User, Vehicle)
from ..security import customer_of, customer_only
from ..services import billing, ops
from ..views import appointment_view, customer_ro, invoice_view, quote_view, vehicle_view, zone_of

router = APIRouter(prefix="/api/customer", tags=["customer"])
C = Depends(customer_only)


@router.get("/home")
def home(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    zone = zone_of(db, user.dealership_id)
    vehicles = [vehicle_view(v) for v in db.scalars(select(Vehicle).where(Vehicle.customer_id == c.id))]
    appts = [appointment_view(db, a, zone) for a in db.scalars(
        select(Appointment).where(Appointment.customer_id == c.id).order_by(Appointment.slot_start.desc()).limit(20))]
    upcoming = [a for a in appts if a["status"] in ("booked", "confirmed", "prechecked", "arrived")]
    pending_quotes = [quote_view(db, q, zone, for_customer=True) for q in db.scalars(
        select(Quote).join(RepairOrder, RepairOrder.id == Quote.ro_id)
        .where(RepairOrder.customer_id == c.id, Quote.status == "sent"))]
    unpaid = [invoice_view(db, i, zone) for i in db.scalars(select(Invoice).where(
        Invoice.customer_id == c.id, Invoice.status == "issued"))]
    unpaid = [i for i in unpaid if i["balance_paise"] > 0]
    active_ros = []
    for ro in db.scalars(select(RepairOrder).where(RepairOrder.customer_id == c.id,
                                                   RepairOrder.status.in_(["open", "active", "ready", "invoiced"]))):
        v = db.get(Vehicle, ro.vehicle_id)
        from ..services.assistant import _deadline_status
        jobs = list(db.scalars(select(Job).where(Job.ro_id == ro.id)))
        done = sum(1 for j in jobs if j.status == "completed")
        live = [j for j in jobs if j.status not in ("declined", "deferred")]
        stage = ("Ready for collection" if ro.status in ("ready", "invoiced") else
                 "In progress" if any(j.status == "active" for j in jobs) else
                 "Checked in" if ro.arrived_at else "Expected")
        active_ros.append({"id": ro.id, "number": ro.number, "status": ro.status, "vehicle": f"{v.make} {v.model}",
                           "registration": v.registration, "stage": stage,
                           "progress": f"{done}/{len(live)} services done" if live else None,
                           "services": [j.name for j in live],
                           "requested_deadline": timeutil.fmt_time(ro.requested_deadline, zone),
                           "requested_deadline_status": _deadline_status(ro) if ro.requested_deadline else None,
                           "pending_quote_ids": [q["id"] for q in pending_quotes if q["ro_id"] == ro.id],
                           "arrived": ro.arrived_at is not None,
                           "promised_pickup": timeutil.fmt_time(ro.promised_pickup, zone),
                           "confirmed_pickup": timeutil.fmt_time(ro.committed_pickup or ro.promised_pickup, zone),
                           "collected": ro.collected_at is not None, "date": str(ro.date)})
    recent = [{"id": n.id, "title": n.title, "body": n.body, "at": timeutil.fmt_dt(n.created_at, zone),
               "read": n.read_at is not None} for n in db.scalars(
        select(Notification).where(Notification.recipient_id == user.id, Notification.channel == "in_app",
                                   Notification.status == "delivered").order_by(Notification.id.desc()).limit(6))]
    return {"customer": {"name": c.name, "phone": c.phone, "email": c.email}, "vehicles": vehicles,
            "upcoming": upcoming, "active_ros": active_ros, "pending_quotes": pending_quotes,
            "unpaid_invoices": unpaid, "recent": recent}


class AskIn(BaseModel):
    previous: str = Field(default="", max_length=1800)
    question: str = Field(min_length=2, max_length=500)
    ro_id: int | None = None


@router.post("/assistant")
def ask(body: AskIn, user: User = C, db: Session = Depends(get_db)):
    """'Ask about my service': answers from THIS customer's visit data only; never changes anything."""
    from ..services import assistant
    return assistant.answer(db, user, customer_of(db, user), body.question, body.ro_id, body.previous)


class DeadlineIn(BaseModel):
    time: str = Field(pattern=r"^\d{2}:\d{2}$")
    confirm: bool


@router.post("/ros/{ro_id}/deadline-request")
def deadline_request(ro_id: int, body: DeadlineIn, user: User = C, db: Session = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(422, "Please confirm the request first")
    from ..services import assistant
    out = assistant.request_deadline(db, user, customer_of(db, user), ro_id, body.time)
    db.commit()
    return out


class RescheduleIn(BaseModel):
    preferred: str = Field(default="Another day", max_length=200)
    confirm: bool


@router.post("/ros/{ro_id}/reschedule-request")
def reschedule_request(ro_id: int, body: RescheduleIn, user: User = C, db: Session = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(422, "Please confirm the request first")
    from ..services import assistant
    out = assistant.request_reschedule(db, user, customer_of(db, user), ro_id, body.preferred)
    db.commit()
    return out


@router.get("/vehicles")
def vehicles(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    return [vehicle_view(v) for v in db.scalars(select(Vehicle).where(Vehicle.customer_id == c.id))]


class VehicleIn(BaseModel):
    make: str = Field(min_length=2, max_length=60)
    model: str = Field(min_length=1, max_length=60)
    registration: str = Field(min_length=4, max_length=20)
    vin: str = Field(min_length=11, max_length=17)
    mileage: int = Field(ge=0, le=2_000_000)


@router.post("/vehicles")
def add_vehicle(body: VehicleIn, user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    v = Vehicle(customer_id=c.id, make=body.make, model=body.model, registration=body.registration.upper(),
                vin=body.vin.upper(), mileage=body.mileage)
    db.add(v)
    db.commit()
    return vehicle_view(v)


@router.get("/slots")
def slots(date: str, service_ids: str, user: User = C, db: Session = Depends(get_db)):
    return ops.available_slots(db, user.dealership_id, dt.date.fromisoformat(date),
                               [int(x) for x in service_ids.split(",") if x])


class EstimateIn(BaseModel):
    service_ids: list[int]


@router.post("/estimate")
def estimate(body: EstimateIn, user: User = C, db: Session = Depends(get_db)):
    from ..models import ServiceCatalog
    svcs = [db.get(ServiceCatalog, i) for i in body.service_ids]
    if not svcs or any(s is None or s.dealership_id != user.dealership_id for s in svcs):
        raise HTTPException(422, "Unknown service")
    return {**ops.estimate_paise(db, svcs), "minutes": sum(s.duration_min for s in svcs)}


class BookIn(BaseModel):
    vehicle_id: int
    service_ids: list[int] = Field(min_length=1)
    slot_start: dt.datetime
    waiting: bool = False
    concerns: str | None = Field(None, max_length=1000)


def _idem(db, user, key, scope):
    if not key:
        return None
    row = db.get(IdempotencyKey, f"{user.id}:{scope}:{key}")
    return row.response if row else None


def _save_idem(db, user, key, scope, resp):
    if key:
        db.add(IdempotencyKey(key=f"{user.id}:{scope}:{key}", user_id=user.id, scope=scope, response=resp))


@router.post("/bookings")
def book(body: BookIn, idempotency_key: str | None = Header(None), user: User = C, db: Session = Depends(get_db)):
    prior = _idem(db, user, idempotency_key, "booking")
    if prior:
        return prior
    c = customer_of(db, user)
    a = ops.book(db, user, customer=c, vehicle_id=body.vehicle_id, service_ids=body.service_ids,
                 slot_start=body.slot_start, waiting=body.waiting, concerns=body.concerns)
    resp = appointment_view(db, a, zone_of(db, user.dealership_id))
    _save_idem(db, user, idempotency_key, "booking", resp)
    db.commit()
    return resp


@router.get("/appointments")
def appointments(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    zone = zone_of(db, user.dealership_id)
    return [appointment_view(db, a, zone) for a in db.scalars(
        select(Appointment).where(Appointment.customer_id == c.id).order_by(Appointment.slot_start.desc()))]


def _appt(db, user, aid):
    c = customer_of(db, user)
    a = db.get(Appointment, aid)
    if a is None or a.customer_id != c.id:
        raise HTTPException(404, "Appointment not found")
    return c, a


@router.get("/appointments/{aid}")
def appointment(aid: int, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    zone = zone_of(db, user.dealership_id)
    v = appointment_view(db, a, zone)
    ro = db.scalars(select(RepairOrder).where(RepairOrder.appointment_id == a.id)).one_or_none()
    if ro:
        from ..models import Job
        v["jobs"] = [{"code": j.code, "name": j.name, "status": "in progress" if j.status == "active" else
                      ("done" if j.status == "completed" else ("not required" if j.status in ("deferred", "declined")
                                                               else "planned"))}
                     for j in db.scalars(select(Job).where(Job.ro_id == ro.id).order_by(Job.id))]
    return v


@router.post("/appointments/{aid}/confirm")
def confirm(aid: int, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    ops.confirm_attendance(db, user, c, aid)
    db.commit()
    return {"ok": True}


class PrecheckIn(BaseModel):
    mileage: int | None = Field(None, ge=0)
    vin: str | None = None
    phone: str | None = None
    concerns: str | None = None


@router.post("/appointments/{aid}/precheck")
def precheck(aid: int, body: PrecheckIn, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    ops.precheck(db, user, c, aid, mileage=body.mileage, vin=body.vin, phone=body.phone, concerns=body.concerns)
    db.commit()
    return {"ok": True}


class LateIn(BaseModel):
    minutes: int


@router.post("/appointments/{aid}/late")
def late(aid: int, body: LateIn, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    ops.report_late(db, user, c, aid, body.minutes)
    db.commit()
    return {"ok": True}


class CancelIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/appointments/{aid}/cancel")
def cancel(aid: int, body: CancelIn, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    ops.cancel(db, user, a, body.reason)
    db.commit()
    return {"ok": True}


class ReschedIn(BaseModel):
    slot_start: dt.datetime


@router.post("/appointments/{aid}/reschedule")
def reschedule(aid: int, body: ReschedIn, user: User = C, db: Session = Depends(get_db)):
    c, a = _appt(db, user, aid)
    ops.reschedule(db, user, c, aid, body.slot_start)
    db.commit()
    return {"ok": True}


@router.get("/quotes")
def quotes(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    zone = zone_of(db, user.dealership_id)
    rows = db.scalars(select(Quote).join(RepairOrder, RepairOrder.id == Quote.ro_id)
                      .where(RepairOrder.customer_id == c.id, Quote.status.in_(["sent", "decided"]))
                      .order_by(Quote.id.desc()))
    return [quote_view(db, q, zone, for_customer=True) for q in rows]


def _quote(db, user, qid) -> Quote:
    q = db.get(Quote, qid)
    if q is None:
        raise HTTPException(404, "Quote not found")
    customer_ro(db, user, q.ro_id)
    if q.status not in ("sent", "decided"):
        raise HTTPException(404, "Quote not found")
    return q


@router.get("/quotes/{qid}")
def quote(qid: int, user: User = C, db: Session = Depends(get_db)):
    return quote_view(db, _quote(db, user, qid), zone_of(db, user.dealership_id), for_customer=True)


class DecisionIn(BaseModel):
    decisions: dict[int, str]
    revision: int


@router.post("/quotes/{qid}/decision")
def decide(qid: int, body: DecisionIn, idempotency_key: str | None = Header(None), user: User = C,
           db: Session = Depends(get_db)):
    prior = _idem(db, user, idempotency_key, f"quote{qid}")
    if prior:
        return prior
    q = _quote(db, user, qid)
    ops.decide_quote(db, user, q, body.decisions, revision=body.revision, method="digital")
    resp = quote_view(db, q, zone_of(db, user.dealership_id), for_customer=True)
    _save_idem(db, user, idempotency_key, f"quote{qid}", resp)
    db.commit()
    return resp


@router.get("/invoices")
def invoices(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    zone = zone_of(db, user.dealership_id)
    return [invoice_view(db, i, zone) for i in db.scalars(
        select(Invoice).where(Invoice.customer_id == c.id, Invoice.status.in_(["issued", "void"]))
        .order_by(Invoice.id.desc()))]


def _inv(db, user, iid) -> Invoice:
    c = customer_of(db, user)
    inv = db.get(Invoice, iid)
    if inv is None or inv.customer_id != c.id or inv.status == "draft":
        raise HTTPException(404, "Invoice not found")
    return inv


@router.get("/invoices/{iid}")
def invoice(iid: int, user: User = C, db: Session = Depends(get_db)):
    return invoice_view(db, _inv(db, user, iid), zone_of(db, user.dealership_id))


@router.get("/invoices/{iid}/pdf")
def invoice_pdf(iid: int, user: User = C, db: Session = Depends(get_db)):
    inv = _inv(db, user, iid)
    return Response(billing.render_pdf(db, inv), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{inv.number}.pdf"'})


class PayIn(BaseModel):
    amount_paise: int = Field(gt=0)
    outcome: str = Field("success", pattern="^(success|fail)$")


@router.post("/invoices/{iid}/pay")
def pay(iid: int, body: PayIn, idempotency_key: str | None = Header(None), user: User = C,
        db: Session = Depends(get_db)):
    """DEMO payment simulator — no card data is collected or processed. Disabled outside demo mode: a production
    deployment must integrate a real payment gateway (not included) or take payment at the desk."""
    from ..models import Dealership
    if not ((db.get(Dealership, user.dealership_id).settings or {}).get("practice")):
        raise HTTPException(403, "Online payment is not enabled for this dealership. Please pay at the service desk (cash or UPI).")
    _inv(db, user, iid)
    p, created = billing.record_payment(db, user, iid, amount_paise=body.amount_paise, method="simulator",
                                        idempotency_key=idempotency_key or "", simulate=body.outcome)
    db.commit()
    inv = db.get(Invoice, iid)
    return {"payment": {"reference": p.reference, "status": p.status, "amount_paise": p.amount_paise,
                        "failure_reason": p.failure_reason}, "replayed": not created,
            "invoice": invoice_view(db, inv, zone_of(db, user.dealership_id))}


@router.post("/ros/{ro_id}/collect")
def collect(ro_id: int, user: User = C, db: Session = Depends(get_db)):
    ro = customer_ro(db, user, ro_id)
    billing.acknowledge_collection(db, user, ro)
    db.commit()
    return {"ok": True}


class ProfileIn(BaseModel):
    name: str | None = None
    phone: str | None = None


@router.get("/profile")
def profile(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    return {"name": c.name, "phone": c.phone, "email": c.email}


@router.patch("/profile")
def update_profile(body: ProfileIn, user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    if body.name:
        c.name = user.name = body.name
    if body.phone:
        c.phone = user.phone = body.phone
    db.commit()
    return {"ok": True}
