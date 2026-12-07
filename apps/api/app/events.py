"""Transactional event + outbox + notification helpers.

emit() writes an Event (audit record) and an OutboxEntry in the caller's
transaction, so a business fact, its audit record and its outbox entry commit
or roll back together. The relay (workers/relay.py) later publishes to Redis
Streams and assigns the monotonic delivery sequence.
"""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .models import Counter, Dealership, Event, Notification, OutboxEntry, User

PLANNING_EVENT_TYPES = {
    "part.delayed", "part.received", "part.problem", "part.ordered", "job.overrun", "job.early_finish",
    "job.duration_revised", "job.completed", "technician.absent", "technician.break_extended",
    "technician.returned", "appointment.no_show", "appointment.cancelled", "appointment.late",
    "appointment.rescheduled", "ro.walk_in", "quote.decided", "checkin.correction", "job.paused",
    "resource.changed", "job.created",
}


def emit(db: Session, dealership_id: int, type: str, *, actor: User | None = None, entity: str | None = None,
         entity_id: int | None = None, entity_revision: int | None = None, payload: dict | None = None,
         roles: Iterable[str] = ("manager",), users: Iterable[int] = (), correlation_id: str | None = None,
         schedule_version: int | None = None, planning: bool | None = None) -> Event:
    ev = Event(id=uuid.uuid4(), dealership_id=dealership_id, type=type, actor_id=actor.id if actor else None,
               actor_role=actor.role if actor else "system", correlation_id=correlation_id or uuid.uuid4().hex[:16],
               entity=entity, entity_id=entity_id, entity_revision=entity_revision,
               schedule_version=schedule_version, payload=payload or {},
               audience={"roles": sorted(set(roles)), "users": sorted(set(int(u) for u in users))},
               planning=(type in PLANNING_EVENT_TYPES) if planning is None else planning)
    db.add(ev)
    db.flush()
    db.add(OutboxEntry(event_id=ev.id))
    if ev.planning:
        db.query(Dealership).filter(Dealership.id == dealership_id).update(
            {Dealership.ops_revision: Dealership.ops_revision + 1})
    return ev


def notify(db: Session, ev: Event, recipient_ids: Iterable[int], type: str, title: str, body: str,
           data: dict | None = None, channels: Iterable[str] = ("in_app",), requires_ack: bool = False,
           send_after: dt.datetime | None = None) -> None:
    for rid in set(recipient_ids):
        for ch in channels:
            stmt = pg_insert(Notification).values(
                dealership_id=ev.dealership_id, recipient_id=rid, event_id=ev.id, channel=ch, type=type,
                title=title[:300], body=body, data=data or {}, requires_ack=requires_ack,
                status="queued" if (ch != "in_app" or send_after) else "delivered", send_after=send_after,
            ).on_conflict_do_nothing(constraint="uq_notification_dedup")
            db.execute(stmt)


def users_with_role(db: Session, dealership_id: int, role: str) -> list[int]:
    return list(db.scalars(select(User.id).where(User.dealership_id == dealership_id, User.role == role,
                                                User.active.is_(True))))


def next_number(db: Session, dealership_id: int, name: str) -> int:
    stmt = pg_insert(Counter).values(dealership_id=dealership_id, name=name, value=1).on_conflict_do_update(
        index_elements=["dealership_id", "name"], set_={"value": Counter.value + 1}).returning(Counter.value)
    return int(db.execute(stmt).scalar_one())
