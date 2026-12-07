"""Plan proposals, manual drafts, validation, versioned publication (CAS) and safe undo."""
from __future__ import annotations

import datetime as dt

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..events import emit, notify, users_with_role
from ..models import (Customer, Disruption, Job, JobPart, PlanProposal, RepairOrder, ScheduleVersion, Technician,
                      User)
from ..scheduling import guardian, planner
from ..scheduling.core import Assignment, fmt_min
from . import disruptions as dsvc
from . import people
from . import state


def _lock_key(dealership_id: int, date: dt.date) -> int:
    return dealership_id * 100000 + int(date.strftime("%y%j"))


def advisory_lock(db: Session, dealership_id: int, date: dt.date):
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(dealership_id, date)})


def user_dealership(db: Session, user: User):
    from ..models import Dealership
    return db.get(Dealership, user.dealership_id)


def ctx_for(db: Session, prop: PlanProposal) -> state.PlanContext:
    return state.build(db, prop.dealership_id, prop.date, duration_overrides=prop.duration_overrides,
                       locks=prop.locks)


def normalize(ctx: state.PlanContext, assignments: dict[int, Assignment], unassigned: dict) -> tuple[dict, dict]:
    """Apply facts that can never be wrong to keep: drop completed/non-plannable jobs, pin active work to its
    actual interval. Everything else is validated, never silently changed."""
    snap = ctx.snap
    a = {k: v for k, v in assignments.items() if k in snap.jobs}
    u = {int(k): v for k, v in (unassigned or {}).items() if int(k) in snap.jobs and int(k) not in a}
    for jid, fx in snap.fixed.items():
        a[jid] = fx
        u.pop(jid, None)
    return a, u


def evaluate(db: Session, prop: PlanProposal, ctx: state.PlanContext | None = None) -> state.PlanContext:
    ctx = ctx or ctx_for(db, prop)
    a, u = normalize(ctx, state.assignments_from_json(prop.assignments), prop.unassigned)
    # apply draft duration overrides to non-active assignments
    for k, mins in (prop.duration_overrides or {}).items():
        jid = int(k)
        if jid in a and jid not in ctx.snap.fixed:
            x = a[jid]
            a[jid] = Assignment(x.job_id, x.tech_id, x.bay_id, x.start, x.start + int(mins), x.locked)
    # locks recorded on this plan pin the plan's own positions (published locks are honoured by generators)
    ctx.snap.locked = {int(k): a[int(k)] for k in (prop.locks or {}) if int(k) in a and int(k) not in ctx.snap.fixed}
    viol = guardian.validate(ctx.snap, a, u)
    prop.assignments = state.assignments_to_json(a)
    prop.unassigned = {str(k): v for k, v in u.items()}
    prop.validation = [v.to_dict() for v in viol]
    s = get_settings()
    base = state.effective_published(ctx)
    prop.metrics = planner.compute_metrics(ctx.snap, a, u, risk_samples=s.risk_samples,
                                           part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                           received=ctx.received, baseline=base)
    prop.diff = planner.compute_diff(ctx.snap, base, a, u)
    cand = planner.Candidate(prop.strategy if prop.strategy in planner.heuristic.STRATEGIES else "manual",
                             prop.label, prop.engine or "manual", a, u, prop.metrics, prop.diff)
    prop.explanation = planner.explain(ctx.snap, cand)
    prop.updated_at = timeutil.record_now()
    return ctx


def persist_candidates(db: Session, ctx: state.PlanContext, cands: list[planner.Candidate], *,
                       disruption_ids: list[int], kind: str = "candidate", actor: User | None = None) -> list[PlanProposal]:
    # older machine-generated candidates for this date are superseded by the new analysis
    for old in db.scalars(select(PlanProposal).where(PlanProposal.dealership_id == ctx.dealership.id,
                                                     PlanProposal.date == ctx.date,
                                                     PlanProposal.kind.in_(["candidate", "initial"]),
                                                     PlanProposal.status == "ready")):
        old.status = "stale"
        old.metrics = {**(old.metrics or {}), "superseded_at": timeutil.now(db, ctx.dealership.id).isoformat(),
                       "superseded_reason": _new_fact_summary(db, disruption_ids)}
    out = []
    for c in cands:
        p = PlanProposal(dealership_id=ctx.dealership.id, date=ctx.date, kind=kind, strategy=c.strategy,
                         label=c.label, engine=c.engine, status="ready", base_version=ctx.version,
                         ops_revision=ctx.dealership.ops_revision, recommended=c.recommended,
                         assignments=state.assignments_to_json(c.assignments),
                         unassigned={str(k): v for k, v in c.unassigned.items()}, metrics=c.metrics,
                         validation=[], diff=c.diff, explanation=c.explanation, disruption_ids=disruption_ids,
                         created_by=actor.id if actor else None)
        p.metrics = {**c.metrics, "solve_ms": c.solve_ms}
        db.add(p)
        out.append(p)
    db.flush()
    return out


