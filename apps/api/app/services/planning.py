"""Planner service: analyze impact of new facts and generate validated recovery candidates.

Triggered automatically by the planner worker (debounced per dealership/date) whenever a
disruption is in state 'detected'; also callable for a manual replan. One planner per
dealership/date via advisory lock. Candidates are drafts — never auto-published.
"""
from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..events import emit, notify, users_with_role
from ..models import Disruption, User
from ..scheduling import planner
from . import disruptions as dsvc
from . import schedule as ssvc
from . import state

log = logging.getLogger("planner")


def analyze(db: Session, dealership_id: int, date: dt.date, *, actor: User | None = None,
            force: bool = False, manual_reason: str | None = None) -> dict:
    ssvc.advisory_lock(db, dealership_id, date)
    opened = list(db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                                      Disruption.date == date,
                                                      Disruption.status.in_(["detected", "analyzing"]))
                             .with_for_update(skip_locked=True)))
    if manual_reason:
        opened.append(dsvc.raise_(db, dealership_id=dealership_id, date=date, family="manual",
                                  source=f"Manual replan by {actor.name if actor else 'manager'}",
                                  reason=manual_reason, condition_key=f"manual:{date}:{dt.datetime.now().timestamp()}",
                                  severity="low", actor=actor))
    if not opened and not force:
        return {"status": "nothing_to_do"}
    for d in opened:
        d.status = "analyzing"
    db.flush()
    s = get_settings()
    ctx = state.build(db, dealership_id, date)
    snap = ctx.snap
    impact = planner.impact_of_facts(snap)
    pub = state.effective_published(ctx)
    cands = planner.generate_candidates(snap, time_limit=s.solver_time_limit_s, risk_samples=s.risk_samples,
                                        part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                        received=ctx.received)
    # a candidate is meaningful only if it differs from the effective published plan
    def differs(c):
        return any(r for r in planner.compute_diff(snap, pub, c.assignments, c.unassigned)
                   if r["change"] != ["remains unassigned"])
    useful = [c for c in cands if differs(c)]
    # work taken out of a published plan because newer facts broke it ("Needs recovery") is an impact until placed
    _, _pver = state.published(db, dealership_id, date)
    needs_rec = [int(k) for k, v in (dict(_pver.unassigned) if _pver else {}).items()
                 if str(v).startswith("Needs recovery") and int(k) in snap.jobs]
    impacted = bool(impact["violations"] or impact["predicted_late"] or needs_rec)
    new_work_or_opportunity = any(d.family in ("walk_in", "extra_work", "manual") or (d.entity or {}).get("opportunity")
                                  for d in opened) or force
    if not impacted and not new_work_or_opportunity:
        useful = []
    result = {"impact": impact, "candidates": 0}
    ids = [d.id for d in opened]
    if not useful:
        for d in opened:
            rechk = (d.outcome or {}).get("kind") == "rechecking"
            if not impacted:
                if rechk:
                    v = (d.outcome or {}).get("version")
                    dsvc.close(db, d, kind="handled", label=f"No longer affects the schedule after v{v}",
                               resolution=f"Re-checked against v{v}: the published schedule already accounts for it",
                               version=v)
                else:
                    dsvc.set_status(db, d, "no_impact", impact=impact,
                                    resolution="Keep current schedule: every promise still holds and no better "
                                               "option was found",
                                    outcome={"kind": "keep", "label": "Keep current schedule",
                                             "reason": _keep_reason(d, impact, ctx)})
            else:
                dsvc.set_status(db, d, "needs_intervention", impact=impact, owner="manager",
                                next_action=_intervention_action(ctx, impact),
                                resolution="No safe same-day recovery found",
                                outcome={"kind": "intervention", "owner": "manager",
                                         "next_action": _intervention_action(ctx, impact),
                                         "affected": _affected(ctx, impact),
                                         **({"open_job_ids": needs_rec} if needs_rec else {})})
        result["status"] = "no_impact" if not impacted else "needs_intervention"
        return result
    if not cands:
        result["status"] = "needs_intervention"
        return result
    # cases still waiting on the options this analysis retires are carried forward onto the new options, so no
    # case is ever left pointing at a retired plan (the board, Recovery and counts stay consistent)
    carried = [d for d in db.scalars(select(Disruption).where(Disruption.dealership_id == dealership_id,
                                                              Disruption.date == date,
                                                              Disruption.status == "plans_ready",
                                                              Disruption.id.notin_(ids or [-1]))
                                     .with_for_update(skip_locked=True))]
    ids = ids + [d.id for d in carried]
    opened = opened + carried
    props = ssvc.persist_candidates(db, ctx, useful, disruption_ids=ids, actor=actor)
    rec = next((c for c in useful if c.recommended), useful[0])
    try:
        comparison = planner.compare_with_current_order(snap, rec.metrics)
    except Exception:  # noqa: BLE001  (comparison is explanatory only)
        comparison = None
    for p in props:
        if p.recommended and comparison:
            p.metrics = {**(p.metrics or {}), "comparison": comparison}
    hit = {v.get("job_id") for v in impact.get("violations", []) if v.get("job_id")}
    still_open = []
    for d in opened:
        mine = [j for j in ssvc._case_jobs(db, d) if j in snap.jobs] or sorted(hit)
        if mine and all(j in rec.unassigned for j in mine):
            # no option can do this case's work today -> a person must decide (the options may still tidy the board)
            act = _intervention_action(ctx, impact)
            dsvc.set_status(db, d, "needs_intervention", impact={**impact, "proposal_ids": [p.id for p in props]},
                            owner="manager", next_action=act, resolution="No safe same-day recovery",
                            outcome={"kind": "intervention", "owner": "manager", "next_action": act,
                                     "affected": _affected(ctx, impact), "proposal_ids": [p.id for p in props],
                                     "blocked_jobs": [rec.unassigned[j] for j in mine],
                                     "earliest_alternative": _next_open_label(ctx)})
        else:
            still_open.append(d)
    opened = still_open
    for d in opened:
        dsvc.set_status(db, d, "plans_ready", impact={**impact, "proposal_ids": [p.id for p in props]},
                        outcome={"kind": "recommendation", "proposal_ids": [p.id for p in props],
                                 "recommended_id": next((p.id for p in props if p.recommended), props[0].id)})
    ev = emit(db, dealership_id, "plan.generated", actor=actor, entity="plan", entity_id=props[0].id,
              payload={"proposal_ids": [p.id for p in props], "disruption_ids": ids}, roles=("manager",),
              planning=False)
    notify(db, ev, users_with_role(db, dealership_id, "manager"), "plan.generated",
           f"{len(props)} recovery option(s) ready",
           "; ".join(f"{p.label}{' (recommended)' if p.recommended else ''}" for p in props),
           {"proposal_ids": [p.id for p in props], "disruption_ids": ids})
    result.update(status="plans_ready", candidates=len(props), proposal_ids=[p.id for p in props])
    auto = _maybe_auto_apply(db, ctx, opened, props)
    if auto:
        result.update(status="auto_applied", version=auto)
    return result


