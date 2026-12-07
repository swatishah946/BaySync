from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Customer, RepairOrder, User
from ..security import current_user, manager_only
from ..services import messaging
from ..views import customer_ro, scoped

router = APIRouter(prefix="/api/messages", tags=["messages"])


@router.get("/threads")
def threads(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return messaging.list_threads(db, user)


class ThreadIn(BaseModel):
    ro_id: int | None = None
    customer_id: int | None = None
    subject: str | None = None
    body: str | None = None


@router.post("/threads")
def open_thread(body: ThreadIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.role == "customer":
        from ..security import customer_of
        c = customer_of(db, user)
        ro = customer_ro(db, user, body.ro_id) if body.ro_id else None
    elif user.role == "manager":
        if body.ro_id:
            ro = scoped(db, RepairOrder, body.ro_id, user)
            c = db.get(Customer, ro.customer_id)
        elif body.customer_id:
            ro = None
            c = scoped(db, Customer, body.customer_id, user)
        else:
            raise HTTPException(422, "ro_id or customer_id required")
    else:
        raise HTTPException(403, "Not allowed")
    conv = messaging.ensure_conversation(db, user, c, ro, body.subject)
    if body.body:
        messaging.post(db, user, conv, body.body)
    db.commit()
    return {"id": conv.id}


@router.get("/threads/{cid}")
def thread(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    conv = messaging.get_conv(db, user, cid)
    msgs = messaging.messages(db, user, conv)
    db.commit()
    ro = db.get(RepairOrder, conv.ro_id) if conv.ro_id else None
    return {"id": conv.id, "subject": conv.subject, "ro_id": conv.ro_id, "ro": ro.number if ro else None,
            "customer": db.get(Customer, conv.customer_id).name if user.role == "manager" else None,
            "messages": msgs}


class MsgIn(BaseModel):
    body: str = Field("", max_length=4000)
    internal: bool = False
    attachment_id: int | None = None
    client_id: str | None = Field(None, max_length=64)


@router.post("/threads/{cid}/messages")
def send(cid: int, body: MsgIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    conv = messaging.get_conv(db, user, cid)
    m = messaging.post(db, user, conv, body.body, internal=body.internal, attachment_id=body.attachment_id,
                       client_id=body.client_id)
    db.commit()
    return {"id": m.id}


@router.get("/threads/{cid}/suggest")
def suggest(cid: int, user: User = Depends(manager_only), db: Session = Depends(get_db)):
    conv = messaging.get_conv(db, user, cid)
    return {"text": messaging.suggest_reply(db, user, conv),
            "note": "Template suggestion – edit before sending; nothing is sent automatically."}