def _new_fact_summary(db: Session, disruption_ids: list[int]) -> list[str]:
    out = []
    for did in disruption_ids or []:
        d = db.get(Disruption, did)
        if d:
            out.append(f"{d.source}: {d.reason}")
    return out


def _replacements(db: Session, prop: PlanProposal) -> list[int]:
    return list(db.scalars(select(PlanProposal.id).where(
        PlanProposal.dealership_id == prop.dealership_id, PlanProposal.date == prop.date,
        PlanProposal.status == "ready", PlanProposal.id != prop.id).order_by(PlanProposal.recommended.desc(),
                                                                             PlanProposal.id.desc())))


def rebase(db: Session, user: User, prop: PlanProposal) -> tuple[PlanProposal, list[dict], list[dict]]:
    """Re-fit a proposal to the current time and facts with the fewest changes (minimal-change repair anchored on
    the proposal the manager saw). Returns (revised proposal, changes vs what was shown, newly unscheduled work).
    The revision is a NEW proposal that needs its own approval - it is never published on the same click."""
    from ..scheduling import heuristic
    ctx = ctx_for(db, prop)
    snap = ctx.snap
    shown = {k: v for k, v in state.assignments_from_json(prop.assignments).items() if k in snap.jobs}
    snap.locked = {int(k): shown[int(k)] for k in (prop.locks or {}) if int(k) in shown and int(k) not in snap.fixed}
    h = heuristic.solve(snap, "minimal_change", base=shown)
    shown_un = {int(k) for k in (prop.unassigned or {})}
    rev = PlanProposal(dealership_id=prop.dealership_id, date=prop.date, kind=prop.kind if prop.kind != "initial" else "candidate",
                       strategy=prop.strategy, label=prop.label if prop.label.startswith("Updated") else f"Updated: {prop.label}",
                       engine="heuristic (rebased)", status="ready" if prop.kind != "manual" else "draft",
                       base_version=ctx.version, ops_revision=ctx.dealership.ops_revision, recommended=prop.recommended,
                       assignments=state.assignments_to_json(h.assignments),
                       unassigned={str(k): v for k, v in h.unassigned.items()}, locks=dict(prop.locks or {}),
                       duration_overrides=dict(prop.duration_overrides or {}), disruption_ids=list(prop.disruption_ids or []),
                       source_proposal_id=prop.id, created_by=user.id)
    db.add(rev)
    db.flush()
    evaluate(db, rev)
    changes = planner.compute_diff(snap, shown, h.assignments, h.unassigned)
    newly = [{"job_id": j, "job": snap.jobs[j].code, "reason": r} for j, r in h.unassigned.items()
             if j not in shown_un and j in snap.jobs]
    return rev, changes, newly


def get_prop(db: Session, dealership_id: int, pid: int, lock: bool = False) -> PlanProposal:
    q = select(PlanProposal).where(PlanProposal.id == pid, PlanProposal.dealership_id == dealership_id)
    if lock:
        q = q.with_for_update()
    p = db.scalars(q).one_or_none()
    if p is None:
        raise HTTPException(404, "Plan not found")
    return p


