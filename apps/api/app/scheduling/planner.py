"""Candidate generation, deterministic metrics, server-computed diffs and explanations.

generate_candidates() runs, for each strategy, the fast heuristic and then
CP-SAT (hinted with the heuristic); the better *Guardian-valid* plan wins.
Candidates with identical assignments are de-duplicated, so fewer than three
may be returned. Solver output is never fabricated: the `engine` field says
whether a plan came from the heuristic, a time-limited CP-SAT run (feasible)
or a proven-optimal CP-SAT run.
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from . import cpsat, guardian, heuristic, risk
from .core import Assignment, Snapshot, fmt_min


@dataclass
class Candidate:
    strategy: str
    label: str
    engine: str
    assignments: dict[int, Assignment]
    unassigned: dict[int, str]
    metrics: dict = field(default_factory=dict)
    diff: list = field(default_factory=list)
    explanation: list = field(default_factory=list)
    violations: list = field(default_factory=list)
    solve_ms: dict = field(default_factory=dict)
    recommended: bool = False

    def signature(self):
        # candidates differing only in bay choice are not "genuinely distinct" for the manager
        return tuple(sorted((a.job_id, a.tech_id, a.start, a.end) for a in self.assignments.values())), \
            tuple(sorted(self.unassigned))


def ro_completion(snap: Snapshot, assignments: dict[int, Assignment]) -> dict[int, int]:
    out: dict[int, int] = dict(snap.ro_completed_end)
    for jid, a in assignments.items():
        r = snap.jobs[jid].ro_id
        out[r] = max(out.get(r, 0), a.end)
    return out


def idle_minutes(snap: Snapshot, assignments: dict[int, Assignment]) -> int:
    """Unused productive technician minutes between now and the plan's last finish (makespan)."""
    if not assignments:
        return 0
    horizon = max(a.end for a in assignments.values())
    total = 0
    for t in snap.techs.values():
        avail = sum(max(0, min(e, horizon) - max(s, snap.now)) for s, e in t.windows)
        busy = 0
        for a in assignments.values():
            if a.tech_id == t.id:
                busy += max(0, min(a.end, horizon) - max(a.start, snap.now))
        total += max(0, avail - busy)
    return total


def compute_diff(snap: Snapshot, before: dict[int, Assignment], after: dict[int, Assignment],
                 after_unassigned: dict[int, str]) -> list[dict]:
    rows = []
    for jid in sorted(set(before) | set(after) | set(after_unassigned)):
        job = snap.jobs.get(jid)
        if job is None:
            continue
        b, a = before.get(jid), after.get(jid)
        if b and a and b.key() == a.key():
            continue
        if b is None and a is None and jid not in after_unassigned:
            continue

        def desc(x: Optional[Assignment]):
            if x is None:
                return None
            return {"tech_id": x.tech_id, "tech": snap.techs[x.tech_id].name if x.tech_id in snap.techs else str(x.tech_id),
                    "bay_id": x.bay_id, "bay": snap.bays[x.bay_id].code if x.bay_id in snap.bays else str(x.bay_id),
                    "start": x.start, "end": x.end, "start_label": fmt_min(x.start), "end_label": fmt_min(x.end)}
        change = []
        if b and a:
            if b.tech_id != a.tech_id:
                change.append("technician")
            if b.bay_id != a.bay_id:
                change.append("bay")
            if b.start != a.start:
                change.append("earlier" if a.start < b.start else "later")
            if (b.end - b.start) != (a.end - a.start):
                change.append("duration")
        elif a and not b:
            change.append("newly scheduled")
        elif b and not a:
            change.append("unassigned")
        else:
            change.append("remains unassigned")
        rows.append({"job_id": jid, "job": job.code, "ro_id": job.ro_id, "ro": snap.ro_code.get(job.ro_id),
                     "before": desc(b), "after": desc(a), "change": change,
                     "unassigned_reason": after_unassigned.get(jid)})
    return rows


