from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..events import emit
from ..models import (Appointment, Bay, Customer, Disruption, Event, Finding, Job, PlanProposal, Quote, RepairOrder,
                      ScheduleVersion, Technician, User, Vehicle)
from ..scheduling import dispatch, planner
from ..scheduling.core import fmt_min
from ..security import hash_password, manager_only
from ..services import billing, board, ops, planning, schedule as ssvc, state
from ..services import disruptions as dsvc
from ..services import people
from ..config import get_settings
from ..views import appointment_view, quote_view, ro_detail, scoped, zone_of

router = APIRouter(prefix="/api/manager", tags=["manager"])
M = Depends(manager_only)


def _date(db, user, date: str | None) -> dt.date:
    if date:
        return dt.date.fromisoformat(date)
    return timeutil.local_date(timeutil.now(db, user.dealership_id), zone_of(db, user.dealership_id))


@router.get("/overview")
def overview(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    return board.overview(db, user.dealership_id, _date(db, user, date) if date else None)


@router.get("/board")
def get_board(date: str | None = None, proposal_id: int | None = None, user: User = M, db: Session = Depends(get_db)):
    prop = ssvc.get_prop(db, user.dealership_id, proposal_id) if proposal_id else None
    if prop and date and prop.date != _date(db, user, date):
        raise HTTPException(409, "This plan belongs to a different service date. Open the published board for the selected day.")
    return board.board(db, user.dealership_id, _date(db, user, date) if not prop else prop.date, prop)


# ---------------------------------------------------------------- dispatch
@router.get("/dispatch/{job_id}")
def recommend(job_id: int, proposal_id: int | None = None, user: User = M, db: Session = Depends(get_db)):
    job = scoped(db, Job, job_id, user)
    ro = db.get(RepairOrder, job.ro_id)
    prop = ssvc.get_prop(db, user.dealership_id, proposal_id) if proposal_id else None
    ctx = state.build(db, user.dealership_id, ro.date,
                      duration_overrides=prop.duration_overrides if prop else None)
    if job.id not in ctx.snap.jobs:
        raise HTTPException(409, f"{job.code} is not plannable ({job.status})")
    base = state.assignments_from_json(prop.assignments) if prop else state.effective_published(ctx)
    res = dispatch.recommend(ctx.snap, job.id, base=base)
    today = timeutil.local_date(timeutil.now(db, user.dealership_id), zone_of(db, user.dealership_id))
    res["next_search_date"] = (max(today, ro.date) + dt.timedelta(days=1)).isoformat()
    res["service_date"] = ro.date.isoformat()
    res["vehicle_arrived"] = ro.arrived_at is not None
    return res


class DispatchPick(BaseModel):
    tech_id: int
    bay_id: int
    start: int
    draft_id: int | None = None
    draft_revision: int | None = None


@router.post("/dispatch/{job_id}/draft")
def dispatch_to_draft(job_id: int, body: DispatchPick, user: User = M, db: Session = Depends(get_db)):
    """Put a chosen recommendation (or manual pick) into a draft. Never changes the live schedule."""
    job = scoped(db, Job, job_id, user)
    ro = db.get(RepairOrder, job.ro_id)
    if body.draft_id:
        prop = ssvc.get_prop(db, user.dealership_id, body.draft_id, lock=True)
    else:
        prop = ssvc.new_draft(db, user, ro.date, label=f"Dispatch {job.code}")
    prop = ssvc.apply_edit(db, user, prop, {"op": "assign", "job_id": job.id, "tech_id": body.tech_id,
                                            "bay_id": body.bay_id, "start": body.start},
                           body.draft_revision if body.draft_id else None)
    fact_rules = {"PAST_START", "VEHICLE_AVAILABILITY", "PARTS", "TECH_AVAILABILITY", "PRECEDENCE"}
    others = [v for v in prop.validation if v.get("job_id") != job.id]
    if others and all(v["rule"] in fact_rules for v in others):
        # other published work became stale since it was planned: re-slot it in the same draft (visible in diff)
        prop = ssvc.apply_edit(db, user, prop, {"op": "repair"}, prop.draft_revision)
    db.commit()
    return plan_view(db, prop)


# ---------------------------------------------------------------- disruptions & plans
@router.get("/disruptions")
def list_disruptions(status: str = "open", date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    q = select(Disruption).where(Disruption.dealership_id == user.dealership_id,
                                 Disruption.date == _date(db, user, date))
    if status == "open":
        q = q.where(Disruption.status.in_(dsvc.OPEN))
    elif status == "history":
        q = q.where(Disruption.status.in_(dsvc.CLOSED))
    zone = zone_of(db, user.dealership_id)
    order = Disruption.updated_at.desc() if status == "history" else Disruption.created_at.desc()
    return [board.disruption_view(d, zone, db) for d in db.scalars(q.order_by(order).limit(100))]


@router.get("/disruptions/{did}")
def get_disruption(did: int, user: User = M, db: Session = Depends(get_db)):
    d = scoped(db, Disruption, did, user)
    return board.disruption_view(d, zone_of(db, user.dealership_id), db)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    owner: str | None = Field(default=None, pattern="^(manager|parts|desk)$")


@router.post("/disruptions/{did}/escalate")
def escalate(did: int, body: ReasonIn, user: User = M, db: Session = Depends(get_db)):
    d = scoped(db, Disruption, did, user)
    if d.status not in dsvc.OPEN:
        raise HTTPException(409, "Disruption is not open")
    dsvc.set_status(db, d, "needs_intervention", resolution=f"Escalated by {user.name}: {body.reason}",
                    owner=body.owner or "manager", next_action=body.reason)
    db.commit()
    return {"ok": True}


@router.post("/disruptions/{did}/resolve")
def resolve_without_plan(did: int, body: ReasonIn, user: User = M, db: Session = Depends(get_db)):
    d = scoped(db, Disruption, did, user)
    if d.status not in dsvc.OPEN:
        raise HTTPException(409, "Disruption is not open")
    dsvc.close(db, d, kind="keep", label="Closed without schedule change", status="no_impact",
               resolution=f"Closed without schedule change by {user.name}: {body.reason}", actor=user)
    db.commit()
    return {"ok": True}


@router.post("/replan")
def manual_replan(body: ReasonIn, date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    res = planning.analyze(db, user.dealership_id, _date(db, user, date), actor=user, force=True,
                           manual_reason=body.reason)
    db.commit()
    return res


@router.post("/initial-plan")
def initial_plan(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    """Generate a fresh day plan from scratch (ignores current assignments except active/locked work)."""
    d = _date(db, user, date)
    ctx = state.build(db, user.dealership_id, d)
    snap = ctx.snap
    saved = snap.published
    snap.published = {}
    cands = planner.generate_candidates(snap, part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                        received=ctx.received)
    snap.published = saved
    for c in cands:
        c.diff = planner.compute_diff(snap, state.effective_published(ctx), c.assignments, c.unassigned)
    props = ssvc.persist_candidates(db, ctx, cands, disruption_ids=[], kind="initial", actor=user)
    for p in props:
        p.label = f"Initial plan – {p.label}"
    db.commit()
    return [plan_summary(db, p) for p in props]


def plan_summary(db, p: PlanProposal) -> dict:
    zone = zone_of(db, p.dealership_id)
    m = p.metrics or {}
    return {"id": p.id, "kind": p.kind, "strategy": p.strategy, "label": p.label, "engine": p.engine,
            "status": p.status, "recommended": p.recommended, "base_version": p.base_version,
            "draft_revision": p.draft_revision, "valid": not p.validation, "violations": len(p.validation or []),
            "jobs_moved": m.get("jobs_moved"), "technician_changes": m.get("technician_changes"),
            "on_time": f"{m.get('on_time_pickups')}/{m.get('pickups_with_promise')}" if m else None,
            "on_time_prob": (m.get("risk") or {}).get("mean_on_time_prob"),
            "late_minutes": m.get("deterministic_late_minutes_total"), "unassigned_count": m.get("jobs_unassigned"),
            "idle_minutes": m.get("idle_technician_minutes"), "sourcing_cost_paise": m.get("added_sourcing_cost_paise"),
            "disruption_ids": p.disruption_ids, "created_at": timeutil.fmt_dt(p.created_at, zone),
            "valid_until_label": m.get("valid_until_label"), "pickups_changed": m.get("pickups_changed") or [],
            "unassigned_reasons": [{"job_id": int(k), "job": (db.get(Job, int(k)).code if db.get(Job, int(k)) else k), "reason": v}
                                   for k, v in (p.unassigned or {}).items()],
            "superseded_reason": m.get("superseded_reason") or [], "revised_by": m.get("revised_by"),
            "source_proposal_id": p.source_proposal_id, "explanation": (p.explanation or [])[:6],
            "updated_at": timeutil.fmt_dt(p.updated_at, zone), "date": str(p.date),
            "superseded_by": m.get("superseded_by"), "comparison": m.get("comparison"),
            "waiting_late_minutes": m.get("waiting_late_minutes"), "move_cost": m.get("move_cost"),
            "imminent_moved": m.get("imminent_moved"), "staged_moved": m.get("staged_moved"),
            "late_max": m.get("deterministic_late_minutes_max"),
            "cases": [_case_brief(db, did, zone) for did in (p.disruption_ids or [])][:6],
            **people.plan_visits(db, p.diff or [], m.get("pickups_changed") or [], p.unassigned or {}, zone,
                                 get_settings().pickup_notice_threshold_min)}


def _case_brief(db, did: int, zone) -> dict:
    d = db.get(Disruption, did)
    if d is None:
        return {"id": did}
    v = people.visit(db, people.case_ro(db, d), zone)
    return {"id": d.id, "family_label": dsvc.FAMILY_LABEL.get(d.family, d.family), "reason": d.reason,
            "title": people.title(v) if v else d.source, "status": d.status}


def plan_view(db, p: PlanProposal) -> dict:
    return {**plan_summary(db, p), "assignments": p.assignments, "unassigned": p.unassigned, "locks": p.locks,
            "duration_overrides": p.duration_overrides, "metrics": p.metrics, "validation": p.validation,
            "diff": p.diff, "explanation": p.explanation, "source_proposal_id": p.source_proposal_id}


@router.get("/plans")
def list_plans(date: str | None = None, include_old: bool = False, user: User = M, db: Session = Depends(get_db)):
    q = select(PlanProposal).where(PlanProposal.dealership_id == user.dealership_id,
                                   PlanProposal.date == _date(db, user, date))
    if not include_old:
        q = q.where(PlanProposal.status.in_(["ready", "draft", "stale"]))
    out = []
    recent_stale = 0
    for p in db.scalars(q.order_by(PlanProposal.id.desc()).limit(60)):
        if p.status == "stale":
            # keep only the most recently superseded proposals so an open card can explain what happened
            if include_old or (recent_stale < 3 and ((p.metrics or {}).get("superseded_at") or (p.metrics or {}).get("revised_by"))):
                recent_stale += 1
            else:
                continue
        out.append(plan_summary(db, p))
    return out


@router.get("/plans/{pid}")
def get_plan(pid: int, user: User = M, db: Session = Depends(get_db)):
    return plan_view(db, ssvc.get_prop(db, user.dealership_id, pid))


class EditIn(BaseModel):
    op: str
    job_id: int | None = None
    other_job_id: int | None = None
    tech_id: int | None = None
    bay_id: int | None = None
    start: int | None = None
    minutes: int | None = None
    reason: str | None = None
    draft_revision: int | None = None


@router.post("/plans/{pid}/edit")
def edit_plan(pid: int, body: EditIn, user: User = M, db: Session = Depends(get_db)):
    prop = ssvc.get_prop(db, user.dealership_id, pid, lock=True)
    prop = ssvc.apply_edit(db, user, prop, body.model_dump(exclude_none=True), body.draft_revision)
    db.commit()
    return plan_view(db, prop)


@router.post("/plans/{pid}/validate")
def validate_plan(pid: int, user: User = M, db: Session = Depends(get_db)):
    prop = ssvc.get_prop(db, user.dealership_id, pid, lock=True)
    ssvc.evaluate(db, prop)
    h = state.head(db, user.dealership_id, prop.date)
    db.commit()
    v = plan_view(db, prop)
    v["head_version"] = h.version
    v["stale_base"] = h.version != prop.base_version
    return v


@router.post("/plans/{pid}/reoptimize")
def reoptimize(pid: int, user: User = M, db: Session = Depends(get_db)):
    """Re-run the planner starting from this draft (its locks and duration edits are honoured)."""
    prop = ssvc.get_prop(db, user.dealership_id, pid)
    ctx = state.build(db, user.dealership_id, prop.date, duration_overrides=prop.duration_overrides,
                      locks=prop.locks)
    base = state.assignments_from_json(prop.assignments)
    ctx.snap.locked = {int(k): base[int(k)] for k in (prop.locks or {}) if int(k) in base and int(k) in ctx.snap.jobs
                       and int(k) not in ctx.snap.fixed}
    pub_real = state.effective_published(ctx)
    ctx.snap.published = {k: v for k, v in base.items() if k in ctx.snap.jobs}
    cands = planner.generate_candidates(ctx.snap, part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                        received=ctx.received)
    out = []
    for c in cands:
        c.metrics = planner.compute_metrics(ctx.snap, c.assignments, c.unassigned, baseline=pub_real,
                                            part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                            received=ctx.received)
        c.diff = planner.compute_diff(ctx.snap, pub_real, c.assignments, c.unassigned)
        c.explanation = planner.explain(ctx.snap, c)
        p = ssvc.new_draft(db, user, prop.date, assignments=[a.to_dict() for a in c.assignments.values()],
                           unassigned={str(k): v for k, v in c.unassigned.items()},
                           label=f"Re-optimized ({c.label}) from #{prop.id}")
        p.locks = dict(prop.locks or {})
        p.duration_overrides = dict(prop.duration_overrides or {})
        p.disruption_ids = list(prop.disruption_ids or [])
        p.engine = c.engine
        ssvc.evaluate(db, p)
        out.append(plan_summary(db, p))
    db.commit()
    return out


@router.post("/plans/{pid}/reset")
def reset_draft(pid: int, user: User = M, db: Session = Depends(get_db)):
    prop = ssvc.get_prop(db, user.dealership_id, pid, lock=True)
    if prop.status != "draft":
        raise HTTPException(409, "Only drafts can be reset")
    src = db.get(PlanProposal, prop.source_proposal_id) if prop.source_proposal_id else None
    if src:
        prop.assignments, prop.unassigned = src.assignments, src.unassigned
        prop.duration_overrides, prop.locks = dict(src.duration_overrides or {}), dict(src.locks or {})
    else:
        ctx = state.build(db, user.dealership_id, prop.date)
        prop.assignments = state.assignments_to_json(state.effective_published(ctx))
        _, ver = state.published(db, user.dealership_id, prop.date)
        prop.unassigned = dict(ver.unassigned) if ver else {}
        prop.duration_overrides, prop.locks = {}, dict(ctx.published_locks)
    prop.base_version = state.head(db, user.dealership_id, prop.date).version
    prop.draft_revision += 1
    ssvc.evaluate(db, prop)
    db.commit()
    return plan_view(db, prop)


@router.post("/plans/{pid}/discard")
def discard(pid: int, user: User = M, db: Session = Depends(get_db)):
    prop = ssvc.get_prop(db, user.dealership_id, pid, lock=True)
    if prop.status == "published":
        raise HTTPException(409, "Published plans cannot be discarded (use undo)")
    prop.status = "rejected"
    emit(db, user.dealership_id, "plan.rejected", actor=user, entity="plan", entity_id=prop.id,
         payload={"id": prop.id}, roles=("manager",), planning=False)
    db.commit()
    return {"ok": True}


class PublishIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    expected_version: int | None = None


@router.post("/plans/{pid}/publish")
def publish(pid: int, body: PublishIn, user: User = M, db: Session = Depends(get_db)):
    ver = ssvc.publish(db, user, pid, body.expected_version, body.reason)
    db.commit()
    return {"version": ver.version, "changes": len(ver.diff or [])}


class DraftIn(BaseModel):
    from_proposal_id: int | None = None
    date: str | None = None


@router.post("/drafts")
def create_draft(body: DraftIn, user: User = M, db: Session = Depends(get_db)):
    src = ssvc.get_prop(db, user.dealership_id, body.from_proposal_id) if body.from_proposal_id else None
    if src and body.date and src.date != _date(db, user, body.date):
        raise HTTPException(409, "Select a proposal from the same service date.")
    p = ssvc.new_draft(db, user, src.date if src else _date(db, user, body.date), source=src,
                       label=f"Edited: {src.label}" if src else "Manual draft")
    db.commit()
    return plan_view(db, p)


@router.get("/versions")
def versions(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    d = _date(db, user, date)
    h = state.head(db, user.dealership_id, d)
    out = []
    for v in db.scalars(select(ScheduleVersion).where(ScheduleVersion.dealership_id == user.dealership_id,
                                                      ScheduleVersion.date == d).order_by(ScheduleVersion.version.desc())):
        actor = db.get(User, v.actor_id) if v.actor_id else None
        out.append({"version": v.version, "is_head": v.version == h.version, "actor": actor.name if actor else "system",
                    "reason": v.reason, "at": timeutil.fmt_dt(v.created_at, zone), "changes": len(v.diff or []),
                    "diff": v.diff, "triggering": v.triggering, "restored_from_version": v.restored_from_version,
                    "metrics": {k: (v.metrics or {}).get(k) for k in ("jobs_moved", "on_time_pickups",
                                                                      "pickups_with_promise")}})
    db.commit()
    return {"head": h.version, "versions": out}


@router.post("/versions/{version}/restore")
def restore(version: int, date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    p = ssvc.restore_draft(db, user, _date(db, user, date), version)
    db.commit()
    return plan_view(db, p)


# ---------------------------------------------------------------- appointments & repair orders
@router.get("/appointments")
def appointments(date: str | None = None, user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    rows = db.scalars(select(Appointment).where(Appointment.dealership_id == user.dealership_id,
                                                Appointment.date == _date(db, user, date))
                      .order_by(Appointment.slot_start))
    return [appointment_view(db, a, zone) for a in rows]


@router.get("/ros/{ro_id}")
def get_ro(ro_id: int, user: User = M, db: Session = Depends(get_db)):
    return ro_detail(db, scoped(db, RepairOrder, ro_id, user), user)


class NoteIn(BaseModel):
    note: str = Field(min_length=2, max_length=500)


class ArriveIn(BaseModel):
    vin: str = Field(min_length=5, max_length=40)
    mileage: int = Field(ge=0, le=2_000_000)
    mileage_source: str = Field(default="odometer (staff)", max_length=80)


@router.post("/ros/{ro_id}/arrive")
def arrive(ro_id: int, body: ArriveIn, user: User = M, db: Session = Depends(get_db)):
    ro = scoped(db, RepairOrder, ro_id, user)
    if ro.arrived_at is not None:   # duplicate submit / second tab: same outcome, nothing changes
        return {"ok": True, "already": True, "mismatches": [], "verification": ro.verification_status,
                "arrived_at": timeutil.fmt_time(ro.arrived_at, zone_of(db, user.dealership_id))}
    ro, mism = ops.mark_arrived(db, user, ro, vin=body.vin, mileage=body.mileage, mileage_source=body.mileage_source)
    db.commit()
    return {"ok": True, "mismatches": mism, "verification": ro.verification_status}


class HandoffIn(BaseModel):
    authorize: bool = False
    keep_on_lift: bool = False
    note: str = Field(min_length=2, max_length=300)


@router.post("/jobs/{job_id}/handoff")
def handoff(job_id: int, body: HandoffIn, user: User = M, db: Session = Depends(get_db)):
    ops.decide_handoff(db, user, scoped(db, Job, job_id, user), authorize=body.authorize,
                       keep_on_lift=body.keep_on_lift, note=body.note)
    db.commit()
    return {"ok": True}


@router.post("/ros/{ro_id}/registration")
async def registration_document(ro_id: int, file: UploadFile = File(...), user: User = M,
                                db: Session = Depends(get_db)):
    """Check-in evidence: read VIN / registration from an uploaded registration document (PDF text layer, or an
    image via AI when configured). Staff confirm or correct the values in the arrival form; nothing is changed
    automatically. The mileage always comes from the odometer reading, never from the document."""
    import os
    import uuid
    from ..models import Attachment, Vehicle
    from ..services import ai
    ro = scoped(db, RepairOrder, ro_id, user)
    s = get_settings()
    data = await file.read(s.max_upload_bytes + 1)
    if len(data) > s.max_upload_bytes:
        raise HTTPException(413, "File too large")
    kinds = {b"%PDF": ("application/pdf", ".pdf"), b"\xff\xd8\xff": ("image/jpeg", ".jpg"),
             b"\x89PNG": ("image/png", ".png")}
    kind = next((v for sig, v in kinds.items() if data.startswith(sig)), None)
    if kind is None:
        raise HTTPException(415, "Upload a PDF, JPEG or PNG of the registration document")
    os.makedirs(s.upload_dir, exist_ok=True)
    name = f"{uuid.uuid4().hex}{kind[1]}"
    with open(os.path.join(s.upload_dir, name), "wb") as fh:
        fh.write(data)
    att = Attachment(dealership_id=user.dealership_id, owner_user_id=user.id, ro_id=ro.id,
                     filename=(file.filename or name)[:200], path=name, mime=kind[0], size=len(data))
    db.add(att)
    db.flush()
    ext = ai.extract_registration(data, kind[0])
    v = db.get(Vehicle, ro.vehicle_id)
    checks = []
    if ext.get("vin"):
        checks.append({"field": "VIN", "document": ext["vin"], "record": v.vin,
                       "match": (v.vin or "").upper() == ext["vin"]})
    if ext.get("registration"):
        norm = lambda x: (x or "").replace("-", "").replace(" ", "").upper()  # noqa: E731
        checks.append({"field": "Registration", "document": ext["registration"], "record": v.registration,
                       "match": norm(v.registration) == norm(ext["registration"])})
    ro.checkin_evidence = {**(ro.checkin_evidence or {}), "document_id": att.id, "extracted": ext, "checks": checks}
    emit(db, user.dealership_id, "checkin.document", actor=user, entity="repair_order", entity_id=ro.id,
         payload={"ro_id": ro.id, "method": ext.get("method")}, roles=("manager",), planning=False)
    db.commit()
    return {"attachment_id": att.id, **ext, "checks": checks,
            "mileage_note": "Mileage comes from the odometer reading entered at check-in (the document has none)."}


@router.post("/ros/{ro_id}/release-bay")
def release_bay(ro_id: int, body: NoteIn, user: User = M, db: Session = Depends(get_db)):
    ops.release_bay_hold(db, user, scoped(db, RepairOrder, ro_id, user), body.note)
    db.commit()
    return {"ok": True}


class VerifyIn(BaseModel):
    action: str
    note: str
    duration_delta: int = 0


@router.post("/ros/{ro_id}/verification")
def verification(ro_id: int, body: VerifyIn, user: User = M, db: Session = Depends(get_db)):
    ops.resolve_verification(db, user, scoped(db, RepairOrder, ro_id, user), action=body.action, note=body.note,
                             duration_delta=body.duration_delta)
    db.commit()
    return {"ok": True}


@router.post("/ros/{ro_id}/no-show")
def no_show(ro_id: int, body: NoteIn, user: User = M, db: Session = Depends(get_db)):
    ops.confirm_no_show(db, user, scoped(db, RepairOrder, ro_id, user), body.note)
    db.commit()
    return {"ok": True}


@router.post("/appointments/{aid}/cancel")
def cancel_appt(aid: int, body: ReasonIn, user: User = M, db: Session = Depends(get_db)):
    ops.cancel(db, user, scoped(db, Appointment, aid, user), body.reason)
    db.commit()
    return {"ok": True}


@router.get("/slots")
def slots(date: str, service_ids: str, user: User = M, db: Session = Depends(get_db)):
    return ops.available_slots(db, user.dealership_id, dt.date.fromisoformat(date),
                               [int(x) for x in service_ids.split(",") if x])


class BookIn(BaseModel):
    customer_id: int
    vehicle_id: int
    service_ids: list[int]
    slot_start: dt.datetime
    waiting: bool = False
    concerns: str | None = None
    priority: int = Field(3, ge=1, le=5)


@router.post("/bookings")
def book_on_behalf(body: BookIn, user: User = M, db: Session = Depends(get_db)):
    c = scoped(db, Customer, body.customer_id, user)
    a = ops.book(db, user, customer=c, vehicle_id=body.vehicle_id, service_ids=body.service_ids,
                 slot_start=body.slot_start, waiting=body.waiting, concerns=body.concerns, priority=body.priority)
    db.commit()
    return appointment_view(db, a, zone_of(db, user.dealership_id))


@router.get("/customers")
def customers(q: str = "", limit: int = 50, user: User = M, db: Session = Depends(get_db)):
    """Customer directory: contact details, cars, visit history and whether they can sign in to the app."""
    from sqlalchemy import func
    qq = select(Customer).where(Customer.dealership_id == user.dealership_id)
    if q:
        like = f"%{q}%"
        qq = qq.where(or_(Customer.name.ilike(like), Customer.phone.ilike(like), Customer.email.ilike(like),
                          Customer.id.in_(select(Vehicle.customer_id).where(or_(
                              Vehicle.registration.ilike(like), Vehicle.vin.ilike(like))))))
    rows = list(db.scalars(qq.order_by(Customer.name).limit(max(1, min(limit, 500)))))
    ids = [c.id for c in rows]
    visits: dict[int, tuple[int, dt.date | None]] = {}
    if ids:
        for cid, n, last in db.execute(select(RepairOrder.customer_id, func.count(RepairOrder.id), func.max(RepairOrder.date))
                                       .where(RepairOrder.customer_id.in_(ids)).group_by(RepairOrder.customer_id)):
            visits[cid] = (n, last)
    logins = {u.id: u for u in db.scalars(select(User).where(User.id.in_([c.user_id for c in rows if c.user_id])))} if ids else {}
    out = []
    for c in rows:
        vs = db.scalars(select(Vehicle).where(Vehicle.customer_id == c.id))
        n, last = visits.get(c.id, (0, None))
        u = logins.get(c.user_id) if c.user_id else None
        out.append({"id": c.id, "name": c.name, "phone": c.phone, "email": c.email,
                    "has_login": bool(u and u.active), "login_email": u.email if u else None,
                    "visits": n, "last_visit": str(last) if last else None,
                    "vehicles": [{"id": v.id, "label": f"{v.make} {v.model} ({v.registration})", "vin": v.vin,
                                  "mileage": v.mileage} for v in vs]})
    return out


class AccountIn(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=100)


@router.post("/customers/{customer_id}/account")
def give_app_access(customer_id: int, body: AccountIn, user: User = M, db: Session = Depends(get_db)):
    """Create an app login for a customer the desk added (e.g. a walk-in). The visit history stays on the same record."""
    from ..security import check_password_policy
    c = scoped(db, Customer, customer_id, user)
    if c.user_id:
        raise HTTPException(409, "This customer can already sign in")
    email = body.email.strip().lower()
    check_password_policy(body.password)
    if db.scalars(select(User).where(User.email == email)).first():
        raise HTTPException(409, "An account with this email already exists")
    u = User(dealership_id=c.dealership_id, email=email, role="customer", name=c.name, phone=c.phone,
             password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    c.user_id, c.email = u.id, email
    emit(db, c.dealership_id, "customer.access_granted", actor=user, entity="customer", entity_id=c.id,
         payload={"customer_id": c.id}, roles=("manager",), planning=False)
    db.commit()
    return {"id": c.id, "has_login": True, "login_email": email}


class NewCustomer(BaseModel):
    name: str
    phone: str
    email: str | None = None


class NewVehicle(BaseModel):
    make: str
    model: str
    registration: str
    vin: str
    mileage: int = 0


class WalkInIn(BaseModel):
    customer_id: int | None = None
    new_customer: NewCustomer | None = None
    vehicle_id: int | None = None
    new_vehicle: NewVehicle | None = None
    service_ids: list[int]
    waiting: bool = True
    promised_pickup: dt.datetime | None = None
    concerns: str | None = None
    priority: int = Field(5, ge=1, le=5)


@router.post("/walk-in")
def walk_in(body: WalkInIn, user: User = M, db: Session = Depends(get_db)):
    if body.customer_id:
        c = scoped(db, Customer, body.customer_id, user)
    elif body.new_customer:
        nc = body.new_customer
        c = Customer(dealership_id=user.dealership_id, name=nc.name.strip(), phone=nc.phone.strip(),
                     email=(nc.email or "").strip().lower() or None)
        db.add(c)
        db.flush()
    else:
        raise HTTPException(422, "Customer required")
    if body.vehicle_id:
        v = db.get(Vehicle, body.vehicle_id)
        if v is None or v.customer_id != c.id:
            raise HTTPException(404, "Vehicle not found")
    elif body.new_vehicle:
        v = Vehicle(customer_id=c.id, **body.new_vehicle.model_dump())
        db.add(v)
        db.flush()
    else:
        raise HTTPException(422, "Vehicle required")
    ro = ops.walk_in(db, user, customer=c, vehicle=v, service_ids=body.service_ids, waiting=body.waiting,
                     promised_pickup=body.promised_pickup, concerns=body.concerns, priority=body.priority)
    db.commit()
    return {"ro_id": ro.id, "number": ro.number}


class JobPatch(BaseModel):
    priority: int | None = Field(None, ge=1, le=5)
    interruptible: bool | None = None


@router.patch("/jobs/{job_id}")
def patch_job(job_id: int, body: JobPatch, user: User = M, db: Session = Depends(get_db)):
    j = scoped(db, Job, job_id, user)
    if body.priority is not None:
        j.priority = body.priority
    if body.interruptible is not None:
        j.interruptible = body.interruptible
    j.revision += 1
    emit(db, user.dealership_id, "job.updated", actor=user, entity="job", entity_id=j.id, entity_revision=j.revision,
         payload={"job_id": j.id, "priority": j.priority}, roles=("manager",), planning=False)
    db.commit()
    return {"ok": True}


@router.post("/jobs/{job_id}/defer")
def defer_job(job_id: int, body: ReasonIn, user: User = M, db: Session = Depends(get_db)):
    """Explicit deferral (never silent deletion): job leaves today's plan with an audited reason."""
    j = scoped(db, Job, job_id, user)
    if j.status not in ("unscheduled", "scheduled", "paused"):
        raise HTTPException(409, f"Cannot defer a {j.status} job")
    j.status, j.defer_reason = "deferred", f"Deferred by {user.name}: {body.reason}"
    j.revision += 1
    ro = db.get(RepairOrder, j.ro_id)
    emit(db, user.dealership_id, "job.deferred", actor=user, entity="job", entity_id=j.id,
         payload={"job_id": j.id, "job": j.code, "reason": body.reason}, roles=("manager",), planning=False)
    db.commit()
    return {"ok": True}


class OverrideIn(BaseModel):
    action: str  # pause | complete
    reason: str = Field(min_length=3)


@router.post("/jobs/{job_id}/clock-override")
def clock_override(job_id: int, body: OverrideIn, user: User = M, db: Session = Depends(get_db)):
    j = scoped(db, Job, job_id, user)
    tech = db.get(Technician, j.last_tech_id) if j.last_tech_id else None
    if j.status != "active" or tech is None:
        raise HTTPException(409, "Job is not active")
    if body.action == "pause":
        ops.pause_job(db, user, tech, j, f"Manager override: {body.reason}")
    elif body.action == "complete":
        ops.complete_job(db, user, tech, j)
        emit(db, user.dealership_id, "job.override", actor=user, entity="job", entity_id=j.id,
             payload={"job_id": j.id, "reason": body.reason}, roles=("manager",), planning=False)
    else:
        raise HTTPException(422, "Unknown action")
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- findings & quotes
@router.get("/findings")
def findings(status: str = "new", user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    q = select(Finding).where(Finding.dealership_id == user.dealership_id)
    if status != "all":
        q = q.where(Finding.status == status)
    out = []
    for f in db.scalars(q.order_by(Finding.id.desc()).limit(100)):
        ro = db.get(RepairOrder, f.ro_id)
        out.append({"id": f.id, "ro_id": ro.id, "ro": ro.number, "job_id": f.job_id, "description": f.description,
                    "severity": f.severity, "est_minutes": f.est_minutes, "required_skill": f.required_skill,
                    "parts": f.parts, "attachment_id": f.attachment_id, "status": f.status,
                    "technician": db.get(Technician, f.technician_id).name, "at": timeutil.fmt_dt(f.created_at, zone)})
    return out


class QuoteItemIn(BaseModel):
    finding_id: int | None = None
    description: str = Field(min_length=3)
    severity: str = "medium"
    parts: list[dict] = []
    est_minutes: int = Field(ge=5, le=480)
    labor_paise: int | None = Field(None, ge=0)
    required_skill: str
    min_proficiency: int = 3
    certification: str | None = None
    bay_capability: str = "lift"


class QuoteIn(BaseModel):
    items: list[QuoteItemIn]
    note: str | None = None
    send: bool = False


@router.post("/ros/{ro_id}/quotes")
def create_quote(ro_id: int, body: QuoteIn, user: User = M, db: Session = Depends(get_db)):
    ro = scoped(db, RepairOrder, ro_id, user)
    q = ops.build_quote(db, user, ro, [i.model_dump() for i in body.items], body.note)
    if body.send:
        ops.send_quote(db, user, q)
    db.commit()
    return quote_view(db, q, zone_of(db, user.dealership_id))


@router.post("/quotes/{qid}/send")
def send_quote(qid: int, user: User = M, db: Session = Depends(get_db)):
    q = scoped(db, Quote, qid, user)
    ops.send_quote(db, user, q)
    db.commit()
    return quote_view(db, q, zone_of(db, user.dealership_id))


class VerbalIn(BaseModel):
    decisions: dict[int, str]
    revision: int
    reason: str = Field(min_length=5)


@router.post("/quotes/{qid}/verbal-consent")
def verbal(qid: int, body: VerbalIn, user: User = M, db: Session = Depends(get_db)):
    q = scoped(db, Quote, qid, user)
    ops.decide_quote(db, user, q, body.decisions, revision=body.revision, method="verbal", reason=body.reason)
    db.commit()
    return quote_view(db, q, zone_of(db, user.dealership_id))


@router.post("/ros/{ro_id}/ready")
def ready(ro_id: int, body: NoteIn, user: User = M, db: Session = Depends(get_db)):
    billing.mark_ready(db, user, scoped(db, RepairOrder, ro_id, user), body.note)
    db.commit()
    return {"ok": True}


@router.post("/ros/{ro_id}/collect")
def collect(ro_id: int, user: User = M, db: Session = Depends(get_db)):
    billing.acknowledge_collection(db, user, scoped(db, RepairOrder, ro_id, user))
    db.commit()
    return {"ok": True}


class CloseIn(BaseModel):
    reason: str | None = None


@router.post("/ros/{ro_id}/close")
def close(ro_id: int, body: CloseIn, user: User = M, db: Session = Depends(get_db)):
    billing.close_ro(db, user, scoped(db, RepairOrder, ro_id, user), body.reason)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- team & bays
class DealershipIn(BaseModel):
    name: str | None = Field(default=None, min_length=3, max_length=120)
    tagline: str | None = Field(default=None, max_length=160)
    address: str | None = Field(default=None, max_length=300)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=120)
    hours: dict | None = None      # {"mon": ["09:00","18:00"], ..., "sun": null}
    auto_apply_low_risk: bool | None = None


@router.get("/dealership")
def get_dealership(user: User = M, db: Session = Depends(get_db)):
    from ..models import Dealership
    from ..services import calendar
    d = db.get(Dealership, user.dealership_id)
    st = d.settings or {}
    return {"name": d.name, "tagline": st.get("tagline"), "address": st.get("address"), "phone": st.get("phone"),
            "email": st.get("email"), "hours": calendar.hours(d), "timezone": d.timezone,
            "auto_apply_low_risk": bool(st.get("auto_apply_low_risk"))}


@router.patch("/dealership")
def update_dealership(body: DealershipIn, user: User = M, db: Session = Depends(get_db)):
    import re as _re
    from ..models import Dealership
    d = db.get(Dealership, user.dealership_id)
    st = dict(d.settings or {})
    if body.name:
        d.name = body.name.strip()
    for k in ("tagline", "address", "phone", "email"):
        v = getattr(body, k)
        if v is not None:
            st[k] = v.strip() or None
    if body.auto_apply_low_risk is not None:
        st["auto_apply_low_risk"] = body.auto_apply_low_risk
    if body.hours is not None:
        clean = {}
        for k, v in body.hours.items():
            if k not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
                raise HTTPException(422, f"Unknown day {k}")
            if v is None:
                clean[k] = None
            elif (isinstance(v, list) and len(v) == 2 and all(_re.fullmatch(r"\d{2}:\d{2}", x) for x in v)
                  and v[0] < v[1]):
                clean[k] = v
            else:
                raise HTTPException(422, f"Hours for {k} must be [\"HH:MM\", \"HH:MM\"] or null")
        st["hours"] = {**(st.get("hours") or {}), **clean}
    d.settings = st
    emit(db, user.dealership_id, "dealership.updated", actor=user, entity="dealership", entity_id=d.id,
         payload={"name": d.name}, roles=("manager",), planning=False)
    db.commit()
    return get_dealership(user, db)


@router.get("/team")
def team(user: User = M, db: Session = Depends(get_db)):
    b = board.board(db, user.dealership_id)
    staff = [{"id": u.id, "name": u.name, "email": u.email, "role": u.role, "active": u.active}
             for u in db.scalars(select(User).where(User.dealership_id == user.dealership_id,
                                                    User.role.in_(["manager", "technician", "parts"]))
                                 .order_by(User.role, User.name))]
    return {"technicians": b["technicians"], "bays": b["bays"], "staff": staff}


class TechIn(BaseModel):
    name: str
    email: str
    password: str = Field(min_length=8)
    skills: dict[str, int] = {}
    certifications: list[str] = []
    shift_start: int = 540
    shift_end: int = 1080
    break_start: int | None = 780
    break_end: int | None = 810


def _resource_changed(db, user, what: str):
    zone = zone_of(db, user.dealership_id)
    date = timeutil.local_date(timeutil.now(db, user.dealership_id), zone)
    ev = emit(db, user.dealership_id, "resource.changed", actor=user, payload={"what": what}, roles=("manager",))
    dsvc.raise_(db, dealership_id=user.dealership_id, date=date, family="tech_absence",
                source=f"Resource change by {user.name}", reason=what,
                condition_key=f"resource:{date}:{ev.id}", severity="low", entity={"opportunity": True}, fact=ev,
                actor=user)


@router.post("/technicians")
def create_tech(body: TechIn, user: User = M, db: Session = Depends(get_db)):
    from ..security import check_password_policy
    check_password_policy(body.password)
    if db.scalars(select(User).where(User.email == body.email.lower())).first():
        raise HTTPException(409, "Email already in use")
    _validate_shift(body.shift_start, body.shift_end, body.break_start, body.break_end)
    u = User(dealership_id=user.dealership_id, email=body.email.lower(), role="technician", name=body.name,
             password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    t = Technician(dealership_id=user.dealership_id, user_id=u.id, name=body.name, skills=_skills(body.skills),
                   certifications=body.certifications, shift_start=body.shift_start, shift_end=body.shift_end,
                   break_start=body.break_start, break_end=body.break_end)
    db.add(t)
    db.flush()
    _resource_changed(db, user, f"Technician {t.name} added")
    db.commit()
    return {"id": t.id}


def _skills(sk: dict) -> dict:
    out = {}
    for k, v in sk.items():
        v = int(v)
        if not 0 <= v <= 5:
            raise HTTPException(422, "Proficiency must be 0–5")
        if v:
            out[k.strip().lower()] = v
    return out


def _validate_shift(s, e, bs, be):
    if not (0 <= s < e <= 1440):
        raise HTTPException(422, "Invalid shift")
    if (bs is None) != (be is None) or (bs is not None and not (s <= bs < be <= e)):
        raise HTTPException(422, "Break must be inside the shift")


class TechPatch(BaseModel):
    skills: dict[str, int] | None = None
    certifications: list[str] | None = None
    shift_start: int | None = None
    shift_end: int | None = None
    break_start: int | None = None
    break_end: int | None = None
    active: bool | None = None


@router.patch("/technicians/{tid}")
def patch_tech(tid: int, body: TechPatch, user: User = M, db: Session = Depends(get_db)):
    t = scoped(db, Technician, tid, user)
    data = body.model_dump(exclude_unset=True)
    if "skills" in data:
        t.skills = _skills(data.pop("skills"))
    for k, v in data.items():
        setattr(t, k, v)
    _validate_shift(t.shift_start, t.shift_end, t.break_start, t.break_end)
    if body.active is not None and t.user_id:
        tu = db.get(User, t.user_id)
        tu.active = body.active  # history is preserved; account disabled only
        if not body.active:
            tu.token_version = (tu.token_version or 0) + 1
    t.revision += 1
    _resource_changed(db, user, f"Technician {t.name} profile/availability updated")
    db.commit()
    return {"ok": True}


class LeaveIn(BaseModel):
    start_min: int
    end_min: int
    reason: str = Field(min_length=3)
    date: str | None = None


@router.post("/technicians/{tid}/leave")
def leave(tid: int, body: LeaveIn, user: User = M, db: Session = Depends(get_db)):
    t = scoped(db, Technician, tid, user)
    ops.manager_set_availability(db, user, t, _date(db, user, body.date), body.start_min, body.end_min, body.reason)
    db.commit()
    return {"ok": True}


class StaffIn(BaseModel):
    name: str
    email: str
    password: str = Field(min_length=8)
    role: str


@router.post("/staff")
def create_staff(body: StaffIn, user: User = M, db: Session = Depends(get_db)):
    if body.role not in ("manager", "parts"):
        raise HTTPException(422, "Use /technicians for technician accounts")
    from ..security import check_password_policy
    check_password_policy(body.password)
    if db.scalars(select(User).where(User.email == body.email.lower())).first():
        raise HTTPException(409, "Email already in use")
    u = User(dealership_id=user.dealership_id, email=body.email.lower(), role=body.role, name=body.name,
             password_hash=hash_password(body.password))
    db.add(u)
    emit(db, user.dealership_id, "staff.created", actor=user, payload={"email": u.email, "role": u.role},
         roles=("manager",), planning=False)
    db.commit()
    return {"id": u.id}


class ActiveIn(BaseModel):
    active: bool


@router.patch("/users/{uid}")
def set_active(uid: int, body: ActiveIn, user: User = M, db: Session = Depends(get_db)):
    u = scoped(db, User, uid, user)
    if u.id == user.id:
        raise HTTPException(409, "You cannot disable your own account")
    if u.role == "customer":
        raise HTTPException(422, "Not a staff account")
    u.active = body.active
    if not body.active:
        u.token_version = (u.token_version or 0) + 1   # revoke existing sessions immediately
    emit(db, user.dealership_id, "staff.updated", actor=user, payload={"user_id": u.id, "active": u.active},
         roles=("manager",), planning=False)
    db.commit()
    return {"ok": True}


class ResetPwIn(BaseModel):
    new_password: str


@router.post("/users/{uid}/reset-password")
def reset_password(uid: int, body: ResetPwIn, user: User = M, db: Session = Depends(get_db)):
    from ..security import check_password_policy
    u = scoped(db, User, uid, user)
    if u.role not in ("technician", "parts", "manager") or u.id == user.id:
        raise HTTPException(422, "Use Change password for your own account; customers reset their own")
    check_password_policy(body.new_password)
    u.password_hash = hash_password(body.new_password)
    u.token_version = (u.token_version or 0) + 1
    emit(db, user.dealership_id, "staff.password_reset", actor=user, entity="user", entity_id=u.id,
         payload={"user_id": u.id}, roles=("manager",), planning=False)
    db.commit()
    return {"ok": True}


class BayIn(BaseModel):
    code: str
    capabilities: list[str]
    open_min: int = 540
    close_min: int = 1080
    active: bool = True


@router.post("/bays")
def create_bay(body: BayIn, user: User = M, db: Session = Depends(get_db)):
    if db.scalars(select(Bay).where(Bay.dealership_id == user.dealership_id, Bay.code == body.code)).first():
        raise HTTPException(409, "Bay code exists")
    db.add(Bay(dealership_id=user.dealership_id, **body.model_dump()))
    _resource_changed(db, user, f"Bay {body.code} added")
    db.commit()
    return {"ok": True}


class BayPatch(BaseModel):
    capabilities: list[str] | None = None
    open_min: int | None = None
    close_min: int | None = None
    active: bool | None = None


@router.patch("/bays/{bid}")
def patch_bay(bid: int, body: BayPatch, user: User = M, db: Session = Depends(get_db)):
    b = scoped(db, Bay, bid, user)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(b, k, v)
    if b.close_min <= b.open_min:
        raise HTTPException(422, "Invalid bay hours")
    _resource_changed(db, user, f"Bay {b.code} updated")
    db.commit()
    return {"ok": True}


@router.get("/audit")
def audit(limit: int = 100, user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    rows = db.execute(select(Event, User.name).join(User, User.id == Event.actor_id, isouter=True)
                      .where(Event.dealership_id == user.dealership_id)
                      .order_by(Event.seq.desc().nulls_first(), Event.created_at.desc()).limit(min(limit, 500))).all()
    return [{"id": str(e.id), "seq": e.seq, "type": e.type, "actor": name or "system", "entity": e.entity,
             "entity_id": e.entity_id, "payload": e.payload, "at": timeutil.fmt_dt(e.created_at, zone)}
            for e, name in rows]