NEVER_AUTO = ("tech_absence", "deadline_request", "extra_work", "no_show", "late_arrival", "walk_in", "manual")


def _maybe_auto_apply(db, ctx, opened, props) -> int | None:
    """Optional, narrowly bounded auto-apply (off by default). Only a time shift for the case's own work on the
    same technician and bay, with no pickup change, no cost, nothing newly unscheduled and a clean validation.
    Never leave, never customer consent, never reassignments. Audited and undoable like any version."""
    from ..models import User as _U
    st = ctx.dealership.settings or {}
    if not st.get("auto_apply_low_risk", get_settings().auto_apply_default):
        return None
    if not opened or any(d.family in NEVER_AUTO for d in opened):
        return None
    rec = next((p for p in props if p.recommended), None)
    if rec is None or rec.validation or (rec.metrics or {}).get("pickups_changed"):
        return None
    m = rec.metrics or {}
    if m.get("added_sourcing_cost_paise") or m.get("jobs_unassigned", 0) > 0:
        return None
    own = set()
    for d in opened:
        own |= set(ssvc._case_jobs(db, d))
    for row in rec.diff or []:
        if set(row.get("change") or []) - {"earlier", "later"} or row.get("job_id") not in own:
            return None
    actor = db.scalars(select(_U).where(_U.dealership_id == ctx.dealership.id, _U.role == "manager",
                                        _U.active.is_(True)).order_by(_U.id)).first()
    if actor is None:
        return None
    ver = ssvc.publish(db, actor, rec.id, ctx.version,
                       "Auto-applied by the low-risk policy (same technician and bay, no pickup change, no cost); "
                       "undo is available in Impact & History")
    rec.metrics = {**(rec.metrics or {}), "auto_applied": True}
    return ver.version