def compute_metrics(snap: Snapshot, assignments, unassigned, *, risk_samples=500,
                    part_reliability=None, not_arrived=None, received=None, baseline=None) -> dict:
    baseline = snap.published if baseline is None else baseline
    moved = 0
    tech_changes = 0
    for jid, a in assignments.items():
        b = baseline.get(jid)
        if b is not None and b.key() != a.key():
            moved += 1
            if b.tech_id != a.tech_id:
                tech_changes += 1
    comp_after = ro_completion(snap, assignments)
    base_valid = {k: v for k, v in baseline.items() if k in snap.jobs}
    comp_before = ro_completion(snap, base_valid)
    pickups = []
    late_total = 0
    late_max = 0
    on_time = 0
    with_promise = 0
    unassigned_ros = {snap.jobs[j].ro_id for j in unassigned if j in snap.jobs}
    for ro, promise in snap.ro_promise.items():
        if not any(j.ro_id == ro for j in snap.jobs.values()):
            continue
        with_promise += 1
        after_end = comp_after.get(ro)
        before_end = comp_before.get(ro)
        late = max(0, after_end - promise) if after_end is not None and ro not in unassigned_ros else None
        if late is not None:
            late_total += late
            late_max = max(late_max, late)
            if late == 0:
                on_time += 1
        if before_end != after_end or ro in unassigned_ros:
            pickups.append({"ro_id": ro, "ro": snap.ro_code.get(ro), "promised": promise,
                            "promised_label": fmt_min(promise),
                            "before": before_end, "before_label": fmt_min(before_end) if before_end else None,
                            "after": after_end if ro not in unassigned_ros else None,
                            "after_label": fmt_min(after_end) if after_end and ro not in unassigned_ros else "Unscheduled",
                            "waiting": snap.ro_waiting.get(ro, False)})
    sourcing = sum(snap.jobs[j].sourcing_cost_paise for j in assignments if j in snap.jobs)
    rk = risk.simulate(snap, assignments, unassigned, samples=risk_samples, part_reliability=part_reliability,
                       not_arrived=not_arrived, received=received)
    # the approval deadline is set ONLY by work this plan moves or newly places: an unchanged job (even one starting
    # soon) is already in the published schedule and does not make the proposal expire
    changed = [jid for jid, a in assignments.items() if jid not in snap.fixed and
               (baseline.get(jid) is None or baseline[jid].key() != a.key())]
    upcoming = [assignments[j].start for j in changed if assignments[j].start >= snap.now]
    vu = min(upcoming) if upcoming else None
    move_cost, imminent, staged_moved, repeat_moved = 0, 0, 0, 0
    for jid in changed:
        b = baseline.get(jid)
        if b is None:
            continue
        c = 1
        if jid in snap.staged:
            c += 3
            staged_moved += 1
        elif b.start - snap.now <= 30:
            c += 2      # work about to start: technician likely preparing; moving it is more disruptive
            imminent += 1
        job = snap.jobs.get(jid)
        if job and snap.ro_moves.get(job.ro_id, 0) > 0:
            c += 2      # this customer's work was already moved earlier today
            repeat_moved += 1
        move_cost += c
    waiting_late = 0
    for p in pickups:
        if p["waiting"] and p.get("after") is not None and p["after"] > p["promised"]:
            waiting_late += p["after"] - p["promised"]
    return {
        "unassigned_minutes": sum(snap.jobs[j].duration for j in unassigned if j in snap.jobs),
        "move_cost": move_cost, "imminent_moved": imminent, "staged_moved": staged_moved,
        "repeat_moved": repeat_moved, "waiting_late_minutes": waiting_late,
        "valid_until": vu,
        "valid_until_label": fmt_min(vu) if vu is not None else None,
        "jobs_moved": moved,
        "technician_changes": tech_changes,
        "jobs_scheduled": len(assignments),
        "jobs_unassigned": len(unassigned),
        "pickups_changed": pickups,
        "deterministic_late_minutes_total": late_total,
        "deterministic_late_minutes_max": late_max,
        "on_time_pickups": on_time,
        "pickups_with_promise": with_promise,
        "idle_technician_minutes": idle_minutes(snap, assignments),
        "added_sourcing_cost_paise": sourcing,
        "risk": {"samples": rk.samples, "mean_on_time_prob": rk.mean_on_time,
                 "expected_total_delay_min": rk.expected_total_delay, "p90_max_delay_min": rk.p90_max_delay,
                 "per_ro": {str(k): v for k, v in rk.ro.items()}, "assumptions": risk.ASSUMPTIONS,
                 "label": "Simulated estimate (Monte Carlo, seeded assumptions)"},
    }