def new_draft(db: Session, user: User, date: dt.date, source: PlanProposal | None = None,
              assignments: list | None = None, unassigned: dict | None = None, label: str = "Manual draft",
              kind: str = "manual") -> PlanProposal:
    ctx = state.build(db, user.dealership_id, date)
    if source is not None:
        a, u = source.assignments, source.unassigned
        ov, lk = dict(source.duration_overrides or {}), dict(source.locks or {})
    elif assignments is not None:
        a, u, ov, lk = assignments, unassigned or {}, {}, dict(ctx.published_locks)
    else:
        pub = state.effective_published(ctx)
        a = state.assignments_to_json(pub)
        _, ver = state.published(db, user.dealership_id, date)
        u = dict(ver.unassigned) if ver else {}
        # newly plannable work not in the published plan starts in the unassigned queue
        for jid in ctx.snap.jobs:
            if jid not in pub and str(jid) not in u:
                u[str(jid)] = "Not yet scheduled"
        ov, lk = {}, dict(ctx.published_locks)
    p = PlanProposal(dealership_id=user.dealership_id, date=date, kind=kind, strategy="manual", label=label,
                     engine="manual", status="draft", base_version=ctx.version,
                     ops_revision=ctx.dealership.ops_revision, assignments=a, unassigned=u, duration_overrides=ov,
                     locks=lk, disruption_ids=list(source.disruption_ids or []) if source else [],
                     source_proposal_id=source.id if source else None, created_by=user.id)
    db.add(p)
    db.flush()
    evaluate(db, p)
    emit(db, user.dealership_id, "plan.draft_saved", actor=user, entity="plan", entity_id=p.id,
         payload={"id": p.id}, roles=("manager",), planning=False)
    return p


def apply_edit(db: Session, user: User, prop: PlanProposal, op: dict, draft_revision: int | None) -> PlanProposal:
    if prop.status in ("published", "rejected"):
        raise HTTPException(409, "This plan can no longer be edited")
    if prop.kind == "candidate" or prop.status in ("ready", "stale"):
        prop = new_draft(db, user, prop.date, source=prop, label=f"Edited: {prop.label}")
    elif draft_revision is not None and draft_revision != prop.draft_revision:
        raise HTTPException(409, f"Draft changed (revision {prop.draft_revision}); reload before editing")
    a = state.assignments_from_json(prop.assignments)
    u = {int(k): v for k, v in (prop.unassigned or {}).items()}
    kind = op.get("op")
    jid = int(op.get("job_id", 0) or 0)
    ctx = ctx_for(db, prop)
    snap = ctx.snap
    if kind not in ("swap",) and jid and jid not in snap.jobs:
        raise HTTPException(422, "Job is not plannable (completed, deferred or unauthorized)")
    if jid in snap.fixed and kind in ("move", "assign", "unassign", "resize", "swap"):
        raise HTTPException(422, "Work in progress is fixed; it cannot be moved in a plan")
    locks = dict(prop.locks or {})
    if kind in ("move", "assign"):
        cur = a.get(jid)
        tech = int(op.get("tech_id") or (cur.tech_id if cur else 0))
        bay = int(op.get("bay_id") or (cur.bay_id if cur else 0))
        if not tech or not bay:
            raise HTTPException(422, "Technician and bay are required")
        start = int(op["start"]) if op.get("start") is not None else (cur.start if cur else snap.now)
        start = int(round(start / 5) * 5)
        dur = int((prop.duration_overrides or {}).get(str(jid), snap.jobs[jid].duration))
        if str(jid) in locks and cur and (tech, bay, start) != (cur.tech_id, cur.bay_id, cur.start):
            raise HTTPException(422, "Job is locked; unlock it (with a reason) before moving")
        a[jid] = Assignment(jid, tech, bay, start, start + dur)
        u.pop(jid, None)
    elif kind == "resize":
        mins = int(op["minutes"])
        if mins <= 0 or mins > 600:
            raise HTTPException(422, "Duration must be between 1 and 600 minutes")
        prop.duration_overrides = {**(prop.duration_overrides or {}), str(jid): mins}
    elif kind == "swap":
        j1, j2 = int(op["job_id"]), int(op["other_job_id"])
        if j1 not in a or j2 not in a:
            raise HTTPException(422, "Both jobs must be scheduled to swap")
        if j1 in snap.fixed or j2 in snap.fixed:
            raise HTTPException(422, "Work in progress cannot be swapped")
        x, y = a[j1], a[j2]
        d1 = x.end - x.start
        d2 = y.end - y.start
        a[j1] = Assignment(j1, y.tech_id, y.bay_id, y.start, y.start + d1)
        a[j2] = Assignment(j2, x.tech_id, x.bay_id, x.start, x.start + d2)
    elif kind == "unassign":
        reason = (op.get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "A reason is required to leave work unassigned/deferred")
        a.pop(jid, None)
        u[jid] = reason
    elif kind == "lock":
        reason = (op.get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "A reason is required to lock a job")
        if jid not in a:
            raise HTTPException(422, "Only scheduled jobs can be locked")
        locks[str(jid)] = reason
    elif kind == "unlock":
        reason = (op.get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "A reason is required to unlock a job")
        locks.pop(str(jid), None)
    elif kind == "repair":
        # explicit manager action: keep every still-valid assignment, re-slot only work that new facts made
        # infeasible (overdue starts, late parts/vehicles, conflicts). Shown in the diff; still needs approval.
        from ..scheduling import heuristic
        snap.locked = {int(k): a[int(k)] for k in locks if int(k) in a and int(k) not in snap.fixed}
        h = heuristic.solve(snap, "minimal_change", base={k: v for k, v in a.items() if k in snap.jobs})
        keep_reasons = {k: v for k, v in u.items() if k in h.unassigned}
        a, u = dict(h.assignments), {**h.unassigned, **keep_reasons}
    else:
        raise HTTPException(422, f"Unknown edit op '{kind}'")
    prop.locks = locks
    prop.assignments = state.assignments_to_json(a)
    prop.unassigned = {str(k): v for k, v in u.items()}
    prop.draft_revision += 1
    prop.status = "draft"
    evaluate(db, prop)
    # locks in a draft are evaluated against draft positions (locked == as drafted)
    emit(db, user.dealership_id, "plan.draft_saved", actor=user, entity="plan", entity_id=prop.id,
         entity_revision=prop.draft_revision, payload={"id": prop.id, "op": kind}, roles=("manager",), planning=False)
    return prop


