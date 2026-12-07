from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..models import Job, JobPart, Part, RepairOrder, Technician, TechnicianAvailability, TimeEntry, User, Vehicle
from ..scheduling.core import fmt_min
from ..security import tech_of, tech_only
from ..services import leave, ops, state
from ..views import zone_of

router = APIRouter(prefix="/api/tech", tags=["technician"])
T = Depends(tech_only)


def _own_job(db, tech: Technician, job_id: int) -> Job:
    j = db.get(Job, job_id)
    if j is None or j.dealership_id != tech.dealership_id:
        raise HTTPException(404, "Job not found")
    a = ops.published_assignment(db, j)
    if (a is None or a.tech_id != tech.id) and j.last_tech_id != tech.id:
        raise HTTPException(404, "Job not found")
    return j


def _card(db, j: Job, a, zone, now_min, date) -> dict:
    """Technician job card: operational info only (no customer contact, no pricing)."""
    ro = db.get(RepairOrder, j.ro_id)
    v = db.get(Vehicle, ro.vehicle_id)
    parts = [{"id": jp.id, "part": p.name, "qty": jp.qty, "status": jp.status,
              "eta": timeutil.fmt_dt(jp.eta, zone), "on_shelf": p.on_hand - p.reserved >= jp.qty}
             for jp, p in db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id)
                                     .where(JobPart.job_id == j.id))]
    elapsed = 0
    for te in db.scalars(select(TimeEntry).where(TimeEntry.job_id == j.id)):
        end = te.ended_at or timeutil.now(db, j.dealership_id)
        elapsed += int((end - te.started_at).total_seconds() // 60)
    blockers = []
    if ro.arrived_at is None:
        blockers.append("Vehicle not arrived")
    if ro.verification_status == "mismatch":
        blockers.append("Check-in verification pending")
    for p in parts:
        if p["status"] not in ("reserved", "issued") and not (p["status"] == "needed" and p["on_shelf"]):
            blockers.append(f"Part {p['status']}: {p['part']}" + (f" (ETA {p['eta']})" if p["eta"] else ""))
    if j.depends_on_job_id:
        dep = db.get(Job, j.depends_on_job_id)
        if dep.status != "completed":
            blockers.append(f"First finish \"{dep.name}\" on this vehicle ({dep.code})")
    if not j.authorized:
        blockers.append("Awaiting customer authorization")
    return {"id": j.id, "code": j.code, "name": j.name, "status": j.status, "ro": ro.number,
            "vehicle": f"{v.make} {v.model}", "registration": v.registration, "skill": j.required_skill,
            "certification": j.certification, "instructions": j.instructions, "est_minutes": j.est_minutes,
            "remaining_minutes": ops._remaining_now(j, timeutil.now(db, j.dealership_id)),
            "elapsed_minutes": elapsed, "parts": parts, "blockers": blockers, "waiting_customer": ro.waiting,
            "bay_id": a.bay_id if a else None, "start": a.start if a else None, "end": a.end if a else None,
            "start_label": fmt_min(a.start) if a else None, "end_label": fmt_min(a.end) if a else None,
            "actual_start": timeutil.fmt_time(j.actual_start, zone), "actual_end": timeutil.fmt_time(j.actual_end, zone),
            "pause_reason": j.pause_reason, "interruptible": j.interruptible}


@router.get("/day")
def my_day(user: User = T, db: Session = Depends(get_db), date: dt.date | None = None):
    tech = tech_of(db, user)
    zone = zone_of(db, user.dealership_id)
    now = timeutil.now(db, user.dealership_id)
    today = timeutil.local_date(now, zone)
    date = date or today
    nm = timeutil.to_min(now, date, zone)
    version, ver = state.published(db, user.dealership_id, date)
    pub = state.assignments_from_json(ver.assignments) if ver else {}
    from ..models import Bay
    bays = {b.id: b.code for b in db.scalars(select(Bay).where(Bay.dealership_id == user.dealership_id))}
    mine = sorted([a for a in pub.values() if a.tech_id == tech.id], key=lambda a: a.start)
    queue, current, done = [], None, []
    for a in mine:
        j = db.get(Job, a.job_id)
        if j is None:
            continue
        c = _card(db, j, a, zone, nm, date)
        c["bay"] = bays.get(a.bay_id)
        if j.status == "active":
            current = c
        elif j.status == "completed":
            done.append(c)
        elif j.status in ("scheduled", "paused", "unscheduled"):
            queue.append(c)
    # active/paused/completed work not (or no longer) in my published queue but clocked by me today
    for j in db.scalars(select(Job).join(RepairOrder, RepairOrder.id == Job.ro_id)
                        .where(Job.last_tech_id == tech.id, RepairOrder.date == date)):
        if j.id in pub and pub[j.id].tech_id == tech.id:
            continue
        c = _card(db, j, None, zone, nm, date)
        if j.status == "active":
            current = c
        elif j.status == "completed":
            done.append(c)
        elif j.status == "paused":
            c["note"] = "Paused – awaiting manager replan"
            queue.append(c)
    avs = [{"id": av.id, "kind": av.kind, "label": f"{fmt_min(av.start_min)}–{fmt_min(av.end_min)}",
            "reason": av.reason, "active_now": av.start_min <= nm < av.end_min}
           for av in db.scalars(select(TechnicianAvailability).where(TechnicianAvailability.technician_id == tech.id,
                                                                     TechnicianAvailability.date == date,
                                                                     TechnicianAvailability.active.is_(True)))]
    alloc = sum(a.end - a.start for a in mine)
    cap = (tech.shift_end - tech.shift_start) - ((tech.break_end - tech.break_start) if tech.break_start else 0)
    return {"date": date.isoformat(), "is_today": date == today, "technician": {"id": tech.id, "name": tech.name, "skills": tech.skills, "certifications": tech.certifications,
                           "shift_label": f"{fmt_min(tech.shift_start)}–{fmt_min(tech.shift_end)}",
                           "break_label": f"{fmt_min(tech.break_start)}–{fmt_min(tech.break_end)}" if tech.break_start else None},
            "now": nm, "now_label": fmt_min(nm), "version": version, "current": current, "queue": queue,
            "completed": done, "availability": avs,
            "workload": {"allocated_minutes": alloc, "capacity_minutes": cap,
                         "pct": round(100 * alloc / cap) if cap else 0}}


@router.get("/jobs/{job_id}")
def job_detail(job_id: int, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    j = _own_job(db, tech, job_id)
    zone = zone_of(db, user.dealership_id)
    now = timeutil.now(db, user.dealership_id)
    ro = db.get(RepairOrder, j.ro_id)
    return _card(db, j, ops.published_assignment(db, j), zone, timeutil.to_min(now, ro.date, zone), ro.date)


@router.post("/jobs/{job_id}/start")
def start(job_id: int, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    ops.start_job(db, user, tech, _own_job(db, tech, job_id))
    db.commit()
    return {"ok": True}


class ReasonIn(BaseModel):
    reason: str = Field(min_length=2, max_length=300)


@router.post("/jobs/{job_id}/pause")
def pause(job_id: int, body: ReasonIn, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    j = _own_job(db, tech, job_id)
    if j.last_tech_id != tech.id:
        raise HTTPException(403, "Not clocked by you")
    ops.pause_job(db, user, tech, j, body.reason, planning_fact=False)
    db.commit()
    return {"ok": True}


@router.post("/jobs/{job_id}/complete")
def complete(job_id: int, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    ops.complete_job(db, user, tech, _own_job(db, tech, job_id))
    db.commit()
    return {"ok": True}


class DurationIn(BaseModel):
    add_minutes: int | None = Field(None, ge=-240, le=240)
    remaining_minutes: int | None = Field(None, ge=1, le=600)
    note: str = ""


@router.post("/jobs/{job_id}/duration")
def duration(job_id: int, body: DurationIn, user: User = T, db: Session = Depends(get_db)):
    if body.add_minutes is None and body.remaining_minutes is None:
        raise HTTPException(422, "Provide add_minutes or remaining_minutes")
    tech = tech_of(db, user)
    ops.report_duration(db, user, tech, _own_job(db, tech, job_id), add_minutes=body.add_minutes,
                        remaining_minutes=body.remaining_minutes, note=body.note)
    db.commit()
    return {"ok": True}


class NoteIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)


@router.post("/jobs/{job_id}/part-issue")
def part_issue(job_id: int, body: NoteIn, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    ops.report_part_issue(db, user, tech, _own_job(db, tech, job_id), body.note)
    db.commit()
    return {"ok": True}


class FindingIn(BaseModel):
    description: str = Field(min_length=5, max_length=1000)
    severity: str = Field(pattern="^(low|medium|high|safety)$")
    est_minutes: int = Field(ge=5, le=480)          # extra LABOUR minutes (not the pickup delay)
    required_skill: str
    parts: list[dict] = []
    attachment_id: int | None = None
    customer_explanation: str | None = Field(default=None, max_length=800)
    ai_draft: dict = {}
    confidence: str | None = Field(default=None, pattern="^(confirmed|needs_advisor)$")
    client_key: str | None = Field(default=None, max_length=80)   # same key on retry -> same finding, never two


class DraftIn(BaseModel):
    note: str = Field(min_length=3, max_length=1000)
    attachment_id: int | None = None      # the photo just captured for THIS job (sent to Gemini as an image)


@router.post("/jobs/{job_id}/finding-draft")
def finding_draft(job_id: int, body: DraftIn, user: User = T, db: Session = Depends(get_db)):
    """AI (or rule-based fallback) turns the note into an editable finding. Nothing is saved or sent."""
    from ..models import Part, RepairOrder, Vehicle
    from ..services import ai
    tech = tech_of(db, user)
    job = _own_job(db, tech, job_id)
    ro = db.get(RepairOrder, job.ro_id)
    v = db.get(Vehicle, ro.vehicle_id)
    catalog = [{"sku": p.sku, "name": p.name, "available": p.on_hand - p.reserved}
               for p in db.scalars(select(Part).where(Part.dealership_id == user.dealership_id))]
    image, mime = None, None
    if body.attachment_id:
        import os
        from ..config import get_settings
        from ..models import Attachment
        att = db.get(Attachment, body.attachment_id)
        if att is None or att.dealership_id != user.dealership_id or att.owner_user_id != user.id:
            raise HTTPException(404, "Photo not found")
        if att.ro_id not in (None, ro.id):
            raise HTTPException(422, "That photo belongs to another vehicle")
        if att.mime and att.mime.startswith("image/"):
            with open(os.path.join(get_settings().upload_dir, att.path), "rb") as fh:
                image, mime = fh.read(), att.mime
    d = ai.draft_finding(body.note, vehicle=f"{v.make} {v.model}", service=job.name, catalog=catalog,
                         skills=sorted((tech.skills or {}).keys()), default_skill=job.required_skill,
                         image=image, image_mime=mime)
    stock = next((p for p in catalog if p["sku"] == d.get("part_sku")), None)
    d["stock"] = None if stock is None else {"available": stock["available"],
                                             "label": "In stock" if stock["available"] > 0 else "Not in stock – parts counter will source it"}
    d["ai_available"] = ai.available()
    return d


@router.post("/jobs/{job_id}/findings")
def finding(job_id: int, body: FindingIn, user: User = T, db: Session = Depends(get_db)):
    from ..models import Finding
    tech = tech_of(db, user)
    job = _own_job(db, tech, job_id)
    if body.client_key:
        prev = db.scalars(select(Finding).where(Finding.job_id == job.id, Finding.client_key == body.client_key)).first()
        if prev is not None:
            return {"id": prev.id, "status": prev.status, "duplicate": True}
    f = ops.create_finding(db, user, tech, job, description=body.description,
                           severity=body.severity, est_minutes=body.est_minutes, required_skill=body.required_skill,
                           parts=body.parts, attachment_id=body.attachment_id)
    f.customer_explanation = body.customer_explanation
    f.ai_draft = body.ai_draft or {}
    f.confidence = body.confidence or ("needs_advisor" if (body.ai_draft or {}).get("uncertain") else "confirmed")
    f.client_key = body.client_key
    db.commit()
    return {"id": f.id, "status": f.status}


class AvailabilityIn(BaseModel):
    kind: str = Field(pattern="^(emergency_absence|break_extension|return_to_work)$")
    minutes: int | None = None
    until_min: int | None = None
    reason: str = ""


@router.post("/availability")
def availability(body: AvailabilityIn, user: User = T, db: Session = Depends(get_db)):
    tech = tech_of(db, user)
    if body.kind == "emergency_absence":
        leave.stop_now(db, user, tech, body.reason, until_min=body.until_min)
    else:
        ops.report_availability(db, user, tech, kind=body.kind, minutes=body.minutes, until_min=body.until_min,
                                reason=body.reason)
    db.commit()
    return {"ok": True}


@router.get("/skills")
def skills(user: User = T, db: Session = Depends(get_db)):
    from ..models import ServiceCatalog
    return sorted({s.required_skill for s in db.scalars(select(ServiceCatalog).where(
        ServiceCatalog.dealership_id == user.dealership_id))})


@router.get("/parts-catalog")
def parts_catalog(user: User = T, db: Session = Depends(get_db)):
    return [{"sku": p.sku, "name": p.name} for p in db.scalars(select(Part).where(Part.dealership_id == user.dealership_id))]