def explain(snap: Snapshot, cand: Candidate) -> list[str]:
    lines = []
    m = cand.metrics
    intro = {
        "minimal_change": "Keeps every published assignment that is still valid and only re-slots work invalidated by new facts.",
        "protect_pickups": "Re-sequences flexible future work earliest-deadline-first, protecting waiting customers and promised pickups.",
        "max_throughput": "Fills freed capacity as early as possible to maximise completed work and reduce idle time.",
        "manual": "Manager-edited draft.",
    }
    lines.append(intro.get(cand.strategy, ""))
    for row in cand.diff:
        b, a = row["before"], row["after"]
        if a and b:
            parts = []
            if "technician" in row["change"]:
                parts.append(f"{b['tech']} → {a['tech']}")
            if "bay" in row["change"]:
                parts.append(f"bay {b['bay']} → {a['bay']}")
            if b["start"] != a["start"]:
                parts.append(f"{b['start_label']} → {a['start_label']}")
            reason = _reason_for(snap, row["job_id"])
            lines.append(f"{row['job']} ({row['ro']}): " + ", ".join(parts) + (f" — {reason}" if reason else ""))
        elif a and not b:
            lines.append(f"{row['job']} ({row['ro']}): scheduled {a['tech']} / bay {a['bay']} {a['start_label']}–{a['end_label']}")
        else:
            lines.append(f"{row['job']} ({row['ro']}): left unassigned — {row['unassigned_reason']}")
    if m:
        lines.append(f"{m['jobs_moved']} job(s) moved, {m['technician_changes']} technician change(s), "
                     f"{m['on_time_pickups']}/{m['pickups_with_promise']} pickups on time (deterministic), "
                     f"{m['idle_technician_minutes']} idle technician minutes remaining.")
    return [x for x in lines if x]


def _reason_for(snap: Snapshot, jid: int) -> str:
    job = snap.jobs[jid]
    if job.parts_ready is not None and job.parts_ready > snap.now:
        return f"parts expected {fmt_min(job.parts_ready)}"
    if job.vehicle_ready > snap.now:
        return f"vehicle available {fmt_min(job.vehicle_ready)}"
    return ""