def _changed_by_tech(snap, diff: list[dict]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for row in diff:
        for side in ("before", "after"):
            x = row.get(side)
            if x:
                out.setdefault(x["tech_id"], []).append(row)
    return out


def publish(db: Session, user: User, pid: int, expected_version: int | None, reason: str) -> ScheduleVersion:
    if user.role != "manager":
        raise HTTPException(403, "Only a manager may publish schedules")
    if not reason or not reason.strip():
        raise HTTPException(422, "A publication reason is required")
    # lock order (avoids deadlocks between concurrent publishers): advisory(dealership,date) -> head -> proposal
    date = get_prop(db, user.dealership_id, pid).date
    advisory_lock(db, user.dealership_id, date)
    h = state.head(db, user.dealership_id, date, lock=True)
    prop = get_prop(db, user.dealership_id, pid, lock=True)
    db.refresh(prop)
    if prop.status == "published":
        # idempotent: a double click / retry returns the version this plan already produced
        done = db.scalars(select(ScheduleVersion).where(ScheduleVersion.proposal_id == prop.id)).first()
        if done is not None:
            return done
    if prop.status == "rejected":
        raise HTTPException(409, {"code": "REJECTED", "message": "This plan was rejected and cannot be published."})
    if prop.status == "stale" or h.version != prop.base_version or \
            (expected_version is not None and expected_version != h.version):
        if h.version != prop.base_version and prop.kind in ("candidate", "initial"):
            prop.status = "stale"
        by = None
        if h.version != prop.base_version and h.version_id:
            hv = db.get(ScheduleVersion, h.version_id)
            actor = db.get(User, hv.actor_id) if hv and hv.actor_id else None
            by = {"version": h.version, "actor": actor.name if actor else "system",
                  "at": timeutil.fmt_time(hv.created_at, timeutil.tz(user_dealership(db, user))) if hv else None,
                  "reason": hv.reason if hv else None}
        emit(db, user.dealership_id, "plan.updated", actor=user, entity="plan", entity_id=prop.id,
             payload={"id": prop.id, "status": prop.status}, roles=("manager",), planning=False)
        db.commit()
        raise HTTPException(409, {
            "code": "STALE_PLAN",
            "message": ("The schedule was already published as v%d by %s%s. Nothing else was changed." %
                        (by["version"], by["actor"], f" at {by['at']}" if by["at"] else "")) if by else
                       "This plan is out of date because new workshop facts arrived. Nothing was published.",
            "new_facts": (prop.metrics or {}).get("superseded_reason", []), "published_by": by,
            "replacement_ids": _replacements(db, prop), "head_version": h.version})
    # re-read current facts and rerun Guardian inside the publishing transaction
    ctx = evaluate(db, prop)
    manager_made = {"TECH_OVERLAP", "BAY_OVERLAP", "VEHICLE_OVERLAP", "SKILL", "CERTIFICATION", "BAY_CAPABILITY",
                    "LOCKED", "DURATION", "NO_DISAPPEARING_WORK"}
    # decision 1 (leave) must be taken before decision 2 (recovery plan) can be published
    from ..models import TechnicianAvailability as _TA
    for did in prop.disruption_ids or []:
        dd = db.get(Disruption, did)
        lid = (dd.entity or {}).get("leave_request_id") if dd else None
        lr = db.get(_TA, int(lid)) if lid else None
        if lr is not None and lr.approval == "pending":
            raise HTTPException(409, {"code": "LEAVE_DECISION_REQUIRED",
                                      "message": "Approve or decline the leave request first; the recovery plan can "
                                                 "be published after that decision.", "leave_id": lr.id})

    def _fact_driven(v) -> bool:
        # an overlap with work IN PROGRESS that has since run longer is a new fact, not the manager's edit
        if v["rule"] not in ("TECH_OVERLAP", "BAY_OVERLAP") or not v.get("job_id"):
            return False
        mine = state.assignments_from_json(prop.assignments).get(int(v["job_id"]))
        return mine is not None and any(
            (fx.tech_id == mine.tech_id or fx.bay_id == mine.bay_id) and fx.start < mine.end and mine.start < fx.end
            for jid, fx in ctx.snap.fixed.items() if jid != mine.job_id)
    if prop.validation and prop.kind == "manual" and any(v["rule"] in manager_made and not _fact_driven(v)
                                                         for v in prop.validation):
        db.commit()  # an edit in this draft breaks a rule: the manager must fix the draft (never auto-rewritten)
        raise HTTPException(409, {"code": "VALIDATION_FAILED",
                                  "message": "This draft breaks schedule rules. Fix the highlighted jobs or use "
                                             "Repair conflicts, then approve again.", "violations": prop.validation})
    if prop.validation:
        reasons = [v["message"] for v in prop.validation]
        expired = [v for v in prop.validation if v["rule"] == "PAST_START"]
        cause = "expired" if expired else "new_facts"
        cause_label = ("The approval time passed: the move it proposed is now in the past"
                       if expired else "Workshop facts changed since the plan was made")
        rev, changes, newly = rebase(db, user, prop)
        prop.status = "stale" if prop.status == "ready" else prop.status
        prop.metrics = {**(prop.metrics or {}), "revised_by": rev.id}
        emit(db, user.dealership_id, "plan.updated", actor=user, entity="plan", entity_id=prop.id,
             payload={"id": prop.id, "revised_id": rev.id}, roles=("manager",), planning=False)
        db.commit()
        raise HTTPException(409, {
            "code": "REVISION_REQUIRED",
            "message": f"{cause_label}, so it was NOT published. An updated plan with the fewest changes is "
                       "ready for your review.",
            "reasons": reasons, "cause": cause, "cause_label": cause_label,
            "revised_proposal_id": rev.id, "revised_valid": not rev.validation,
            "changes": changes, "newly_unscheduled": newly,
            "changed_visits": people.plan_visits(
                db, changes, [], {}, timeutil.tz(user_dealership(db, user)))["visits"],
            "blockers": [v["message"] for v in (rev.validation or [])],
            "valid_until_label": (rev.metrics or {}).get("valid_until_label")})
    prev_ver = db.get(ScheduleVersion, h.version_id) if h.version_id else None
    new_a = state.assignments_from_json(prop.assignments)
    prev_a = state.assignments_from_json(prev_ver.assignments) if prev_ver else {}
    diff = planner.compute_diff(ctx.snap, {k: v for k, v in prev_a.items() if k in ctx.snap.jobs}, new_a,
                                {int(k): v for k, v in prop.unassigned.items()})
    triggering = []
    for did in prop.disruption_ids or []:
        dd = db.get(Disruption, did)
        if dd:
            triggering.append({"disruption_id": dd.id, "family": dd.family, "reason": dd.reason,
                               "facts": dd.facts})
    ver = ScheduleVersion(dealership_id=user.dealership_id, date=prop.date, version=h.version + 1,
                          assignments=prop.assignments, unassigned=prop.unassigned, locks=prop.locks or {},
                          actor_id=user.id, reason=reason.strip(), diff=diff, validation=[], metrics=prop.metrics,
                          triggering=triggering, proposal_id=prop.id,
                          restored_from_version=(prop.metrics or {}).get("restore_of"))
    db.add(ver)
    db.flush()
    h.version, h.version_id = ver.version, ver.id
    prop.status = "published"
    # apply durations edited in the draft to the jobs' planning estimates (a manager decision, audited)
    for k, mins in (prop.duration_overrides or {}).items():
        j = db.get(Job, int(k))
        if j and j.status in ("unscheduled", "scheduled", "paused"):
            j.remaining_minutes = int(mins)
            j.revision += 1
    for jid, j in ctx.jobs.items():
        if j.status in ("unscheduled", "scheduled"):
            j.status = "scheduled" if jid in new_a else "unscheduled"
    zone = timeutil.tz(user_dealership(db, user))
    when = timeutil.fmt_time(timeutil.record_now(), zone)
    for other in db.scalars(select(PlanProposal).where(PlanProposal.dealership_id == user.dealership_id,
                                                       PlanProposal.date == prop.date, PlanProposal.id != prop.id,
                                                       PlanProposal.status.in_(["ready", "draft"]))):
        if other.kind in ("candidate", "initial"):
            other.status = "stale"   # alternatives A and C are retired together with publishing B
        # manual drafts are preserved; their base is now old, so they must be reviewed (publish 409s until rebuilt)
        other.metrics = {**(other.metrics or {}), "superseded_by": {"version": ver.version, "actor": user.name,
                                                                    "at": when, "proposal_id": prop.id}}
    settle_cases(db, user, prop, ver, ctx, new_a, {int(k): v for k, v in prop.unassigned.items()}, when)
    _publish_notifications(db, user, ctx, ver, diff, reason)
    return ver


def _case_jobs(db: Session, d: Disruption) -> list[int]:
    e = d.entity or {}
    if e.get("job_ids"):
        return [int(x) for x in e["job_ids"]]
    if e.get("job_id"):
        return [int(e["job_id"])]
    if e.get("ro_id"):
        return list(db.scalars(select(Job.id).where(Job.ro_id == int(e["ro_id"]),
                                                    Job.status.in_(["unscheduled", "scheduled", "paused", "active"]))))
    # resource cases (absence, bay): the work the case actually affected
    ids = [int(x) for x in e.get("handoff_job_ids") or []]
    ids += [int(v["job_id"]) for v in (d.impact or {}).get("violations", []) if v.get("job_id")]
    return sorted(set(ids))


# cases a schedule can never settle by itself: they wait for a fact from a person (arrival, receipt, verification)
_HUMAN_FACT = ("checkin_mismatch", "parts_overdue")


def settle_cases(db: Session, user: User, prop: PlanProposal, ver: ScheduleVersion, ctx: state.PlanContext,
                 new_a: dict, unassigned: dict, when: str):
    """In the SAME transaction as the new version: close every case that version settles, keep genuinely
    outstanding work visible with an owner, and send the rest back for re-evaluation against the new version."""
    linked = set(prop.disruption_ids or [])
    label = f"Handled in schedule v{ver.version} by {user.name.split(' (')[0]} at {when}"
    for d in list(db.scalars(select(Disruption).where(Disruption.dealership_id == user.dealership_id,
                                                      Disruption.date == prop.date,
                                                      Disruption.status.in_(dsvc.OPEN)).with_for_update())):
        if d.family in _HUMAN_FACT:
            continue
        if d.family == "deadline_request":
            if d.id in linked:
                ro = db.get(RepairOrder, (d.entity or {}).get("ro_id"))
                end = planner.ro_completion(ctx.snap, new_a).get(ro.id) if ro else None
                wmin = timeutil.to_min(ro.requested_deadline, ro.date, ctx.zone) if ro and ro.requested_deadline else None
                if ro is not None:
                    ro.requested_deadline_status = "confirmed" if (end is not None and wmin is not None
                                                                   and end <= wmin) else "not_possible"
                dsvc.close(db, d, kind="handled", label=label, resolution=label, actor=user, version=ver.version)
            continue
        if d.family == "no_show" and not (d.entity or {}).get("opportunity"):
            continue   # suspected no-show: still needs the desk to confirm arrival or absence
        jobs = [j for j in _case_jobs(db, d) if j in ctx.snap.jobs]
        open_jobs = [j for j in jobs if j in unassigned and j not in new_a]
        accommodated = bool(jobs) and all(j in new_a or j in ctx.snap.fixed for j in jobs)
        if d.id in linked or (d.family in ("walk_in", "extra_work", "late_arrival") and accommodated):
            if open_jobs:
                names = ", ".join(ctx.snap.jobs[j].name
                                  for j in open_jobs)
                d.resolved_version = ver.version
                dsvc.set_status(db, d, "needs_intervention", owner="manager",
                                next_action=f"{len(open_jobs)} service(s) still need a slot: {names}. "
                                            "Defer, rebook or find capacity.",
                                resolution=f"Partly handled in v{ver.version}",
                                outcome={"kind": "intervention", "owner": "manager", "partial": True,
                                         "version": ver.version, "label": f"Partly handled in v{ver.version}",
                                         "next_action": f"{len(open_jobs)} service(s) still need a slot",
                                         "open_job_ids": open_jobs})
            else:
                dsvc.close(db, d, kind="handled", label=label, resolution=f"{label}: {prop.label or 'plan'}",
                           actor=user, version=ver.version)
                d.entity = {**(d.entity or {}), "published_proposal_id": prop.id}
        else:
            # not settled by this version: re-check it against v{ver} (never left pointing at retired options)
            d.status = "detected"
            d.outcome = {"kind": "rechecking", "version": ver.version,
                         "label": f"Re-checking against schedule v{ver.version}"}
            d.updated_at = dsvc._now()
            emit(db, d.dealership_id, "disruption.updated", entity="disruption", entity_id=d.id,
                 payload={"id": d.id, "family": d.family, "status": d.status, "date": str(d.date)},
                 roles=("manager",), planning=False)


def _publish_notifications(db: Session, user: User, ctx: state.PlanContext, ver: ScheduleVersion, diff: list,
                           reason: str):
    zone = ctx.zone
    d = user.dealership_id
    ev = emit(db, d, "schedule.published", actor=user, entity="schedule", entity_id=ver.id,
              schedule_version=ver.version, payload={"version": ver.version, "date": str(ver.date),
                                                     "changed_jobs": len(diff), "reason": reason},
              roles=("manager",), planning=False)
    notify(db, ev, users_with_role(db, d, "manager"), "schedule.published", f"Schedule v{ver.version} published",
           f"{len(diff)} job change(s). Reason: {reason}", {"version": ver.version})
    # technicians: only their own changed queue, with acknowledgment
    by_tech = _changed_by_tech(ctx.snap, diff)
    techs = {t.id: t for t in db.scalars(select(Technician).where(Technician.id.in_(list(by_tech) or [-1])))}
    for tid, rows in by_tech.items():
        t = techs.get(tid)
        if not t or not t.user_id:
            continue
        lines = []
        for r in rows:
            b, a = r["before"], r["after"]
            if a and a["tech_id"] == tid:
                old = f"{b['start_label']} ({b['tech']}, {b['bay']})" if b else "new"
                lines.append(f"{r['job']}: {old} → {a['start_label']}–{a['end_label']} bay {a['bay']}")
            elif b and b["tech_id"] == tid:
                lines.append(f"{r['job']}: removed from your queue" + (f" (now {a['tech']})" if a else ""))
        tev = emit(db, d, "schedule.queue_changed", actor=user, entity="schedule", entity_id=ver.id,
                   schedule_version=ver.version, payload={"version": ver.version}, roles=(), users=(t.user_id,),
                   planning=False)
        notify(db, tev, [t.user_id], "queue.changed", f"Your queue changed (v{ver.version})",
               "\n".join(lines) + f"\nReason: {reason}", {"version": ver.version, "changes": lines},
               requires_ack=True)
    # parts counter: required-by time changes for jobs with parts
    jobs_with_parts = set(db.scalars(select(JobPart.job_id).where(JobPart.job_id.in_([r["job_id"] for r in diff] or [-1]),
                                                                 JobPart.status.notin_(["issued"]))))
    parts_rows = [r for r in diff if r["job_id"] in jobs_with_parts]
    if parts_rows:
        pev = emit(db, d, "schedule.required_by_changed", actor=user, entity="schedule", entity_id=ver.id,
                   schedule_version=ver.version, payload={"version": ver.version, "jobs": [r["job_id"] for r in parts_rows]},
                   roles=("parts",), planning=False)
        notify(db, pev, users_with_role(db, d, "parts"), "parts.required_by",
               "Parts required-by times changed",
               "\n".join(f"{r['job']}: required by {r['after']['start_label'] if r['after'] else 'unscheduled'}"
                         for r in parts_rows), {"version": ver.version})
    # customers: committed pickup change (coalesced, threshold) — only from published plans
    s = get_settings()
    new_a = state.assignments_from_json(ver.assignments)
    comp = planner.ro_completion(ctx.snap, {k: v for k, v in new_a.items() if k in ctx.snap.jobs})
    for ro_id, ro in ctx.ros.items():
        if ro_id not in comp or ro.status in ("ready", "invoiced", "closed", "cancelled"):
            continue
        unassigned_here = any(ctx.snap.jobs[int(j)].ro_id == ro_id for j in ver.unassigned if int(j) in ctx.snap.jobs)
        if unassigned_here:
            continue
        new_pick = timeutil.from_min(comp[ro_id], ctx.date, zone)
        ref = ro.committed_pickup or ro.promised_pickup
        if ref is None:
            ro.committed_pickup = new_pick
            continue
        delta = abs((new_pick - ref).total_seconds()) / 60
        if delta < s.pickup_notice_threshold_min:
            continue
        old_label = timeutil.fmt_time(ref, zone)
        ro.committed_pickup = new_pick
        cust = db.get(Customer, ro.customer_id)
        if not cust or not cust.user_id:
            continue
        cev = emit(db, d, "ro.pickup_changed", actor=user, entity="repair_order", entity_id=ro.id,
                   schedule_version=ver.version,
                   payload={"ro_id": ro.id, "old": old_label, "new": timeutil.fmt_time(new_pick, zone)},
                   roles=("manager",), users=(cust.user_id,), planning=False)
        friendly = "a newly published workshop schedule"
        # Share only the category of a disruption explicitly linked to this visit.
        labels = {"parts": "a parts availability update", "late_arrival": "a revised arrival time",
                  "extra_work": "a change in approved work", "overrun": "additional service time"}
        for trigger in ver.triggering or []:
            issue = db.get(Disruption, trigger["disruption_id"])
            if issue and (issue.entity or {}).get("ro_id") == ro.id and issue.family in labels:
                friendly = labels[issue.family]
                break
        notify(db, cev, [cust.user_id], "pickup.changed", f"Updated pickup time for {ro.number}",
               f"Your estimated pickup has changed from {old_label} to {timeutil.fmt_time(new_pick, zone)} "
               f"due to {friendly}. We're sorry for any inconvenience.",
               {"ro_id": ro.id, "old": old_label, "new": timeutil.fmt_time(new_pick, zone), "version": ver.version,                 "href": f"/customer/appointments?id={ro.appointment_id}" if ro.appointment_id else "/customer"},
               channels=("in_app",))
        emit(db, d, "notification.delivered", entity="repair_order", entity_id=ro.id,
             payload={"type": "pickup.changed", "ro_id": ro.id}, roles=(), users=(cust.user_id,), planning=False)


def restore_draft(db: Session, user: User, date: dt.date, target_version: int) -> PlanProposal:
    ver = db.scalars(select(ScheduleVersion).where(ScheduleVersion.dealership_id == user.dealership_id,
                                                   ScheduleVersion.date == date,
                                                   ScheduleVersion.version == target_version)).one_or_none()
    if ver is None:
        raise HTTPException(404, "Version not found")
    p = new_draft(db, user, date, assignments=ver.assignments, unassigned=ver.unassigned,
                  label=f"Restore v{target_version}", kind="restore")
    p.locks = dict(ver.locks or {})
    p.metrics = {**(p.metrics or {}), "restore_of": target_version}
    evaluate(db, p)
    p.metrics = {**(p.metrics or {}), "restore_of": target_version}
    if p.validation:
        # suggest a feasible restorative plan: minimal change from the restored assignments
        ctx = ctx_for(db, p)
        from ..scheduling import heuristic
        base = {k: v for k, v in state.assignments_from_json(ver.assignments).items() if k in ctx.snap.jobs}
        h = heuristic.solve(ctx.snap, "minimal_change", base=base)
        if not guardian.validate(ctx.snap, h.assignments, h.unassigned):
            alt = new_draft(db, user, date, assignments=state.assignments_to_json(h.assignments),
                            unassigned={str(k): v for k, v in h.unassigned.items()},
                            label=f"Feasible restore of v{target_version}", kind="restore")
            alt.metrics = {**(alt.metrics or {}), "restore_of": target_version}
            p.metrics = {**p.metrics, "suggested_feasible_draft_id": alt.id}
    return p
