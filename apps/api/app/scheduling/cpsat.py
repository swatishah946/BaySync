"""OR-Tools CP-SAT model for schedule recovery / initial allocation.

Variables (integer minutes):
  for every plannable, non-fixed job j and every eligible combination
  x = (technician t, bay b, technician window w, bay window v):
      presence p_x (bool), start s_x in [lo_x, hi_x - d_j], optional interval I_x.
  U_j  (bool) job explicitly left unassigned (high penalty, reason reported)
  sum_x p_x + U_j == 1
Constraints:
  NoOverlap over intervals of each technician, each bay and each vehicle/RO
  (fixed active/locked work enters as fixed intervals);
  precedence S_j >= E_dep (both present) and p_j => dep present (or dep completed);
  lower bound per combination = max(now, vehicle availability, parts ETA).
Objective (integer, minimise) — weights per strategy, all in "penalty points":
  W_late * sum_r late_r  (+ extra weight for waiting customers)
  W_move * moved_j + W_tech * tech_changed_j
  W_end  * sum_j E_j     (throughput pressure, earlier completion)
  W_unassigned * U_j
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from ortools.sat.python import cp_model

from .heuristic import eligible_bays, eligible_techs
from .core import Assignment, Snapshot

WEIGHTS = {
    # penalty points: late per minute, waiting-customer late multiplier, moved job, technician change,
    # completion time per minute (throughput pressure), unassigned job
    "minimal_change": dict(late=30, wait_mult=2, move=400, tech=600, end=0, unassigned=1000000),
    "protect_pickups": dict(late=500, wait_mult=3, move=120, tech=200, end=1, unassigned=1000000),
    "max_throughput": dict(late=50, wait_mult=1, move=20, tech=40, end=10, unassigned=1000000),
}


@dataclass
class CpResult:
    assignments: dict[int, Assignment]
    unassigned: dict[int, str]
    status: str            # OPTIMAL | FEASIBLE | INFEASIBLE | UNKNOWN
    objective: Optional[float]
    seconds: float


def objective_value(snap: Snapshot, strategy: str, assignments: dict[int, Assignment],
                    unassigned: dict[int, str]) -> int:
    """Evaluate the same objective on any plan (used to compare heuristic vs solver)."""
    w = WEIGHTS[strategy]
    total = 0
    ro_end: dict[int, int] = defaultdict(int)
    for jid, a in assignments.items():
        job = snap.jobs[jid]
        ro_end[job.ro_id] = max(ro_end[job.ro_id], a.end)
        if jid in snap.fixed or jid in snap.locked:
            continue
        total += w["end"] * a.end
        p = snap.published.get(jid)
        if p is not None:
            if p.tech_id != a.tech_id:
                total += w["tech"]
            if (p.tech_id, p.bay_id, p.start) != (a.tech_id, a.bay_id, a.start):
                total += w["move"]
    for r, e in ro_end.items():
        if r in snap.ro_promise:
            late = max(0, max(e, snap.ro_completed_end.get(r, 0)) - snap.ro_promise[r])
            total += late * w["late"] * (w["wait_mult"] if snap.ro_waiting.get(r) else 1)
    total += w["unassigned"] * len(unassigned)
    return total


def solve(snap: Snapshot, strategy: str, hint: Optional[dict[int, Assignment]] = None,
          time_limit: float = 2.0, workers: int = 4, deterministic: bool = False) -> CpResult:
    t0 = time.perf_counter()
    w = WEIGHTS[strategy]
    m = cp_model.CpModel()
    horizon = snap.day_end + 1

    fixed = {**{k: v for k, v in snap.locked.items() if k in snap.jobs},
             **{k: v for k, v in snap.fixed.items() if k in snap.jobs}}
    var_jobs = [j for j in sorted(snap.jobs.values(), key=lambda j: j.id) if j.id not in fixed]

    tech_iv = defaultdict(list)
    bay_iv = defaultdict(list)
    ro_iv = defaultdict(list)
    for jid, a in fixed.items():
        job = snap.jobs[jid]
        iv = m.NewIntervalVar(a.start, a.end - a.start, a.end, f"fix_{jid}")
        tech_iv[a.tech_id].append(iv)
        bay_iv[a.bay_id].append(iv)
        ro_iv[job.ro_id].append(iv)

    combos: dict[int, list] = {}
    S, E, U = {}, {}, {}
    unassigned_reason: dict[int, str] = {}
    for job in var_jobs:
        d = job.duration
        S[job.id] = m.NewIntVar(0, horizon, f"S_{job.id}")
        E[job.id] = m.NewIntVar(0, horizon + d, f"E_{job.id}")
        m.Add(E[job.id] == S[job.id] + d)
        U[job.id] = m.NewBoolVar(f"U_{job.id}")
        lst = []
        if job.parts_ready is not None:
            lb = max(snap.earliest_start(job), job.vehicle_ready, job.parts_ready)
            if job.dep_job_id is not None and job.dep_job_id in fixed:
                lb = max(lb, fixed[job.dep_job_id].end)
            for t in eligible_techs(snap, job):
                for b in eligible_bays(snap, job):
                    for tw in snap.techs[t].windows:
                        for bw in snap.bays[b].windows:
                            lo, hi = max(tw[0], bw[0], lb), min(tw[1], bw[1])
                            if hi - lo < d:
                                continue
                            p = m.NewBoolVar(f"p_{job.id}_{t}_{b}_{tw[0]}_{bw[0]}")
                            s = m.NewIntVar(lo, hi - d, f"s_{job.id}_{t}_{b}_{tw[0]}_{bw[0]}")
                            iv = m.NewOptionalIntervalVar(s, d, s + d, p, f"i_{job.id}_{t}_{b}_{tw[0]}")
                            m.Add(S[job.id] == s).OnlyEnforceIf(p)
                            tech_iv[t].append(iv)
                            bay_iv[b].append(iv)
                            ro_iv[job.ro_id].append(iv)
                            lst.append((p, s, t, b, lo, hi - d))
        combos[job.id] = lst
        if not lst:
            m.Add(U[job.id] == 1)
            unassigned_reason[job.id] = ("Waiting for part: no confirmed source or ETA" if job.parts_ready is None
                                         else "No qualified technician/bay window can fit this job today")
        m.AddExactlyOne([c[0] for c in lst] + [U[job.id]])

    for ivs in list(tech_iv.values()) + list(bay_iv.values()) + list(ro_iv.values()):
        if len(ivs) > 1:
            m.AddNoOverlap(ivs)

    # precedence
    for job in var_jobs:
        dep = job.dep_job_id
        if dep is None or dep in snap.completed_end or dep in fixed:
            continue
        if dep in U:
            m.Add(S[job.id] >= E[dep]).OnlyEnforceIf(U[job.id].Not())
            m.AddImplication(U[dep], U[job.id])
        else:
            m.Add(U[job.id] == 1)
            unassigned_reason.setdefault(job.id, "Prerequisite job is not schedulable")

    # objective
    terms = []
    ro_jobs = defaultdict(list)
    for job in var_jobs:
        ro_jobs[job.ro_id].append(job)
        terms.append(w["unassigned"] * U[job.id])
        if w["end"]:
            terms.append(w["end"] * E[job.id])
        p = snap.published.get(job.id)
        if p is not None:
            same_tech = [c[0] for c in combos[job.id] if c[2] == p.tech_id]
            same_spot = []
            for (pp, s, t, b, _lo, _hi) in combos[job.id]:
                if t == p.tech_id and b == p.bay_id:
                    z = m.NewBoolVar(f"same_{job.id}_{t}_{b}_{len(same_spot)}")
                    m.AddImplication(z, pp)
                    m.Add(s == p.start).OnlyEnforceIf(z)
                    same_spot.append(z)
            moved = m.NewBoolVar(f"moved_{job.id}")
            m.Add(sum(same_spot) + moved >= 1) if same_spot else m.Add(moved == 1)
            techchg = m.NewBoolVar(f"techchg_{job.id}")
            m.Add(sum(same_tech) + techchg >= 1) if same_tech else m.Add(techchg == 1)
            terms += [w["move"] * moved, w["tech"] * techchg]
    for ro, jobs in ro_jobs.items():
        if ro not in snap.ro_promise:
            continue
        promise = snap.ro_promise[ro]
        late = m.NewIntVar(0, horizon * 2, f"late_{ro}")
        base_end = max([snap.ro_completed_end.get(ro, 0)] +
                       [fixed[j].end for j in fixed if snap.jobs[j].ro_id == ro])
        m.Add(late >= base_end - promise)
        for job in jobs:
            m.Add(late >= E[job.id] - promise).OnlyEnforceIf(U[job.id].Not())
        mult = w["wait_mult"] if snap.ro_waiting.get(ro) else 1
        terms.append(w["late"] * mult * late)
    m.Minimize(sum(terms))

    if hint:
        for job in var_jobs:
            h = hint.get(job.id)
            matched = False
            for (p, s, t, b, lo, hi) in combos[job.id]:
                if h is not None and not matched and h.tech_id == t and h.bay_id == b and lo <= h.start <= hi:
                    m.AddHint(p, 1)
                    m.AddHint(s, h.start)
                    matched = True
                else:
                    m.AddHint(p, 0)
            m.AddHint(U[job.id], 0 if matched else 1)

    solver = cp_model.CpSolver()
    if deterministic:
        # reproducible runs (impact simulation): single worker + deterministic work budget instead of wall-clock
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = time_limit
        solver.parameters.max_time_in_seconds = 30
    else:
        solver.parameters.max_time_in_seconds = time_limit
        solver.parameters.num_workers = workers
    solver.parameters.random_seed = 7
    st = solver.Solve(m)
    status = solver.StatusName(st)
    secs = time.perf_counter() - t0
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return CpResult({}, {}, status, None, secs)

    out: dict[int, Assignment] = dict(fixed)
    un: dict[int, str] = {}
    for job in var_jobs:
        if solver.Value(U[job.id]):
            un[job.id] = unassigned_reason.get(job.id, "No feasible slot today without violating hard constraints")
            continue
        for (p, s, t, b, _lo, _hi) in combos[job.id]:
            if solver.Value(p):
                st_ = solver.Value(s)
                out[job.id] = Assignment(job.id, t, b, st_, st_ + job.duration)
                break
    return CpResult(out, un, status, solver.ObjectiveValue(), secs)