def pending_dates(db: Session, older_than_s: float) -> list[tuple[int, dt.date]]:
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=older_than_s)
    rows = db.execute(select(Disruption.dealership_id, Disruption.date)
                      .where(Disruption.status == "detected", Disruption.updated_at <= cutoff)
                      .group_by(Disruption.dealership_id, Disruption.date)).all()
    # batching: wait until the newest fact for that dealership/date is older than the debounce window
    out = []
    for did, date in rows:
        newest = db.scalar(select(Disruption.updated_at).where(Disruption.dealership_id == did, Disruption.date == date,
                                                               Disruption.status == "detected")
                           .order_by(Disruption.updated_at.desc()).limit(1))
        if newest is None or newest <= cutoff:
            out.append((did, date))
    return out


def _keep_reason(d: Disruption, impact: dict, ctx=None) -> str:
    if d.family == "duration" and (d.entity or {}).get("opportunity") and ctx is not None:
        return _gap_reason(d, ctx)
    if d.family == "tech_absence":
        return "The absence does not touch any scheduled work"
    return "The published schedule still meets every promise"


def _affected(ctx, impact: dict) -> list[dict]:
    out = []
    seen = set()
    for v in impact.get("violations", []):
        jid = v.get("job_id")
        if jid and jid in ctx.jobs and jid not in seen:
            seen.add(jid)
            j = ctx.jobs[jid]
            ro = ctx.ros.get(j.ro_id)
            out.append({"job_id": jid, "ro_id": j.ro_id, "ro": ro.number if ro else None, "service": j.name,
                        "blocker": v.get("message")})
    for p in impact.get("predicted_late", []):
        if p.get("ro_id") not in {o["ro_id"] for o in out}:
            ro = ctx.ros.get(p.get("ro_id"))
            out.append({"ro_id": p.get("ro_id"), "ro": ro.number if ro else None, "blocker": "Pickup at risk"})
    return out[:12]


def _intervention_action(ctx, impact: dict) -> str:
    n = len(_affected(ctx, impact))
    return (f"No valid same-day plan for {n} vehicle(s). Call the affected customers, then defer, rebook or "
            "approve extra capacity (overtime only if your policy allows it).")


def _gap_reason(d: Disruption, ctx) -> str:
    """Explain specifically why freed time (early finish) cannot be used: technician gap vs bay vs readiness."""
    from ..scheduling.core import fmt_min
    from ..scheduling.heuristic import eligible_techs
    snap = ctx.snap
    jid = (d.entity or {}).get("job_id")
    j = ctx.jobs.get(jid) if jid else None
    tech_id = j.last_tech_id if j else None
    from ..models import Job as _Job
    if tech_id is None and jid:
        jj = None
        try:
            from sqlalchemy.orm import object_session
            jj = object_session(d).get(_Job, jid)
        except Exception:  # noqa: BLE001
            pass
        tech_id = jj.last_tech_id if jj else None
    if tech_id not in snap.techs:
        return "The published schedule still meets every promise; no ready job could use the freed time"
    t = snap.techs[tech_id]
    nxt = min([a.start for a in snap.published.values() if a.tech_id == tech_id and a.start >= snap.now
               and a.job_id in snap.jobs] or [t.shift[1]])
    gap = max(0, nxt - snap.now)
    reasons = []
    for job in snap.jobs.values():
        if job.id in snap.fixed:
            continue
        pa = snap.published.get(job.id)
        if pa and pa.tech_id == tech_id:
            continue
        if tech_id not in eligible_techs(snap, job):
            continue
        if job.vehicle_ready > snap.now:
            reasons.append(f"{snap.ro_code.get(job.ro_id)} ({job.name}) has not arrived yet")
        elif job.parts_ready is None or job.parts_ready > snap.now:
            reasons.append(f"{snap.ro_code.get(job.ro_id)} ({job.name}) is waiting for parts")
        elif job.duration > gap:
            reasons.append(f"{snap.ro_code.get(job.ro_id)} ({job.name}) needs {job.duration} min")
    head = (f"{t.name} is free for {gap} min ({fmt_min(snap.now)}–{fmt_min(nxt)}), "
            "but no checked-in, authorised job that matches their skills fits")
    return head + (": " + "; ".join(reasons[:3]) if reasons else "") + ". Keep current schedule."


def _next_open_label(ctx) -> str | None:
    import datetime as _dt
    from . import calendar
    try:
        d = calendar.next_open_day(ctx.dealership, ctx.date + _dt.timedelta(days=1))
        h = calendar.day_hours(ctx.dealership, d)
        return f"{d.strftime('%a %d %b')} from {timeutil.fmt_min_label(h[0])}" if h else None
    except Exception:  # noqa: BLE001
        return None
