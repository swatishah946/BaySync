"""Customer <-> dealership conversations. Chat text never authorizes work, changes bookings or publishes plans."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .. import timeutil
from ..events import emit, notify, users_with_role
from ..models import (Attachment, Conversation, ConversationRead, Customer, Dealership, Message, RepairOrder, User)


def can_access(db, user: User, conv: Conversation) -> bool:
    if conv.dealership_id != user.dealership_id:
        return False
    if user.role == "manager":
        return True
    if user.role == "customer":
        c = db.get(Customer, conv.customer_id)
        return c is not None and c.user_id == user.id
    return False


def get_conv(db, user, cid) -> Conversation:
    conv = db.get(Conversation, cid)
    if conv is None or not can_access(db, user, conv):
        raise HTTPException(404, "Conversation not found")
    return conv


def ensure_conversation(db, user: User, customer: Customer, ro: RepairOrder | None, subject: str | None) -> Conversation:
    if ro is not None and ro.customer_id != customer.id:
        raise HTTPException(404, "Repair order not found")
    if ro is not None:
        conv = db.scalars(select(Conversation).where(Conversation.ro_id == ro.id)).first()
        if conv:
            return conv
    conv = Conversation(dealership_id=customer.dealership_id, customer_id=customer.id, ro_id=ro.id if ro else None,
                        appointment_id=ro.appointment_id if ro else None,
                        subject=subject or (f"Service visit {ro.number}" if ro else "General enquiry"))
    db.add(conv)
    db.flush()
    return conv


def post(db, user: User, conv: Conversation, body: str, *, internal: bool = False, attachment_id: int | None = None,
         client_id: str | None = None) -> Message:
    body = (body or "").strip()
    if not body and not attachment_id:
        raise HTTPException(422, "Message is empty")
    if len(body) > 4000:
        raise HTTPException(422, "Message too long")
    if internal and user.role != "manager":
        raise HTTPException(403, "Only staff can write internal notes")
    if client_id:
        dup = db.scalars(select(Message).where(Message.conversation_id == conv.id, Message.sender_id == user.id,
                                               Message.client_id == client_id)).one_or_none()
        if dup:
            return dup
    if attachment_id:
        att = db.get(Attachment, attachment_id)
        if att is None or att.owner_user_id != user.id:
            raise HTTPException(403, "Attachment not found")
        att.customer_id = conv.customer_id
        att.ro_id = conv.ro_id
        att.customer_visible = not internal
    now = timeutil.now(db, conv.dealership_id)
    m = Message(conversation_id=conv.id, sender_id=user.id, sender_role=user.role, body=body, internal=internal,
                attachment_id=attachment_id, client_id=client_id, created_at=now)
    db.add(m)
    db.flush()
    conv.last_message_at = now
    mark_read(db, user, conv, m.id)
    cust = db.get(Customer, conv.customer_id)
    customer_users = [cust.user_id] if (cust and cust.user_id and not internal) else []
    ev = emit(db, conv.dealership_id, "message.created", actor=user, entity="conversation", entity_id=conv.id,
              payload={"conversation_id": conv.id, "message_id": m.id, "internal": internal},
              roles=("manager",), users=customer_users, planning=False)
    if user.role == "customer":
        notify(db, ev, users_with_role(db, conv.dealership_id, "manager"), "message", f"Message from {user.name}",
               body[:200], {"conversation_id": conv.id})
    elif customer_users:
        notify(db, ev, customer_users, "message", "New message from the service desk", body[:200],
               {"conversation_id": conv.id})
    return m


def mark_read(db, user, conv, message_id: int):
    stmt = pg_insert(ConversationRead).values(conversation_id=conv.id, user_id=user.id, last_read_message_id=message_id)
    stmt = stmt.on_conflict_do_update(index_elements=["conversation_id", "user_id"],
                                      set_={"last_read_message_id": func.greatest(ConversationRead.last_read_message_id,
                                                                                  message_id)})
    db.execute(stmt)


def list_threads(db, user: User) -> list[dict]:
    q = select(Conversation).where(Conversation.dealership_id == user.dealership_id)
    if user.role == "customer":
        c = db.scalars(select(Customer).where(Customer.user_id == user.id)).one_or_none()
        if c is None:
            return []
        q = q.where(Conversation.customer_id == c.id)
    elif user.role != "manager":
        raise HTTPException(403, "Not allowed")
    zone = timeutil.tz(db.get(Dealership, user.dealership_id))
    out = []
    for conv in db.scalars(q.order_by(Conversation.last_message_at.desc())):
        visible = select(Message).where(Message.conversation_id == conv.id)
        if user.role == "customer":
            visible = visible.where(Message.internal.is_(False))
        msgs = visible.subquery()
        last_read = db.scalar(select(ConversationRead.last_read_message_id).where(
            ConversationRead.conversation_id == conv.id, ConversationRead.user_id == user.id)) or 0
        unread = db.scalar(select(func.count()).select_from(msgs).where(msgs.c.id > last_read,
                                                                       msgs.c.sender_id != user.id)) or 0
        last = db.execute(select(msgs.c.body, msgs.c.sender_role, msgs.c.created_at).order_by(msgs.c.id.desc()).limit(1)).first()
        cust = db.get(Customer, conv.customer_id)
        ro = db.get(RepairOrder, conv.ro_id) if conv.ro_id else None
        out.append({"id": conv.id, "subject": conv.subject, "customer": cust.name if user.role == "manager" else None,
                    "ro_id": conv.ro_id, "ro": ro.number if ro else None, "unread": int(unread),
                    "last_message": last[0][:140] if last else None, "last_sender_role": last[1] if last else None,
                    "last_at": timeutil.fmt_dt(last[2], zone) if last else None})
    return out


def messages(db, user, conv: Conversation) -> list[dict]:
    zone = timeutil.tz(db.get(Dealership, conv.dealership_id))
    q = select(Message, User.name).join(User, User.id == Message.sender_id).where(Message.conversation_id == conv.id)
    if user.role == "customer":
        q = q.where(Message.internal.is_(False))
    rows = db.execute(q.order_by(Message.id)).all()
    others_read = {r.user_id: r.last_read_message_id for r in db.scalars(
        select(ConversationRead).where(ConversationRead.conversation_id == conv.id, ConversationRead.user_id != user.id))}
    out = []
    for m, name in rows:
        read_by_other = any(v >= m.id for v in others_read.values())
        out.append({"id": m.id, "body": m.body, "sender_id": m.sender_id, "sender_role": m.sender_role,
                    "sender": name if m.sender_role != "manager" or user.role == "manager" else "Service desk",
                    "mine": m.sender_id == user.id, "internal": m.internal, "attachment_id": m.attachment_id,
                    "created_at": m.created_at.isoformat(), "time_label": timeutil.fmt_dt(m.created_at, zone),
                    "delivery": "read" if read_by_other else "delivered"})
    if rows:
        mark_read(db, user, conv, rows[-1][0].id)
    return out


def suggest_reply(db, user, conv: Conversation) -> str:
    """Deterministic template suggestion (editable; never sent automatically)."""
    ro = db.get(RepairOrder, conv.ro_id) if conv.ro_id else None
    zone = timeutil.tz(db.get(Dealership, conv.dealership_id))
    cust = db.get(Customer, conv.customer_id)
    if ro is None:
        return f"Hi {cust.name.split()[0]}, thanks for your message. We'll get back to you shortly."
    pickup = ro.committed_pickup or ro.promised_pickup
    status = {"open": "is checked in and queued", "active": "is being worked on", "ready": "is ready for pickup",
              "invoiced": "is ready and your invoice is available", "closed": "has been completed"}.get(ro.status, "is in progress")
    return (f"Hi {cust.name.split()[0]}, your vehicle ({ro.number}) {status}. "
            + (f"Current committed pickup time is {timeutil.fmt_time(pickup, zone)}. " if pickup and ro.status in ("open", "active") else "")
            + "We'll notify you right away if anything changes.")
