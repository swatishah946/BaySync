"""Leave approval, cross-day slot offers and the manager briefing (release 1.3)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..models import RepairOrder, SlotOffer, TechnicianAvailability, User
from ..security import current_user, customer_of, customer_only, manager_only, tech_of, tech_only
from ..services import ai, briefing, leave as lsvc, offers as osvc
from ..views import scoped, zone_of

router = APIRouter(prefix="/api", tags=["recovery"])
M, T, C = Depends(manager_only), Depends(tech_only), Depends(customer_only)


def _date(db, user, s: str | None) -> dt.date:
    if s:
        try:
            return dt.date.fromisoformat(s)
        except ValueError:
            raise HTTPException(422, "date must be YYYY-MM-DD")
    return timeutil.local_date(timeutil.now(db, user.dealership_id), zone_of(db, user.dealership_id))


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


# ------------------------------------------------------------------------------------ technician: request leave
class LeaveIn(BaseModel):
    date: str
    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    end: str = Field(pattern=r"^\d{2}:\d{2}$")
    reason: str = Field(default="", max_length=300)


@router.post("/tech/leave-requests")
def request_leave(body: LeaveIn, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    av = lsvc.request_planned(db, user, tech, dt.date.fromisoformat(body.date), _hm(body.start), _hm(body.end),
                              body.reason)
    db.commit()
    return lsvc.view(db, av)


class StopIn(BaseModel):
    reason: str = Field(default="Emergency", max_length=300)
    until: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    vehicle_occupies_bay: bool | None = None


@router.post("/tech/stop-now")
def stop_now(body: StopIn, user: User = T, db: Session = Depends(get_db)):
    """'Unable to continue now': unavailable immediately, leave approval pending, manager alerted."""
    tech = tech_of(db, user)
    av = lsvc.stop_now(db, user, tech, body.reason, until_min=_hm(body.until) if body.until else None,
                       vehicle_occupies_bay=body.vehicle_occupies_bay)
    db.commit()
    return lsvc.view(db, av)


@router.get("/tech/leave-requests")
def my_leave(user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    rows = db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.technician_id == tech.id,
                                                           TechnicianAvailability.request_kind.is_not(None))
                      .order_by(TechnicianAvailability.id.desc()).limit(20))
    return {"operational_status": tech.operational_status, "requests": [lsvc.view(db, a) for a in rows]}


# ------------------------------------------------------------------------------------ manager: decide leave
@router.get("/manager/leave-requests")
def leave_requests(user: User = M, db: Session = Depends(get_db)):
    from ..models import Technician
    q = (select(TechnicianAvailability).join(Technician, Technician.id == TechnicianAvailability.technician_id)
         .where(Technician.dealership_id == user.dealership_id, TechnicianAvailability.request_kind.is_not(None))
         .order_by(TechnicianAvailability.id.desc()).limit(50))
    return [lsvc.view(db, a) for a in db.scalars(q)]


@router.get("/manager/leave-requests/{lid}/preview")
def leave_preview(lid: int, user: User = M, db: Session = Depends(get_db)):
    return lsvc.preview(db, user, lid)


class DecideIn(BaseModel):
    reason: str = Field(default="", max_length=300)


@router.post("/manager/leave-requests/{lid}/approve")
def approve_leave(lid: int, body: DecideIn, user: User = M, db: Session = Depends(get_db)):
    v, repeated = lsvc.decide(db, user, lid, approve=True, reason=body.reason)
    db.commit()
    return {**v, "repeated": repeated}


@router.post("/manager/leave-requests/{lid}/decline")
def decline_leave(lid: int, body: DecideIn, user: User = M, db: Session = Depends(get_db)):
    if len(body.reason.strip()) < 3:
        raise HTTPException(422, "Give a reason for declining")
    v, repeated = lsvc.decide(db, user, lid, approve=False, reason=body.reason)
    db.commit()
    return {**v, "repeated": repeated}


# ------------------------------------------------------------------------------------ manager: offers
@router.get("/manager/ros/{ro_id}/slots")
def slots(ro_id: int, from_date: str | None = None, after: str | None = None, user: User = M,
          db: Session = Depends(get_db)):
    ro = scoped(db, RepairOrder, ro_id, user)
    return osvc.find_slots(db, ro, from_date=dt.date.fromisoformat(from_date) if from_date else None,
                           not_before_min=_hm(after) if after else None)


class OfferIn(BaseModel):
    date: str
    start: int
    tech_id: int
    note: str = Field(default="", max_length=300)
    on_site: bool = False
    overnight_arrangement: str = Field(default="", max_length=200)
    occupies_lift: bool = False


@router.post("/manager/ros/{ro_id}/offers")
def make_offer(ro_id: int, body: OfferIn, user: User = M, db: Session = Depends(get_db)):
    ro = scoped(db, RepairOrder, ro_id, user)
    o = osvc.make_offer(db, user, ro, {"date": body.date, "start": body.start, "tech_id": body.tech_id},
                        note=body.note, overnight={"on_site": body.on_site,
                                                   "arrangement": body.overnight_arrangement or None,
                                                   "occupies_lift": body.occupies_lift})
    db.commit()
    return osvc.view(db, o)


@router.get("/manager/ros/{ro_id}/offers")
def ro_offers(ro_id: int, user: User = M, db: Session = Depends(get_db)):
    scoped(db, RepairOrder, ro_id, user)
    return osvc.offers_for_ro(db, ro_id)


class PhoneIn(BaseModel):
    decision: str = Field(pattern="^(accept|decline|other_time)$")
    note: str = Field(default="", max_length=300)


@router.post("/manager/offers/{oid}/phone-response")
def phone_response(oid: int, body: PhoneIn, user: User = M, db: Session = Depends(get_db)):
    """'Record phone response': the desk records what the customer said on the phone (consent channel = phone)."""
    o = scoped(db, SlotOffer, oid, user)
    out = osvc.respond(db, user, o.id, decision=body.decision, note=body.note, channel="phone")
    db.commit()
    return out


@router.post("/manager/offers/{oid}/withdraw")
def withdraw_offer(oid: int, user: User = M, db: Session = Depends(get_db)):
    o = scoped(db, SlotOffer, oid, user)
    osvc.withdraw(db, user, o, "Withdrawn by the service desk")
    db.commit()
    return osvc.view(db, o)


# ------------------------------------------------------------------------------------ customer: respond
@router.get("/customer/offers")
def my_offers(user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    ros = [r.id for r in db.scalars(select(RepairOrder).where(RepairOrder.customer_id == c.id))]
    return [osvc.view(db, o) for o in db.scalars(select(SlotOffer).where(SlotOffer.ro_id.in_(ros or [-1]))
                                                 .order_by(SlotOffer.id.desc()).limit(20))]


@router.get("/customer/offers/{oid}")
def my_offer(oid: int, user: User = C, db: Session = Depends(get_db)):
    c = customer_of(db, user)
    o = db.get(SlotOffer, oid)
    if o is None or db.get(RepairOrder, o.ro_id).customer_id != c.id:
        raise HTTPException(404, "Offer not found")
    return osvc.view(db, o)


class ReplyIn(BaseModel):
    decision: str = Field(pattern="^(accept|decline|other_time)$")
    note: str = Field(default="", max_length=300)


@router.post("/customer/offers/{oid}/respond")
def respond(oid: int, body: ReplyIn, user: User = C, db: Session = Depends(get_db)):
    out = osvc.respond(db, user, oid, decision=body.decision, note=body.note, channel="app")
    db.commit()
    return out


# ------------------------------------------------------------------------------------ manager briefing
@router.get("/manager/briefing")
def get_briefing(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    return briefing.build(db, user, _date(db, user, date))


@router.get("/manager/briefing/ai")
def briefing_ai(date: str | None = None, facts_hash: str | None = None, user: User = M,
                db: Session = Depends(get_db)):
    return briefing.with_ai(db, user, _date(db, user, date), facts_hash)


class AskIn(BaseModel):
    previous: str = Field(default="", max_length=1800)
    question: str = Field(min_length=3, max_length=400)
    date: str | None = None


@router.post("/manager/briefing/ask")
def ask(body: AskIn, user: User = M, db: Session = Depends(get_db)):
    return briefing.ask(db, user, body.question, _date(db, user, body.date), body.previous)


@router.get("/manager/ai/status")
def ai_status(user: User = M):
    """Provider, model and the last outcome per workflow (no prompts, no content, no key)."""
    from ..config import get_settings
    s = get_settings()
    return {"provider": s.ai_provider, "configured": ai.available(), "model": s.ai_model,
            "vision_model": s.ai_vision_model, "workflows": list(ai.STATUS.values())}


@router.get("/notifications/unread-count")
def unread(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from sqlalchemy import func

    from ..models import Notification
    n = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.recipient_id == user.id, Notification.channel == "in_app",
        Notification.status == "delivered", Notification.read_at.is_(None))) or 0
    return {"unread": n}


@router.get("/manager/metrics")
def metrics(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    from .. import timeutil
    from ..models import Dealership
    from ..services import metrics as msvc
    d = db.get(Dealership, user.dealership_id)
    day = dt.date.fromisoformat(date) if date else timeutil.local_date(timeutil.now(db, d.id), timeutil.tz(d))
    return msvc.compute(db, user.dealership_id, day)