def generate_candidates(snap: Snapshot, *, use_cpsat: bool = True, time_limit: float = 1.5,
                        risk_samples: int = 500, part_reliability=None, not_arrived=None, received=None,
                        strategies=heuristic.STRATEGIES, deterministic: bool = False) -> list[Candidate]:
    out: list[Candidate] = []
    seen = set()
    for strat in strategies:
        t0 = time.perf_counter()
        h = heuristic.solve(snap, strat)
        h_ms = (time.perf_counter() - t0) * 1000
        best_a, best_u, engine = h.assignments, h.unassigned, "heuristic"
        h_viol = guardian.validate(snap, h.assignments, h.unassigned)
        best_obj = cpsat.objective_value(snap, strat, h.assignments, h.unassigned) if not h_viol else None
        timings = {"heuristic_ms": round(h_ms, 1)}
        if use_cpsat:
            r = cpsat.solve(snap, strat, hint=h.assignments, time_limit=time_limit, deterministic=deterministic)
            timings["cpsat_ms"] = round(r.seconds * 1000, 1)
            timings["cpsat_status"] = r.status
            if r.status in ("OPTIMAL", "FEASIBLE"):
                cv = guardian.validate(snap, r.assignments, r.unassigned)
                cobj = cpsat.objective_value(snap, strat, r.assignments, r.unassigned)
                if not cv and (best_obj is None or cobj < best_obj or
                               (cobj == best_obj and r.status == "OPTIMAL")):
                    best_a, best_u = r.assignments, r.unassigned
                    best_obj = cobj
                    engine = "cp-sat optimal" if r.status == "OPTIMAL" else "cp-sat feasible (time limit)"
        viol = guardian.validate(snap, best_a, best_u)
        if viol:
            # never surface an invalid candidate; record why
            continue
        cand = Candidate(strat, heuristic.STRATEGY_LABEL[strat], engine, best_a, best_u, solve_ms=timings)
        sig = cand.signature()
        if sig in seen:
            continue
        seen.add(sig)
        cand.metrics = compute_metrics(snap, best_a, best_u, risk_samples=risk_samples,
                                       part_reliability=part_reliability, not_arrived=not_arrived, received=received)
        cand.metrics["objective"] = best_obj
        cand.diff = compute_diff(snap, snap.published, best_a, best_u)
        cand.explanation = explain(snap, cand)
        out.append(cand)
    if out:
        best = min(out, key=rank_key)
        best.recommended = True
    return out


def rank_key(c: "Candidate"):
    """Final selection among VALID candidates (label only; a manager always approves).

    1. fewest services left without a slot
    2. fewest weighted late minutes: every minute past a promise counts once, and again if that customer is
       waiting on site (an onsite wait is worse than a drop-off finishing late)
    3. higher simulated on-time probability, in 5-point bands (so noise never outranks real differences)
    4. least disruption: move_cost (1 per moved job, +2 if it was due within 30 min, +3 if its technician had
       already staged it, +2 if this customer was already moved today)
    """
    m = c.metrics
    prob = m["risk"]["mean_on_time_prob"] or 0
    return (m["jobs_unassigned"], m["deterministic_late_minutes_total"] + m.get("waiting_late_minutes", 0),
            -round(prob * 20), m.get("move_cost", m["jobs_moved"]), m["jobs_moved"])


def keep_current_order(snap: Snapshot) -> tuple[dict[int, Assignment], dict[int, str]]:
    """The 'do nothing' baseline under the SAME facts: every job keeps its technician, bay and order, and only
    slides later when facts force it (parts, arrival, overruns). Used to show what recovery actually gains."""
    from .heuristic import Occupancy, earliest_slot
    occ = Occupancy()
    placed: dict[int, Assignment] = {}
    un: dict[int, str] = {}
    for jid, a in snap.fixed.items():
        if jid in snap.jobs:
            placed[jid] = a
            occ.add(a, snap.jobs[jid].ro_id)
    order = sorted((a for jid, a in snap.published.items() if jid in snap.jobs and jid not in snap.fixed),
                   key=lambda a: (a.start, a.job_id))
    for a in order:
        job = snap.jobs[a.job_id]
        if job.parts_ready is None:
            un[a.job_id] = "Waiting for part: no confirmed ETA"
            continue
        lb = max(a.start, snap.now, job.vehicle_ready, job.parts_ready)
        if job.dep_job_id is not None and job.dep_job_id in placed:
            lb = max(lb, placed[job.dep_job_id].end)
        if a.tech_id not in snap.techs or a.bay_id not in snap.bays:
            un[a.job_id] = "Its technician or bay is no longer available"
            continue
        st = earliest_slot(snap, job, a.tech_id, a.bay_id, lb, occ)
        if st is None:
            un[a.job_id] = "Does not fit before close with the current order"
            continue
        na = Assignment(a.job_id, a.tech_id, a.bay_id, st, st + job.duration)
        placed[a.job_id] = na
        occ.add(na, job.ro_id)
    for jid in snap.jobs:
        if jid not in placed and jid not in un:
            un[jid] = "Not in the current schedule"
    return placed, un


