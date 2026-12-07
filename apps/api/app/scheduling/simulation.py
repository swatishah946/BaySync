"""Impact simulation: static scheduling vs recovery-enabled scheduling on IDENTICAL inputs.

Horizon: one workshop day, 09:00 AM – 06:00 PM, minute resolution.
Identical for both policies: seeded workload (demo_data), disruption script, resource availability and
sampled actual durations (LogNormal sigma 0.15, seed fixed) with two scripted deviations (one overrun,
one early finish).

Execution rules (both policies): a technician starts the next job in *their* plan queue (ordered by
planned start) only when idle, available (not on break/absent, inside shift), the planned start has
been reached, the vehicle has arrived, parts are physically present, the prerequisite is done and the
planned bay is free. Jobs that run into a break are worked through (applied equally to both policies).

Static policy: the initial plan never changes. New work (walk-in, unassigned queue) is appended FIFO to
the qualified technician whose queue ends earliest; blocked work waits for its original assignment;
an absent technician's queue waits for their return; nothing is resequenced.

Recovery policy: at every disruption fact (and on overrun / early-finish detection) the real planner
(heuristic + CP-SAT + Guardian) generates candidates from the facts known at that moment; a scripted
approval policy publishes the candidate the system labels "recommended" (in the live product a manager
approves). The planner only knows estimates, never the sampled actual durations.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from .. import demo_data as D
from . import guardian, planner
from .core import Assignment, BaySpec, JobSpec, Snapshot, TechSpec, fmt_min, subtract

H = D.H
DAY_END = D.DAY_END

SCRIPT = [
    {"t": H(9, 50), "kind": "parts_delay", "job": "J-90", "eta": H(10, 45),
     "label": "Parts counter: Tucson brake pads delayed to 10:45 AM"},
    {"t": H(10, 30), "kind": "walk_in", "label": "Urgent walk-in: brake inspection, customer waiting",
     "ro": dict(number="RO-WALK", customer="neha", vehicle="tucson", slot=H(10, 30), arrived=H(10, 30),
                promise=H(12), waiting=True, concerns="Pulling to one side",
                jobs=[dict(code="J-W1", service="BRK-INS", priority=5)])},
    {"t": H(11, 45), "kind": "no_show", "ro": "RO-1047", "label": "No-show confirmed: RO-1047 (11:30 AM slot)"},
    {"t": H(12), "kind": "absence", "tech": "tom", "until": H(15), "label": "Tom: emergency absence 12:00–03:00 PM"},
]
ACTUAL_OVERRIDES = {"J-93": +30, "J-103": -15}   # scripted overrun / early finish (minutes vs estimate)


@dataclass
class JobState:
    code: str
    ro: str
    spec: dict
    est: int
    actual: int
    status: str = "pending"          # pending | active | paused | done | removed
    start: int | None = None
    end: int | None = None
    worked: int = 0
    tech: int | None = None
    bay: int | None = None
    segments: list = field(default_factory=list)


def _services():
    return {s["code"]: s for s in D.SERVICES}


def _tech_index():
    return {t["key"]: i for i, t in enumerate(D.TECHNICIANS, start=1)}


def _bay_index():
    return {b["code"]: i for i, b in enumerate(D.BAYS, start=1)}


class World:
    def __init__(self, seed: int):
        self.svc = _services()
        self.tid = _tech_index()
        self.bid = _bay_index()
        self.ros = {r["number"]: dict(r) for r in D.REPAIR_ORDERS}
        self.jobs: dict[str, JobState] = {}
        rng = np.random.default_rng(seed)
        for r in D.REPAIR_ORDERS:
            for j in r["jobs"]:
                self._add_job(r, j, rng)
        self.walk_rng = rng
        self.absences: dict[int, list[tuple[int, int]]] = defaultdict(list)
        self.parts_eta = {code: max(eta for (_s, eta, _sup) in st.values()) for code, st in D.JOB_PART_STATE.items()}
        self.parts_actual = dict(self.parts_eta)
        self.no_show: set[str] = set()

    def _add_job(self, r, j, rng):
        s = self.svc[j["service"]]
        est = j.get("minutes", s["minutes"])
        actual = max(5, int(round(est * float(rng.lognormal(0, 0.15)))))
        if j["code"] in ACTUAL_OVERRIDES:
            actual = max(5, est + ACTUAL_OVERRIDES[j["code"]])
        self.jobs[j["code"]] = JobState(j["code"], r["number"], {**j, **s}, est, actual)

    def vehicle_arrival(self, ro):
        r = self.ros[ro]
        if ro in self.no_show:
            return None
        return r["arrived"] if r["arrived"] is not None else r["slot"]

    def windows(self, tidx):
        t = D.TECHNICIANS[tidx - 1]
        w = subtract([t["shift"]], t["brk"])
        for a in self.absences[tidx]:
            w = subtract(w, a)
        return w

    def available(self, tidx, minute):
        return any(s <= minute < e for s, e in self.windows(tidx))


def _snapshot(world: World, now: int, plan: dict[str, Assignment], known_parts: dict[str, int]) -> tuple[Snapshot, dict]:
    codes = sorted(world.jobs)
    jid = {c: i for i, c in enumerate(codes, start=1)}
    ro_ids = {r: i for i, r in enumerate(sorted(world.ros), start=1)}
    techs = {}
    for t in D.TECHNICIANS:
        i = world.tid[t["key"]]
        techs[i] = TechSpec(i, t["name"].split()[0], dict(t["skills"]), set(t["certs"]), world.windows(i), t["shift"])
    bays = {i: BaySpec(i, b["code"], set(b["caps"]), [(D.DAY_START, D.DAY_END)]) for b, i in
            ((b, world.bid[b["code"]]) for b in D.BAYS)}
    jobs, fixed, completed_end, ro_done = {}, {}, {}, defaultdict(int)
    for c in codes:
        js = world.jobs[c]
        if js.status == "removed":
            continue
        if js.status == "done":
            completed_end[jid[c]] = js.end
            ro_done[ro_ids[js.ro]] = max(ro_done[ro_ids[js.ro]], js.end)
            continue
        arr = world.vehicle_arrival(js.ro)
        vready = arr if arr is not None and arr <= now else max(now, arr or now)
        if js.status == "active":
            elapsed = now - js.start
            remaining_est = js.est - js.worked - elapsed
            if remaining_est <= 0:
                remaining_est = 15  # overrun detected: system estimate
            dur = (now - js.start) + remaining_est
            fixed[jid[c]] = Assignment(jid[c], js.tech, js.bay, js.start, now + remaining_est)
        else:
            dur = max(5, js.est - js.worked)
        pr = known_parts.get(c, 0)
        jobs[jid[c]] = JobSpec(jid[c], c, ro_ids[js.ro], js.spec["name"], js.spec["skill"], js.spec["min_prof"],
                               js.spec["cert"], js.spec["bay"], dur, js.spec.get("priority", 3),
                               vehicle_ready=vready, parts_ready=pr,
                               dep_job_id=jid.get(js.spec.get("depends_on")) if js.spec.get("depends_on") else None,
                               waiting=world.ros[js.ro].get("waiting", False),
                               interruptible=js.spec["skill"] in ("oil", "tyres", "ac"),
                               pinned_tech=js.tech if js.status == "paused" and js.spec["skill"] not in ("oil", "tyres", "ac") else None)
    pub = {}
    for c, a in plan.items():
        if c in jid and jid[c] in jobs and jid[c] not in fixed:
            pub[jid[c]] = Assignment(jid[c], a.tech_id, a.bay_id, a.start, a.end)
    snap = Snapshot(date="sim", now=now, day_start=D.DAY_START, day_end=DAY_END, techs=techs, bays=bays, jobs=jobs,
                    published=pub, fixed=fixed, completed_end=completed_end,
                    ro_promise={ro_ids[r]: world.ros[r]["promise"] for r in world.ros if r not in world.no_show},
                    ro_code={v: k for k, v in ro_ids.items()},
                    ro_waiting={ro_ids[r]: world.ros[r].get("waiting", False) for r in world.ros},
                    ro_completed_end=dict(ro_done))
    return snap, {v: k for k, v in jid.items()}


def _initial_plan(world: World) -> dict[str, Assignment]:
    out = {}
    for code, (tk, bc, s, e) in D.INITIAL_SCHEDULE.items():
        out[code] = Assignment(0, world.tid[tk], world.bid[bc], s, e)
    return out


def _fifo_append(world: World, plan: dict[str, Assignment], code: str, t: int):
    js = world.jobs[code]
    best = None
    for tk, tidx in world.tid.items():
        tech = D.TECHNICIANS[tidx - 1]
        if tech["skills"].get(js.spec["skill"], 0) < js.spec["min_prof"]:
            continue
        if js.spec["cert"] and js.spec["cert"] not in tech["certs"]:
            continue
        last = max([a.end for c, a in plan.items() if a.tech_id == tidx and world.jobs[c].status != "removed"] + [t])
        bay = next(world.bid[b["code"]] for b in D.BAYS if js.spec["bay"] in b["caps"])
        key = (last, tidx)
        if best is None or key < best[0]:
            best = (key, Assignment(0, tidx, bay, last, last + js.est))
    if best:
        plan[code] = best[1]


def simulate(policy: str, seed: int = 7, use_cpsat: bool = True) -> dict:
    world = World(seed)
    plan = _initial_plan(world)
    known_parts = dict(world.parts_eta)
    replans, decisions = [], []
    moved_total = 0
    unassigned_reasons: dict[str, str] = {}
    pending_walkin_static = ["J-105"]  # unassigned queue at start of day
    if policy == "static":
        _fifo_append(world, plan, "J-105", H(11))
    bay_busy = defaultdict(int)
    tech_busy = defaultdict(int)
    tech_avail = defaultdict(int)

    def replan(t, why):
        nonlocal plan, moved_total
        snap, back = _snapshot(world, t, plan, known_parts)
        cands = planner.generate_candidates(snap, use_cpsat=use_cpsat, time_limit=0.4, risk_samples=100,
                                            deterministic=True)
        if not cands:
            decisions.append({"t": fmt_min(t), "trigger": why, "decision": "no valid candidate (kept plan)"})
            return
        chosen = next((c for c in cands if c.recommended), cands[0])
        assert not guardian.validate(snap, chosen.assignments, chosen.unassigned)
        new = {}
        for jid_, a in chosen.assignments.items():
            new[back[jid_]] = Assignment(0, a.tech_id, a.bay_id, a.start, a.end)
        moved = sum(1 for c, a in new.items() if c in plan and (plan[c].tech_id, plan[c].start) != (a.tech_id, a.start)
                    and world.jobs[c].status == "pending")
        moved_total += moved
        for jid_, r in chosen.unassigned.items():
            unassigned_reasons[back[jid_]] = r
        plan = {c: a for c, a in new.items()}
        decisions.append({"t": fmt_min(t), "trigger": why, "decision": f"approved '{chosen.label}' ({chosen.engine})",
                          "moved": moved, "unassigned": len(chosen.unassigned)})

    if policy == "recovery":
        replan(D.DAY_START, "start of day: dispatch unassigned queue")

    script = {e["t"]: e for e in SCRIPT}
    early_seen, overrun_seen = set(), set()
    for t in range(D.DAY_START, DAY_END + 1):
        triggers = []
        # 1) facts
        ev = script.get(t)
        if ev:
            if ev["kind"] == "parts_delay":
                known_parts[ev["job"]] = ev["eta"]
                world.parts_actual[ev["job"]] = ev["eta"]
            elif ev["kind"] == "walk_in":
                ro = ev["ro"]
                world.ros[ro["number"]] = dict(ro)
                for j in ro["jobs"]:
                    world._add_job(ro, j, world.walk_rng)
                if policy == "static":
                    for j in ro["jobs"]:
                        _fifo_append(world, plan, j["code"], t)
            elif ev["kind"] == "no_show":
                world.no_show.add(ev["ro"])
                for js in world.jobs.values():
                    if js.ro == ev["ro"] and js.status == "pending":
                        js.status = "removed"
            elif ev["kind"] == "absence":
                tidx = world.tid[ev["tech"]]
                world.absences[tidx].append((t, ev["until"]))
                for js in world.jobs.values():
                    if js.status == "active" and js.tech == tidx:
                        js.worked += t - js.start
                        js.segments.append((js.start, t))
                        js.status, js.start = "paused", None
            triggers.append(ev["label"])
        # 2) completions
        for js in world.jobs.values():
            if js.status == "active" and t >= js.start + (js.actual - js.worked):
                js.status, js.end = "done", t
                js.segments.append((js.start, t))
                if js.est - js.actual >= 10 and js.code not in early_seen:
                    early_seen.add(js.code)
                    triggers.append(f"{js.code} finished {js.est - js.actual} min early")
            elif js.status == "active":
                if t - js.start + js.worked == js.est + 5 and js.code not in overrun_seen:
                    overrun_seen.add(js.code)
                    triggers.append(f"{js.code} overrunning its estimate")
        if policy == "recovery" and triggers:
            replan(t, "; ".join(triggers))
        # 3) dispatch
        busy_bays = {js.bay for js in world.jobs.values() if js.status == "active"}
        for tk, tidx in world.tid.items():
            if any(js.status == "active" and js.tech == tidx for js in world.jobs.values()):
                continue
            if not world.available(tidx, t):
                continue
            queue = sorted([(a.start, c) for c, a in plan.items() if a.tech_id == tidx and
                            world.jobs[c].status in ("pending", "paused")])
            if not queue:
                continue
            start, code = queue[0]
            js = world.jobs[code]
            a = plan[code]
            arr = world.vehicle_arrival(js.ro)
            dep = js.spec.get("depends_on")
            ready = (t >= start and arr is not None and arr <= t and world.parts_actual.get(code, 0) <= t
                     and (not dep or world.jobs[dep].status == "done") and a.bay_id not in busy_bays)
            if ready:
                js.status, js.start, js.tech, js.bay = "active", t, tidx, a.bay_id
                busy_bays.add(a.bay_id)
        # 4) utilisation accounting (minute t -> t+1)
        if t < DAY_END:
            for tk, tidx in world.tid.items():
                if world.available(tidx, t):
                    tech_avail[tidx] += 1
                    if any(js.status == "active" and js.tech == tidx for js in world.jobs.values()):
                        tech_busy[tidx] += 1
            for js in world.jobs.values():
                if js.status == "active":
                    bay_busy[js.bay] += 1

    # metrics
    ro_end = defaultdict(int)
    ro_open = set()
    for js in world.jobs.values():
        if js.status == "removed":
            continue
        if js.status == "done":
            ro_end[js.ro] = max(ro_end[js.ro], js.end)
        else:
            ro_open.add(js.ro)
    delays, on_time, per_ro = [], 0, []
    for ro, r in world.ros.items():
        if ro in world.no_show:
            continue
        done = ro not in ro_open
        end = ro_end[ro] if done else None
        delay = max(0, end - r["promise"]) if done else max(0, DAY_END - r["promise"])
        delays.append(delay)
        if done and delay == 0:
            on_time += 1
        per_ro.append({"ro": ro, "promise": fmt_min(r["promise"]), "completed": fmt_min(end) if end else "Not completed",
                       "delay_min": delay, "completed_today": done})
    completed = sum(1 for js in world.jobs.values() if js.status == "done")
    timeline = []
    inv_t = {v: k for k, v in world.tid.items()}
    for js in world.jobs.values():
        for s, e in js.segments:
            timeline.append({"tech": D.TECHNICIANS[js.tech - 1]["name"].split()[0], "job": js.code, "ro": js.ro,
                             "start": s, "end": e, "start_label": fmt_min(s), "end_label": fmt_min(e)})
    timeline.sort(key=lambda x: (x["tech"], x["start"]))
    idle = sum(tech_avail[i] - tech_busy[i] for i in tech_avail)
    bay_cap = len(D.BAYS) * (DAY_END - D.DAY_START)
    work_minutes = sum(js.actual for js in world.jobs.values() if js.status == "done")
    return {
        "policy": policy,
        "jobs_total": sum(1 for js in world.jobs.values() if js.status != "removed"),
        "jobs_completed": completed,
        "jobs_not_completed": [js.code for js in world.jobs.values() if js.status in ("pending", "paused", "active")],
        "completed_work_minutes": work_minutes,
        "idle_technician_minutes": idle,
        "technician_utilisation_pct": round(100 * sum(tech_busy.values()) / max(1, sum(tech_avail.values())), 1),
        "bay_utilisation_pct": round(100 * sum(bay_busy.values()) / bay_cap, 1),
        "pickups_on_time": on_time, "pickups_total": len(per_ro),
        "mean_pickup_delay_min": round(float(np.mean(delays)), 1) if delays else 0.0,
        "max_pickup_delay_min": int(max(delays)) if delays else 0,
        "moved_jobs": moved_total, "deferred_jobs": len([c for c in unassigned_reasons
                                                         if world.jobs[c].status != "done"]),
        "added_sourcing_cost_paise": 0,
        "replans": decisions, "per_ro": per_ro, "timeline": timeline,
    }


@lru_cache(maxsize=4)
def compare(seed: int = 7, use_cpsat: bool = True) -> dict:
    s = simulate("static", seed, use_cpsat)
    r = simulate("recovery", seed, use_cpsat)
    return {
        "label": "SIMULATION (not live operational data)",
        "horizon": "One workshop day 09:00 AM – 06:00 PM, 1-minute resolution",
        "seed": seed,
        "disruptions": [{"time": fmt_min(e["t"]), "event": e["label"]} for e in SCRIPT] +
                       [{"time": "during work", "event": f"{k} actual duration {'+' if v > 0 else ''}{v} min vs estimate"}
                        for k, v in ACTUAL_OVERRIDES.items()],
        "approval_policy": "Scripted: approve the candidate the system labels 'recommended' (stand-in for a manager)",
        "static": s, "recovery": r,
        "reclaimed_capacity_minutes": r["completed_work_minutes"] - s["completed_work_minutes"],
        "definitions": {
            "jobs_completed": "Jobs finished by 06:00 PM",
            "idle_technician_minutes": "Minutes technicians were available (in shift, not on break/absent) but not working",
            "technician_utilisation_pct": "Working minutes / available minutes",
            "bay_utilisation_pct": "Occupied bay-minutes / (bays × 540 min)",
            "pickups_on_time": "Repair orders fully completed at or before the promised pickup",
            "mean/max_pickup_delay_min": "Lateness vs promise; unfinished ROs count lateness up to 06:00 PM",
            "reclaimed_capacity_minutes": "Extra completed work-minutes under recovery vs static",
            "moved_jobs": "Pending jobs whose technician or start changed in an approved replan",
        },
    }
