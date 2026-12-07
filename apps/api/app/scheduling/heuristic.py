"""Fast deterministic repair heuristics (list scheduling with strategy-specific ordering).

Moves supported implicitly: shift (later/earlier start), reassign (other
technician/bay), insert/gap-fill (earliest feasible gap), move-after-ETA
(lower bound includes parts ETA), and preservation of unaffected
assignments (minimal-change keeps every still-valid published assignment).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Optional

from .core import Assignment, JobSpec, Snapshot, inside_any, overlaps

STRATEGIES = ("minimal_change", "protect_pickups", "max_throughput")
STRATEGY_LABEL = {
    "minimal_change": "Minimal Change",
    "protect_pickups": "Protect Waiters/Pickups",
    "max_throughput": "Max Throughput",
}


class Occupancy:
    def __init__(self):
        self.tech: dict[int, list[tuple[int, int]]] = defaultdict(list)
        self.bay: dict[int, list[tuple[int, int]]] = defaultdict(list)
        self.ro: dict[int, list[tuple[int, int]]] = defaultdict(list)

    def add(self, a: Assignment, ro_id: int):
        self.tech[a.tech_id].append((a.start, a.end))
        self.bay[a.bay_id].append((a.start, a.end))
        self.ro[ro_id].append((a.start, a.end))

    def free(self, tech: int, bay: int, ro: int, iv) -> bool:
        return not any(overlaps(iv, x) for x in self.tech[tech]) and \
            not any(overlaps(iv, x) for x in self.bay[bay]) and \
            not any(overlaps(iv, x) for x in self.ro[ro])

    def boundaries(self, tech: int, bay: int, ro: int) -> list[int]:
        pts = []
        for lst in (self.tech[tech], self.bay[bay], self.ro[ro]):
            pts.extend(e for _, e in lst)
        return pts


def eligible_techs(snap: Snapshot, job: JobSpec) -> list[int]:
    out = []
    for t in sorted(snap.techs.values(), key=lambda t: t.id):
        if t.skills.get(job.skill, 0) < job.min_prof:
            continue
        if job.cert and job.cert not in t.certs:
            continue
        if job.pinned_tech is not None and t.id != job.pinned_tech:
            continue
        out.append(t.id)
    return out


def eligible_bays(snap: Snapshot, job: JobSpec) -> list[int]:
    return [b.id for b in sorted(snap.bays.values(), key=lambda b: b.id) if job.bay_cap in b.caps]


def lower_bound(snap: Snapshot, job: JobSpec, placed: dict[int, Assignment]) -> Optional[int]:
    if job.parts_ready is None:
        return None
    lb = max(snap.earliest_start(job), job.vehicle_ready, job.parts_ready)
    if job.dep_job_id is not None:
        d = job.dep_job_id
        if d in snap.completed_end:
            pass
        elif d in placed:
            lb = max(lb, placed[d].end)
        else:
            return None
    return lb


def earliest_slot(snap: Snapshot, job: JobSpec, tech_id: int, bay_id: int, lb: int, occ: Occupancy,
                  duration: Optional[int] = None) -> Optional[int]:
    d = duration or job.duration
    tech, bay = snap.techs[tech_id], snap.bays[bay_id]
    cands = {lb}
    cands.update(w[0] for w in tech.windows)
    cands.update(w[0] for w in bay.windows)
    cands.update(occ.boundaries(tech_id, bay_id, job.ro_id))
    for s in sorted(c for c in cands if c >= lb):
        iv = (s, s + d)
        if inside_any(iv, tech.windows) and inside_any(iv, bay.windows) and occ.free(tech_id, bay_id, job.ro_id, iv):
            return s
    return None


def projected_ro_end(snap: Snapshot, placed: dict[int, Assignment], ro_id: int, extra_end: int = 0) -> int:
    end = max([snap.ro_completed_end.get(ro_id, 0), extra_end] +
              [a.end for jid, a in placed.items() if snap.jobs.get(jid) and snap.jobs[jid].ro_id == ro_id])
    return end


@dataclass
class HeuristicResult:
    assignments: dict[int, Assignment]
    unassigned: dict[int, str]


def _place_one(snap: Snapshot, job: JobSpec, placed: dict[int, Assignment], occ: Occupancy,
               cost: Callable[[int, int, int], float]) -> tuple[Optional[Assignment], str]:
    lb = lower_bound(snap, job, placed)
    if lb is None:
        if job.parts_ready is None:
            return None, f"Waiting for part: no confirmed source or ETA{(' — ' + job.parts_note) if job.parts_note else ''}"
        return None, "Prerequisite job is not scheduled"
    techs = eligible_techs(snap, job)
    if not techs:
        return None, f"No available technician qualified for '{job.skill}' (level {job.min_prof}" \
                     f"{', cert ' + job.cert if job.cert else ''})"
    bays = eligible_bays(snap, job)
    if not bays:
        return None, f"No bay with capability '{job.bay_cap}'"
    best = None
    for t in techs:
        for b in bays:
            s = earliest_slot(snap, job, t, b, lb, occ)
            if s is None:
                continue
            c = cost(t, b, s)
            key = (c, s, t, b)
            if best is None or key < best[0]:
                best = (key, Assignment(job.id, t, b, s, s + job.duration))
    if best is None:
        return None, "No feasible technician/bay slot before end of shift"
    return best[1], ""


def solve(snap: Snapshot, strategy: str, base: Optional[dict[int, Assignment]] = None) -> HeuristicResult:
    """Build a full plan. `base` = assignments to repair (defaults to published)."""
    from . import guardian

    base = dict(snap.published if base is None else base)
    placed: dict[int, Assignment] = {}
    unassigned: dict[int, str] = {}
    occ = Occupancy()

    # fixed work first (active, locked)
    for src in (snap.fixed, snap.locked):
        for jid, a in src.items():
            if jid in snap.jobs and jid not in placed:
                placed[jid] = a
                occ.add(a, snap.jobs[jid].ro_id)

    remaining = [j for j in snap.jobs.values() if j.id not in placed]

    if strategy == "minimal_change":
        # keep each published assignment that is still valid given current facts, in start order
        kept_order = sorted((base[j.id] for j in remaining if j.id in base), key=lambda a: (a.start, a.job_id))
        for a in kept_order:
            job = snap.jobs[a.job_id]
            if a.end - a.start != job.duration:
                a = Assignment(a.job_id, a.tech_id, a.bay_id, a.start, a.start + job.duration)
            trial = dict(placed)
            trial[a.job_id] = a
            sub = {k: trial[k] for k in trial}
            viol = [x for x in guardian.validate(snap, sub, {j: "x" for j in snap.jobs if j not in sub})
                    if x.job_id == a.job_id]
            if not viol and occ.free(a.tech_id, a.bay_id, job.ro_id, (a.start, a.end)):
                placed[a.job_id] = a
                occ.add(a, job.ro_id)
        todo = [j for j in remaining if j.id not in placed]
        todo.sort(key=lambda j: (base[j.id].start if j.id in base else 10**6, -j.priority, j.id))

        def cost_fn(job):
            prev = base.get(job.id)
            def c(t, b, s):
                pen = 0.0
                if prev is not None:
                    pen += abs(s - prev.start) + (30 if t != prev.tech_id else 0) + (5 if b != prev.bay_id else 0)
                else:
                    pen += s - snap.now
                return pen
            return c
    elif strategy == "protect_pickups":
        todo = list(remaining)

        def slack(j: JobSpec):
            promise = snap.ro_promise.get(j.ro_id, snap.day_end + 600)
            lb = max(snap.earliest_start(j), j.vehicle_ready, j.parts_ready if j.parts_ready is not None else 10**6)
            return promise - lb - j.duration
        todo.sort(key=lambda j: (0 if j.waiting else 1, slack(j), -j.priority, j.id))

        def cost_fn(job):
            prev = base.get(job.id)
            promise = snap.ro_promise.get(job.ro_id)
            def c(t, b, s):
                end = s + job.duration
                ro_end = projected_ro_end(snap, placed, job.ro_id, end)
                late = max(0, ro_end - promise) if promise is not None else 0
                w = 3 if job.waiting else 1
                change = 0 if prev is None else (2 if t != prev.tech_id else 0) + (1 if s != prev.start else 0)
                return late * 10 * w + end * 0.1 + change
            return c
    elif strategy == "max_throughput":
        todo = list(remaining)

        def lbk(j: JobSpec):
            return max(snap.earliest_start(j), j.vehicle_ready, j.parts_ready if j.parts_ready is not None else 10**6)
        todo.sort(key=lambda j: (lbk(j), j.duration, -j.priority, j.id))

        def cost_fn(job):
            def c(t, b, s):
                return s + job.duration
            return c
    else:
        raise ValueError(strategy)

    # dependency-aware placement: retry jobs whose prerequisite is placed later in the order
    pending = list(todo)
    progress = True
    while pending and progress:
        progress = False
        nxt = []
        for job in pending:
            if job.dep_job_id is not None and job.dep_job_id in snap.jobs and job.dep_job_id not in placed \
                    and any(p.id == job.dep_job_id for p in pending if p.id != job.id) \
                    and job.dep_job_id not in unassigned:
                nxt.append(job)
                continue
            a, reason = _place_one(snap, job, placed, occ, cost_fn(job))
            if a is None:
                unassigned[job.id] = reason
            else:
                placed[job.id] = a
                occ.add(a, job.ro_id)
            progress = True
        pending = nxt
    for job in pending:
        unassigned[job.id] = "Prerequisite job could not be scheduled"
    return HeuristicResult(placed, unassigned)