def compare_with_current_order(snap: Snapshot, cand_metrics: dict, risk_samples: int = 200) -> dict:
    a, u = keep_current_order(snap)
    m = compute_metrics(snap, a, u, risk_samples=risk_samples)
    keys = ("on_time_pickups", "pickups_with_promise", "deterministic_late_minutes_max",
            "deterministic_late_minutes_total", "jobs_unassigned", "jobs_moved", "added_sourcing_cost_paise",
            "waiting_late_minutes")
    return {"keep_order": {k: m.get(k) for k in keys}, "recovery": {k: cand_metrics.get(k) for k in keys}}


def impact_of_facts(snap: Snapshot) -> dict:
    """Evaluate the current published plan against current facts.

    Returns violations (work that is now infeasible), predicted lateness and
    reclaimable capacity so the caller can decide whether recovery is needed.
    """
    pub = {k: v for k, v in snap.published.items() if k in snap.jobs}
    # active work replaces its published slot with the actual fixed interval
    for k, v in snap.fixed.items():
        if k in snap.jobs:
            pub[k] = v
    missing = {j: "not in published plan" for j in snap.jobs if j not in pub}
    viol = guardian.validate(snap, pub, missing, mode="published")
    hard = [x for x in viol if x.rule not in ("NO_DISAPPEARING_WORK",)]
    # downstream propagation: push jobs later where predecessors (tech/bay/vehicle) overrun
    shifted = propagate(snap, pub)
    late_changes = []
    comp_pub = ro_completion(snap, pub)
    comp_prop = ro_completion(snap, shifted)
    for ro, promise in snap.ro_promise.items():
        if ro in comp_prop and comp_prop[ro] > promise and comp_prop[ro] != comp_pub.get(ro):
            late_changes.append({"ro_id": ro, "ro": snap.ro_code.get(ro), "promised_label": fmt_min(promise),
                                 "predicted_label": fmt_min(comp_prop[ro]), "delay": comp_prop[ro] - promise})
    affected = sorted({x.job_id for x in hard if x.job_id} |
                      {j for j in shifted if shifted[j].start != pub.get(j, shifted[j]).start})
    return {
        "violations": [x.to_dict() for x in hard],
        "unplanned_jobs": sorted(missing),
        "affected_jobs": affected,
        "predicted_late": late_changes,
        "idle_minutes": idle_minutes(snap, pub),
    }


def propagate(snap: Snapshot, plan: dict[int, Assignment]) -> dict[int, Assignment]:
    """Deterministic 'static' propagation: keep order/resources, push starts later when blocked."""
    out = {}
    tech_free = defaultdict(int)
    bay_free = defaultdict(int)
    ro_free = defaultdict(int)
    for a in sorted(plan.values(), key=lambda x: (x.start, x.job_id)):
        job = snap.jobs.get(a.job_id)
        if job is None:
            continue
        d = a.end - a.start
        if a.job_id in snap.fixed:
            s = a.start
            d = a.end - a.start
        else:
            s = max(a.start, tech_free[a.tech_id], bay_free[a.bay_id], ro_free[job.ro_id], snap.now,
                    job.vehicle_ready, job.parts_ready if job.parts_ready is not None else a.start)
            if job.dep_job_id in out:
                s = max(s, out[job.dep_job_id].end)
        na = Assignment(a.job_id, a.tech_id, a.bay_id, s, s + d, a.locked)
        out[a.job_id] = na
        tech_free[a.tech_id] = na.end
        bay_free[a.bay_id] = na.end
        ro_free[job.ro_id] = na.end
    return out
