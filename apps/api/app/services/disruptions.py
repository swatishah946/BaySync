"""Disruption cases: one record per real-world condition, with an explicit outcome.

Open states    detected → analyzing → plans_ready | awaiting_decision | needs_intervention
Closed states  resolved (handled, e.g. by a published schedule version) | no_impact (keep current schedule)
               | superseded

Every case ends in one of three useful outcomes (stored in `outcome.kind`):
  recommendation  — a validated plan is ready for the manager
  keep            — keep the current schedule, with the reason
  intervention    — a person must act: `owner` (manager | parts | desk) and `next_action` say who and what
and is closed as `handled` when a published version, an arrival, a receipt etc. settles it.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..events import emit, notify, users_with_role
from ..models import Disruption, Event, User

OPEN = ("detected", "analyzing", "plans_ready", "awaiting_decision", "needs_intervention")
CLOSED = ("resolved", "no_impact", "superseded")

FAMILY_LABEL = {
    "parts": "Parts delayed / received",
    "parts_overdue": "Parts ETA passed",
    "no_show": "Customer not arrived",
    "late_arrival": "Late arrival",
    "walk_in": "Urgent walk-in",
    "tech_absence": "Technician absent / extended break",
    "duration": "Job overrun / early finish",
    "extra_work": "Extra work approved",
    "checkin_mismatch": "Check-in details mismatch",
    "appointment": "Appointment change (cancel / late / reschedule)",
    "manual": "Manual replan",
    "deadline_request": "Customer deadline request",
}
OWNER_LABEL = {"manager": "Service manager", "parts": "Parts counter", "desk": "Service desk"}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)   # real time: debounce/coalescing must never depend on a test clock


def raise_(db: Session, *, dealership_id: int, date: dt.date, family: str, source: str, reason: str,
           condition_key: str, severity: str = "medium", entity: dict | None = None, fact: Event | None = None,
           planning: bool = True, actor: User | None = None, status: str | None = None,
           fingerprint: str | None = None, owner: str | None = None, next_action: str | None = None) -> Disruption:
    """Create or merge (dedupe by open condition) a case.

    A repeated observation of an UNCHANGED fact (same condition and fingerprint) never reopens a case that was
    already handled; a genuinely new fact (different fingerprint) opens a traceable follow-up."""
    d = db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                            Disruption.condition_key == condition_key,
                                            Disruption.status.in_(OPEN)).with_for_update()).one_or_none()
    if d is None and fingerprint:
        done = db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                                   Disruption.condition_key == condition_key,
                                                   Disruption.fingerprint == fingerprint,
                                                   Disruption.status.in_(CLOSED))).first()
        if done is not None:
            return done
    now = _now()
    fact_row = {"event_id": str(fact.id) if fact else None, "type": fact.type if fact else None,
                "reason": reason, "at": now.isoformat()}
    initial = status or ("detected" if planning else ("needs_intervention" if owner else "awaiting_decision"))
    if d is None:
        prev = db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                                   Disruption.condition_key == condition_key)
                          .order_by(Disruption.id.desc())).first()
        ent = dict(entity or {})
        if prev is not None:
            ent["follows_case"] = prev.id
        d = Disruption(dealership_id=dealership_id, date=date, family=family, source=source, severity=severity,
                       reason=reason, status=initial, condition_key=condition_key, entity=ent,
                       facts=[fact_row], impact={}, outcome={}, fingerprint=fingerprint, owner=owner,
                       next_action=next_action)
        if initial == "needs_intervention":
            d.outcome = {"kind": "intervention", "owner": owner, "next_action": next_action}
        db.add(d)
        db.flush()
        created = True
    else:
        d.facts = list(d.facts or []) + [fact_row]
        d.reason = reason
        d.severity = max(d.severity, severity, key=["low", "medium", "high", "critical"].index)
        if fingerprint:
            d.fingerprint = fingerprint
        if entity:
            d.entity = {**(d.entity or {}), **entity}
        if planning:
            d.status = "detected"
            d.outcome = {"kind": "analyzing"}
        elif owner:
            d.owner, d.next_action = owner, next_action
        created = False
    d.updated_at = now
    ev = emit(db, dealership_id, "disruption.detected" if created else "disruption.updated", actor=actor,
              entity="disruption", entity_id=d.id,
              payload={"id": d.id, "family": family, "severity": d.severity, "reason": reason, "status": d.status,
                       "date": str(date)},
              roles=("manager",) + (("parts",) if owner == "parts" else ()), planning=False)
    if created:
        notify(db, ev, users_with_role(db, dealership_id, "manager"), "disruption",
               f"{FAMILY_LABEL.get(family, family)}: {source}", reason,
               {"disruption_id": d.id, "family": family, "severity": severity, "date": str(date)})
    return d


def set_status(db: Session, d: Disruption, status: str, *, resolution: str | None = None, impact: dict | None = None,
               owner: str | None = None, next_action: str | None = None, outcome: dict | None = None):
    if status == "escalated":   # legacy name: escalation means an OPEN intervention, never a closed case
        status = "needs_intervention"
    d.status = status
    if impact is not None:
        d.impact = impact
    if resolution:
        d.resolution = resolution
    if status == "needs_intervention":
        d.owner = owner or d.owner or "manager"
        d.next_action = next_action or d.next_action or "Decide how to handle the affected work"
        d.outcome = outcome or {"kind": "intervention", "owner": d.owner, "next_action": d.next_action}
        d.resolved_at = None
    elif outcome is not None:
        d.outcome = outcome
    elif status == "plans_ready":
        d.outcome = {"kind": "recommendation"}
    d.updated_at = _now()
    if status in CLOSED:
        d.resolved_at = d.updated_at
    emit(db, d.dealership_id, "disruption.updated", entity="disruption", entity_id=d.id,
         payload={"id": d.id, "family": d.family, "status": status, "date": str(d.date)},
         roles=("manager",) + (("parts",) if d.owner == "parts" else ()), planning=False)


def close(db: Session, d: Disruption, *, kind: str, label: str, resolution: str, actor: User | None = None,
          version: int | None = None, status: str = "resolved"):
    """Close a case with a recorded outcome (who/what/when) kept in history."""
    zone = None
    try:
        from ..models import Dealership
        zone = timeutil.tz(db.get(Dealership, d.dealership_id))
    except Exception:  # noqa: BLE001
        pass
    at = timeutil.record_now()
    d.resolved_version = version or d.resolved_version
    d.resolved_by_id = actor.id if actor else d.resolved_by_id
    set_status(db, d, status, resolution=resolution,
               outcome={"kind": kind, "label": label, "version": version, "actor": actor.name if actor else None,
                        "at": timeutil.fmt_time(at, zone) if zone else None, "at_iso": at.isoformat()})


def open_for(db: Session, dealership_id: int, *, condition_key: str) -> Disruption | None:
    return db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                               Disruption.condition_key == condition_key,
                                               Disruption.status.in_(OPEN)).with_for_update()).one_or_none()
