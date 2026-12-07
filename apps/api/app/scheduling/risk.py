"""Monte Carlo stress test of a plan (simulated estimates, not a trained model).

Assumptions (configurable, shown in the UI):
  * not-started job duration multiplier ~ LogNormal(mu=0, sigma=0.18)
  * remaining duration of active work   ~ LogNormal(mu=0, sigma=0.25)
  * a part not yet physically received slips past its ETA with
    probability (1 - supplier reliability); slip ~ Exponential(mean 20 min)
  * a vehicle not yet arrived is late with p=0.2; lateness ~ Exponential(mean 10 min)
Execution model: technicians follow the plan order and never start a job
before its planned start; a job starts at the latest of planned start,
technician free, bay free, vehicle free, prerequisite end, part arrival and
vehicle arrival. Common random numbers: each job's draws are seeded from
(seed, job_id) so candidates are compared on identical samples.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .core import Assignment, Snapshot

ASSUMPTIONS = {
    "duration_sigma": 0.18,
    "active_sigma": 0.25,
    "part_slip_mean_min": 20.0,
    "vehicle_late_prob": 0.2,
    "vehicle_late_mean_min": 10.0,
}


@dataclass
class RiskResult:
    samples: int
    ro: dict[int, dict] = field(default_factory=dict)
    mean_on_time: float | None = None
    expected_total_delay: float = 0.0
    p90_max_delay: float = 0.0


def simulate(snap: Snapshot, assignments: dict[int, Assignment], unassigned: dict[int, str],
             samples: int = 500, seed: int = 2026, part_reliability: dict[int, float] | None = None,
             not_arrived: set[int] | None = None, received: set[int] | None = None) -> RiskResult:
    part_reliability = part_reliability or {}
    not_arrived = not_arrived or set()
    received = received if received is not None else set()
    n = samples
    order = sorted(assignments.values(), key=lambda a: (a.start, a.job_id))
    tech_free = defaultdict(lambda: np.zeros(n))
    bay_free = defaultdict(lambda: np.zeros(n))
    ro_free = defaultdict(lambda: np.zeros(n))
    end_of: dict[int, np.ndarray] = {}
    ro_end = defaultdict(lambda: np.zeros(n))
    for ro, e in snap.ro_completed_end.items():
        ro_end[ro] = np.full(n, float(e))

    for a in order:
        job = snap.jobs[a.job_id]
        rng = np.random.default_rng([seed, a.job_id])
        active = a.job_id in snap.fixed
        sigma = ASSUMPTIONS["active_sigma"] if active else ASSUMPTIONS["duration_sigma"]
        dur_planned = a.end - (max(a.start, snap.now) if active else a.start)
        mult = rng.lognormal(0.0, sigma, n)
        dur = np.maximum(1.0, dur_planned * mult)
        if active:
            start = np.full(n, float(max(a.start, snap.now)))
        else:
            start = np.full(n, float(a.start))
            start = np.maximum(start, tech_free[a.tech_id])
            start = np.maximum(start, bay_free[a.bay_id])
            start = np.maximum(start, ro_free[job.ro_id])
            if job.dep_job_id in end_of:
                start = np.maximum(start, end_of[job.dep_job_id])
            if job.parts_ready and job.id not in received:
                rel = part_reliability.get(job.id, 0.85)
                slip = rng.exponential(ASSUMPTIONS["part_slip_mean_min"], n) * (rng.random(n) > rel)
                start = np.maximum(start, job.parts_ready + slip)
            if job.ro_id in not_arrived:
                late = rng.exponential(ASSUMPTIONS["vehicle_late_mean_min"], n) * \
                    (rng.random(n) < ASSUMPTIONS["vehicle_late_prob"])
                start = np.maximum(start, job.vehicle_ready + late)
        end = start + dur
        end_of[a.job_id] = end
        tech_free[a.tech_id] = end
        bay_free[a.bay_id] = end
        ro_free[job.ro_id] = end
        ro_end[job.ro_id] = np.maximum(ro_end[job.ro_id], end)

    res = RiskResult(samples=n)
    unassigned_ros = {snap.jobs[j].ro_id for j in unassigned if j in snap.jobs}
    on_times, delays, p90s = [], [], []
    for ro, promise in snap.ro_promise.items():
        has_work = any(j.ro_id == ro for j in snap.jobs.values())
        if not has_work:
            continue
        ends = ro_end[ro]
        if ro in unassigned_ros:
            info = {"on_time_prob": 0.0, "expected_completion": None, "p90_completion": None,
                    "expected_delay": None, "note": "Has unscheduled work"}
            on_times.append(0.0)
        else:
            delay = np.maximum(0.0, ends - promise)
            info = {
                "on_time_prob": round(float(np.mean(ends <= promise + 0.5)), 3),
                "expected_completion": round(float(np.mean(ends)), 1),
                "p90_completion": round(float(np.percentile(ends, 90)), 1),
                "expected_delay": round(float(np.mean(delay)), 1),
                "p90_delay": round(float(np.percentile(delay, 90)), 1),
            }
            on_times.append(info["on_time_prob"])
            delays.append(info["expected_delay"])
            p90s.append(info["p90_delay"])
        res.ro[ro] = info
    res.mean_on_time = round(float(np.mean(on_times)), 3) if on_times else None
    res.expected_total_delay = round(float(np.sum(delays)), 1) if delays else 0.0
    res.p90_max_delay = round(float(np.max(p90s)), 1) if p90s else 0.0
    return res
