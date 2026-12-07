"""Homepage business metrics. Every number comes with its definition and denominator, so nothing is a vanity KPI."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..models import (Dealership, PlanProposal, Quote, QuoteItem, RepairOrder, ScheduleVersion)
from . import state


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def compute(db: Session, did: int, date: dt.date, days: int = 30) -> dict:
    d = db.get(Dealership, did)
    zone = timeutil.tz(d)
    since = date - dt.timedelta(days=days - 1)
    out = []
    # 1) on-time pickups — ready no later than the committed pickup, among visits that became ready in the window
    ros = list(db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == did, RepairOrder.date >= since,
                                                    RepairOrder.date <= date, RepairOrder.ready_at.is_not(None))))
    with_promise = [r for r in ros if r.committed_pickup or r.promised_pickup]
    on_time = [r for r in with_promise if r.ready_at <= (r.committed_pickup or r.promised_pickup)]
    out.append({"key": "on_time_pickups", "label": "On-time pickups", "value": _pct(len(on_time), len(with_promise)),
                "unit": "%", "numerator": len(on_time), "denominator": len(with_promise),
                "definition": f"Visits ready no later than the pickup time the customer was given, out of visits "
                              f"with a pickup time that became ready in the last {days} days."})
    # 2) technician utilisation for the selected date (published plan vs shift minutes)
    ctx = state.build(db, did, date)
    pub = state.effective_published(ctx)
    booked = sum(a.end - a.start for a in pub.values() if a.job_id in ctx.snap.jobs)
    capacity = sum(sum(w[1] - w[0] for w in t.windows) for t in ctx.snap.techs.values())
    out.append({"key": "utilisation", "label": "Technician utilisation", "value": _pct(booked, capacity),
                "unit": "%", "numerator": booked, "denominator": capacity,
                "definition": f"Minutes of work in the published plan for {date.strftime('%a %d %b')}, out of the "
                              "technicians' remaining available shift minutes (breaks and leave excluded)."})
    # 3) extra-work approval rate and 4) approved value per repair order
    items = list(db.execute(select(QuoteItem, Quote).join(Quote, Quote.id == QuoteItem.quote_id)
                            .where(Quote.dealership_id == did, Quote.status == "decided",
                                   Quote.decided_at >= timeutil.from_min(0, since, zone))))
    decided = [i for i, _ in items if i.decision in ("approved", "declined")]
    approved = [i for i in decided if i.decision == "approved"]
    out.append({"key": "approval_rate", "label": "Extra-work approval rate", "value": _pct(len(approved), len(decided)),
                "unit": "%", "numerator": len(approved), "denominator": len(decided),
                "definition": f"Extra-work items customers approved, out of items they decided on (approved or "
                              f"declined) in the last {days} days."})
    ro_count = db.query(RepairOrder).filter(RepairOrder.dealership_id == did, RepairOrder.date >= since,
                                            RepairOrder.date <= date).count()
    value = sum(i.parts_paise + i.labor_paise for i in approved)
    out.append({"key": "approved_value_per_ro", "label": "Approved extra work per repair order",
                "value": round(value / ro_count) if ro_count else None, "unit": "paise", "numerator": value,
                "denominator": ro_count,
                "definition": f"Value (before tax) of approved extra work, divided by all repair orders in the last "
                              f"{days} days."})
    # 5) minutes of delay recovered — published recovery plans vs keeping the old order (same facts)
    rec = 0
    n = 0
    for v in db.scalars(select(ScheduleVersion).where(ScheduleVersion.dealership_id == did,
                                                      ScheduleVersion.date >= since, ScheduleVersion.date <= date,
                                                      ScheduleVersion.proposal_id.is_not(None))):
        p = db.get(PlanProposal, v.proposal_id)
        cmp = ((p.metrics or {}).get("comparison") or {}) if p else {}
        k, r = cmp.get("keep_order") or {}, cmp.get("recovery") or {}
        if k.get("deterministic_late_minutes_total") is not None and r.get("deterministic_late_minutes_total") is not None:
            rec += max(0, (k["deterministic_late_minutes_total"] + (k.get("waiting_late_minutes") or 0)) -
                       (r["deterministic_late_minutes_total"] + (r.get("waiting_late_minutes") or 0)))
            n += 1
    out.append({"key": "delay_recovered", "label": "Minutes of delay recovered", "value": rec, "unit": "min",
                "numerator": rec, "denominator": n,
                "definition": f"Predicted customer lateness avoided by the {n} published recovery plan(s) in the last "
                              f"{days} days, compared with keeping the old order under the same facts."})
    return {"date": str(date), "window_days": days, "metrics": out}
