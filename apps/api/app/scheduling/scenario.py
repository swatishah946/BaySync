"""Build pure Snapshots directly from demo_data (no DB). Used by unit tests and
by the impact simulation (static vs recovery comparison)."""
from __future__ import annotations

from .. import demo_data as D
from .core import Assignment, BaySpec, JobSpec, Snapshot, TechSpec, subtract


def build(now: int = D.DEMO_START, *, absences: dict[str, tuple[int, int]] | None = None,
          parts_eta: dict[str, int | None] | None = None, extra_jobs: list[dict] | None = None,
          durations: dict[str, int] | None = None, published: dict[str, tuple] | None = None) -> tuple[Snapshot, dict]:
    absences = absences or {}
    parts_eta = parts_eta or {}
    durations = durations or {}
    techs, tech_ids = {}, {}
    for i, t in enumerate(D.TECHNICIANS, start=1):
        wins = subtract([t["shift"]], t["brk"])
        if t["key"] in absences:
            wins = subtract(wins, absences[t["key"]])
        techs[i] = TechSpec(i, t["name"].split()[0], dict(t["skills"]), set(t["certs"]), wins, t["shift"])
        tech_ids[t["key"]] = i
    bays, bay_ids = {}, {}
    for i, b in enumerate(D.BAYS, start=1):
        bays[i] = BaySpec(i, b["code"], set(b["caps"]), [(D.DAY_START, D.DAY_END)])
        bay_ids[b["code"]] = i
    svc = {s["code"]: s for s in D.SERVICES}
    jobs, job_ids, ro_promise, ro_code, ro_wait = {}, {}, {}, {}, {}
    jid = 0
    all_ros = list(D.REPAIR_ORDERS) + list(extra_jobs or [])
    for r_i, ro in enumerate(all_ros, start=1):
        ro_code[r_i] = ro["number"]
        ro_promise[r_i] = ro["promise"]
        ro_wait[r_i] = ro.get("waiting", False)
        for j in ro["jobs"]:
            jid += 1
            job_ids[j["code"]] = jid
    jid = 0
    for r_i, ro in enumerate(all_ros, start=1):
        vready = ro["arrived"] if ro.get("arrived") is not None else ro["slot"]
        for j in ro["jobs"]:
            jid += 1
            s = svc[j["service"]]
            dur = durations.get(j["code"], j.get("minutes", s["minutes"]))
            pr = 0
            if j["code"] in D.JOB_PART_STATE:
                for _sku, (_st, eta, _sup) in D.JOB_PART_STATE[j["code"]].items():
                    pr = max(pr, eta)
            if j["code"] in parts_eta:
                pr = parts_eta[j["code"]]
            jobs[jid] = JobSpec(jid, j["code"], r_i, s["name"], s["skill"], s["min_prof"], s["cert"], s["bay"],
                                dur, j.get("priority", 3), vehicle_ready=vready, parts_ready=pr,
                                dep_job_id=job_ids.get(j.get("depends_on")) if j.get("depends_on") else None,
                                waiting=ro.get("waiting", False))
    sched = published if published is not None else D.INITIAL_SCHEDULE
    pub = {}
    for code, (tk, bc, s, e) in sched.items():
        if code in job_ids:
            j = job_ids[code]
            pub[j] = Assignment(j, tech_ids[tk], bay_ids[bc], s, s + jobs[j].duration if code in durations else e)
    fixed = {}
    for code, st in D.ACTIVE_JOBS.items():
        j = job_ids[code]
        if now > st:
            a = pub[j]
            fixed[j] = Assignment(j, a.tech_id, a.bay_id, st, max(now, st + jobs[j].duration))
            jobs[j].duration = fixed[j].end - st
    snap = Snapshot(date="demo", now=now, day_start=D.DAY_START, day_end=D.DAY_END, techs=techs, bays=bays,
                    jobs=jobs, published=pub, fixed=fixed, ro_promise=ro_promise, ro_code=ro_code,
                    ro_waiting=ro_wait)
    return snap, {"jobs": job_ids, "techs": tech_ids, "bays": bay_ids}
