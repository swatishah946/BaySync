"""Customer-first descriptions: who, which vehicle, which services, what happens to their pickup.

Every manager surface (cases, plans, previews, alerts) leads with the customer and vehicle; job and RO numbers are
secondary detail. Multiple services for one visit are grouped.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..models import Customer, Disruption, Job, RepairOrder, Vehicle
from ..scheduling.core import fmt_min


def visit(db: Session, ro_id: int | None, zone=None) -> dict | None:
    if not ro_id:
        return None
    ro = db.get(RepairOrder, int(ro_id))
    if ro is None:
        return None
    c = db.get(Customer, ro.customer_id)
    v = db.get(Vehicle, ro.vehicle_id)
    jobs = list(db.scalars(select(Job).where(Job.ro_id == ro.id).order_by(Job.id)))
    f = (lambda t: timeutil.fmt_time(t, zone)) if zone else (lambda t: None)
    return {"ro_id": ro.id, "ro": ro.number, "customer": c.name if c else None, "phone": c.phone if c else None,
            "vehicle": f"{v.make} {v.model}" if v else None, "registration": v.registration if v else None,
            "services": [j.name for j in jobs if j.status not in ("declined",)],
            "waiting": ro.waiting, "arrived": ro.arrived_at is not None, "status": ro.status,
            "promise_label": f(ro.promised_pickup), "estimate_label": f(ro.committed_pickup),
            "requested_deadline_label": f(ro.requested_deadline),
            "bay_hold": bool(ro.bay_hold_id)}


def title(v: dict | None) -> str:
    if not v:
        return ""
    return f"{v['customer']} · {v['vehicle']}"


def case_ro(db: Session, d: Disruption) -> int | None:
    e = d.entity or {}
    if e.get("ro_id"):
        return int(e["ro_id"])
    if e.get("job_id"):
        j = db.get(Job, int(e["job_id"]))
        return j.ro_id if j else None
    return None


def plan_visits(db: Session, diff: list[dict], pickups: list[dict], unassigned: dict, zone, threshold: int = 10) -> dict:
    """Group a plan's changes by vehicle visit. Distinguishes job start, vehicle-ready time and the pickup promise,
    and separates a pre-existing problem (already late/blocked before this plan) from this plan's impact."""
    by: dict[int, dict] = {}

    def slot(ro_id):
        if ro_id not in by:
            by[ro_id] = {**(visit(db, ro_id, zone) or {"ro_id": ro_id}), "changes": [], "pickup": None,
                         "effect": "same", "needs_call": False, "pre_existing": None}
        return by[ro_id]

    for r in diff or []:
        if not r.get("ro_id"):
            continue
        s = slot(r["ro_id"])
        j = db.get(Job, r["job_id"])
        b, a = r.get("before"), r.get("after")
        s["changes"].append({"service": j.name if j else r.get("job"), "job": r.get("job"), "change": r.get("change"),
                             "before": f"{b['start_label']} with {b['tech']} (bay {b['bay']})" if b else None,
                             "after": f"{a['start_label']}–{a['end_label']} with {a['tech']} (bay {a['bay']})" if a else None,
                             "unassigned_reason": r.get("unassigned_reason")})
    for p in pickups or []:
        s = slot(p["ro_id"])
        before, after, promise = p.get("before"), p.get("after"), p.get("promised")
        s["pickup"] = {"promise": p.get("promised_label"), "before": p.get("before_label"),
                       "after": p.get("after_label"), "waiting": p.get("waiting")}
        if after is None:
            s["effect"] = "unscheduled"
            s["needs_call"] = True
        elif before is not None and after < before:
            s["effect"] = "better"
        elif before is not None and after > before:
            s["effect"] = "worse"
            s["needs_call"] = after > (promise or 0) and (after - max(before, promise or 0)) >= threshold
        if before is not None and promise is not None and before > promise:
            s["pre_existing"] = f"Already expected after the promise ({fmt_min(before)} vs {fmt_min(promise)}) " \
                                f"before this plan"
    for jid, reason in (unassigned or {}).items():
        j = db.get(Job, int(jid))
        if j is None:
            continue
        s = slot(j.ro_id)
        if not any(c.get("job") == j.code for c in s["changes"]):
            s["changes"].append({"service": j.name, "job": j.code, "change": ["remains unassigned"],
                                 "before": None, "after": None, "unassigned_reason": reason})
        if "Waiting for part" in str(reason) and not s.get("pre_existing"):
            s["pre_existing"] = f"Waiting for a part before this plan ({reason})"
    visits = sorted(by.values(), key=lambda v: ({"unscheduled": 0, "worse": 1, "better": 2}.get(v["effect"], 3),
                                                v.get("customer") or ""))
    newly = sum(1 for v in visits for c in v["changes"] if "newly scheduled" in (c.get("change") or []))
    moved = sum(1 for v in visits for c in v["changes"]
                if set(c.get("change") or []) & {"earlier", "later", "technician", "bay"})
    open_ = sum(1 for v in visits for c in v["changes"]
                if set(c.get("change") or []) & {"remains unassigned", "unassigned"})
    parts = []
    if newly:
        parts.append(f"{newly} service{'s' if newly != 1 else ''} newly assigned")
    parts.append(f"{moved} existing job{'s' if moved != 1 else ''} moved")
    if open_:
        parts.append(f"{open_} still need{'s' if open_ == 1 else ''} a slot")
    return {"visits": visits, "summary_line": " · ".join(parts),
            "benefits": [title(v) for v in visits if v["effect"] == "better"],
            "worse": [title(v) for v in visits if v["effect"] in ("worse", "unscheduled")],
            "calls": [title(v) for v in visits if v["needs_call"]]}
