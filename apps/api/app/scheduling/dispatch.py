"""Explainable technician dispatch ranking.

score = w_skill*skill_fit + w_pickup*pickup_feasibility + w_start*start_soon
        + w_cap*remaining_capacity + w_cont*continuity           (all in [0,1])

skill_fit          = (prof - min_prof) / (5 - min_prof)   (1.0 if min_prof == 5)
pickup_feasibility = 1 - min(lateness, 120) / 120          lateness = projected RO completion - promise (>=0)
                                                          (1.0 when the RO has no promise)
start_soon         = 1 - min(wait, 240) / 240              wait = feasible start - job lower bound
remaining_capacity = 1 - min(projected_load, 1)            projected_load = (remaining assigned minutes
                                                          + this job) / remaining productive minutes
                                                          (0 when no productive minutes remain)
continuity         = 1 if the technician already holds work on the same RO/vehicle, else 0
Ties are broken deterministically by (finish time, technician id, bay id).
Hard constraints filter candidates first; scores are only soft preferences.
"""
from __future__ import annotations

from typing import Optional

from .core import Assignment, Snapshot, fmt_min
from .heuristic import Occupancy, earliest_slot, lower_bound

DEFAULT_WEIGHTS = {"skill_fit": 0.30, "pickup_feasibility": 0.25, "start_soon": 0.20,
                   "remaining_capacity": 0.15, "continuity": 0.10}


def recommend(snap: Snapshot, job_id: int, base: Optional[dict[int, Assignment]] = None,
              weights: Optional[dict] = None, top: int = 3) -> dict:
    weights = weights or DEFAULT_WEIGHTS
    base = dict(snap.published if base is None else base)
    base.pop(job_id, None)
    base = {k: v for k, v in base.items() if k in snap.jobs}
    for k, v in snap.fixed.items():
        if k in snap.jobs:
            base[k] = v
    job = snap.jobs[job_id]
    occ = Occupancy()
    for a in base.values():
        occ.add(a, snap.jobs[a.job_id].ro_id)

    rejected = []
    lb = lower_bound(snap, job, base)
    if lb is None:
        return {"job_id": job_id, "options": [], "rejected": [],
                "blocked_reason": "Part has no confirmed source/ETA" if job.parts_ready is None
                else "Prerequisite job is not scheduled"}
    promise = snap.ro_promise.get(job.ro_id)
    options = []
    for t in sorted(snap.techs.values(), key=lambda t: t.id):
        prof = t.skills.get(job.skill, 0)
        if prof < job.min_prof:
            rejected.append({"tech_id": t.id, "tech": t.name,
                             "reason": f"Not qualified: '{job.skill}' level {prof} < required {job.min_prof}"})
            continue
        if job.cert and job.cert not in t.certs:
            rejected.append({"tech_id": t.id, "tech": t.name, "reason": f"Missing certification '{job.cert}'"})
            continue
        if job.pinned_tech is not None and job.pinned_tech != t.id:
            rejected.append({"tech_id": t.id, "tech": t.name, "reason": "Started non-interruptible work is pinned to another technician"})
            continue
        # projected load
        avail = sum(max(0, e - max(s, snap.now)) for s, e in t.windows)
        assigned = sum(max(0, a.end - max(a.start, snap.now)) for a in base.values() if a.tech_id == t.id)
        best_for_tech = None
        for b in sorted(snap.bays.values(), key=lambda b: b.id):
            if job.bay_cap not in b.caps:
                continue
            s = earliest_slot(snap, job, t.id, b.id, lb, occ)
            if s is None:
                continue
            e = s + job.duration
            key = (e, b.id)
            if best_for_tech is None or key < best_for_tech[0]:
                best_for_tech = (key, b, s, e)
        if best_for_tech is None:
            rejected.append({"tech_id": t.id, "tech": t.name,
                             "reason": "Unavailable: no free window with a compatible bay before end of shift"})
            continue
        _, b, s, e = best_for_tech
        load = (assigned + job.duration) / avail if avail > 0 else 1.0
        skill_fit = 1.0 if job.min_prof >= 5 else max(0.0, min(1.0, (prof - job.min_prof) / (5 - job.min_prof)))
        others = [a.end for a in base.values() if snap.jobs[a.job_id].ro_id == job.ro_id]
        ro_end = max([e, snap.ro_completed_end.get(job.ro_id, 0)] + others)
        lateness = max(0, ro_end - promise) if promise is not None else 0
        pickup = 1.0 - min(lateness, 120) / 120
        wait = s - lb
        start_soon = 1.0 - min(wait, 240) / 240
        cap = 1.0 - min(load, 1.0)
        cont = 1.0 if any(a.tech_id == t.id and snap.jobs[a.job_id].ro_id == job.ro_id for a in base.values()) else 0.0
        comps = {"skill_fit": round(skill_fit, 3), "pickup_feasibility": round(pickup, 3),
                 "start_soon": round(start_soon, 3), "remaining_capacity": round(cap, 3), "continuity": cont}
        score = sum(weights[k] * v for k, v in comps.items())
        reasons = [
            f"{job.skill} level {prof}" + (f", {job.cert} certified" if job.cert else ""),
            f"{round(load * 100)}% projected load",
            f"earliest feasible {fmt_min(s)} (bay {b.code})",
            f"finishes {fmt_min(e)}",
        ]
        if promise is not None:
            reasons.append("pickup on time" if lateness == 0 else f"pickup late by {lateness} min")
        if cont:
            reasons.append("already working on this vehicle")
        options.append({"tech_id": t.id, "tech": t.name, "bay_id": b.id, "bay": b.code, "start": s, "end": e,
                        "start_label": fmt_min(s), "end_label": fmt_min(e), "score": round(score, 4),
                        "components": comps, "projected_load": round(load, 3), "lateness": lateness,
                        "reasons": reasons, "summary": f"{t.name}: " + ", ".join(reasons)})
    options.sort(key=lambda o: (-o["score"], o["end"], o["tech_id"], o["bay_id"]))
    for i, o in enumerate(options):
        o["rank"] = i + 1
    return {"job_id": job_id, "job": job.code, "weights": weights, "lower_bound": lb,
            "lower_bound_label": fmt_min(lb), "options": options[:top], "all_feasible": len(options),
            "rejected": rejected}
