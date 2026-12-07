"""Pure planner / Guardian / dispatch tests on the canonical demo snapshot (no DB)."""
from app.scheduling import cpsat, dispatch, guardian, heuristic, planner, scenario
from app.scheduling.core import Assignment


def snap_and_ids(**kw):
    return scenario.build(**kw)


def test_seed_schedule_is_valid():
    snap, ids = snap_and_ids()
    pub = dict(snap.published)
    pub.update(snap.fixed)
    assert guardian.validate(snap, pub, {ids["jobs"]["J-105"]: "awaiting dispatch"}) == []


def test_dispatch_rejects_unqualified_and_prefers_less_loaded():
    snap, ids = snap_and_ids()
    r = dispatch.recommend(snap, ids["jobs"]["J-105"])
    rejected = {x["tech"]: x["reason"] for x in r["rejected"]}
    assert "Tom" in rejected and "Priya" in rejected          # no brakes skill / certification
    assert "Not qualified" in rejected["Tom"]
    names = [o["tech"] for o in r["options"]]
    assert names[0] == "Sara"                                  # brake-certified, lower projected load, earlier start
    sara, mike = r["options"][0], r["options"][1]
    assert sara["projected_load"] < mike["projected_load"]
    assert all(0 <= v <= 1 for o in r["options"] for v in o["components"].values())
    assert "projected load" in sara["summary"] and "earliest feasible" in sara["summary"]


def test_dispatch_equal_skill_overloaded_tech_loses():
    snap, ids = snap_and_ids()
    # give Mike the same brakes level as Sara: workload/start must decide
    snap.techs[ids["techs"]["mike"]].skills["brakes"] = 5
    r = dispatch.recommend(snap, ids["jobs"]["J-105"])
    assert r["options"][0]["tech"] == "Sara"


def test_candidates_pass_guardian_and_handle_parts_delay():
    snap, ids = snap_and_ids(parts_eta={"J-90": 645})
    j90 = ids["jobs"]["J-90"]
    cands = planner.generate_candidates(snap, time_limit=1.0, risk_samples=100)
    assert 1 <= len(cands) <= 3
    assert sum(c.recommended for c in cands) == 1
    for c in cands:
        assert guardian.validate(snap, c.assignments, c.unassigned) == []
        assert c.assignments[j90].start >= 645                    # not before the part arrives
        assert c.metrics["risk"]["samples"] == 100
        # brake job starts >= 10:45 and lasts 45 min -> RO-1042 pickup >= 11:30 AM
        assert c.assignments[j90].end >= 690
    sigs = {c.signature() for c in cands}
    assert len(sigs) == len(cands)                                # genuinely distinct


def test_cpsat_and_heuristic_both_valid_for_each_strategy():
    snap, _ = snap_and_ids(parts_eta={"J-90": 645})
    for strat in heuristic.STRATEGIES:
        h = heuristic.solve(snap, strat)
        assert guardian.validate(snap, h.assignments, h.unassigned) == []
        r = cpsat.solve(snap, strat, hint=h.assignments, time_limit=1.0)
        assert r.status in ("OPTIMAL", "FEASIBLE")
        assert guardian.validate(snap, r.assignments, r.unassigned) == []


def _base(snap):
    a = dict(snap.published)
    a.update(snap.fixed)
    return a


def test_guardian_rejects_overlap_break_dependency_parts_lock_and_approval():
    snap, ids = snap_and_ids()
    J, T, B = ids["jobs"], ids["techs"], ids["bays"]
    un = {J["J-105"]: "x"}
    a = _base(snap)
    # overlap on Mike
    a1 = dict(a)
    x = a1[J["J-91"]]
    a1[J["J-91"]] = Assignment(x.job_id, T["mike"], B["B1"], 600, 630)
    rules = {v.rule for v in guardian.validate(snap, a1, un)}
    assert "TECH_OVERLAP" in rules and "BAY_OVERLAP" in rules
    # inside Tom's break (12:30-01:00 PM)
    a2 = dict(a)
    a2[J["J-91"]] = Assignment(J["J-91"], T["tom"], B["B3"], 750, 780)
    assert "TECH_AVAILABILITY" in {v.rule for v in guardian.validate(snap, a2, un)}
    # dependency: J-99 before J-98 ends
    a3 = dict(a)
    a3[J["J-99"]] = Assignment(J["J-99"], T["tom"], B["B3"], 610, 655)
    assert "PRECEDENCE" in {v.rule for v in guardian.validate(snap, a3, un)}
    # unavailable part: J-90 has no credible source
    snap.jobs[J["J-90"]].parts_ready = None
    assert "PARTS" in {v.rule for v in guardian.validate(snap, a, un)}
    snap.jobs[J["J-90"]].parts_ready = 595
    # missing approval
    snap.jobs[J["J-91"]].authorized = False
    assert "APPROVAL" in {v.rule for v in guardian.validate(snap, a, un)}
    snap.jobs[J["J-91"]].authorized = True
    # locked job moved
    snap.locked[J["J-96"]] = a[J["J-96"]]
    a4 = dict(a)
    y = a4[J["J-96"]]
    a4[J["J-96"]] = Assignment(y.job_id, y.tech_id, y.bay_id, y.start + 15, y.end + 15)
    assert "LOCKED" in {v.rule for v in guardian.validate(snap, a4, un)}
    # skill and bay capability
    a5 = dict(a)
    a5[J["J-104"]] = Assignment(J["J-104"], T["tom"], B["B1"], 660, 750)
    rules = {v.rule for v in guardian.validate(snap, a5, un)}
    assert "SKILL" in rules and "BAY_CAPABILITY" in rules
    # disappearing work
    a6 = dict(a)
    del a6[J["J-93"]]
    assert "NO_DISAPPEARING_WORK" in {v.rule for v in guardian.validate(snap, a6, un)}


def test_active_work_is_fixed():
    snap, ids = snap_and_ids()
    a = _base(snap)
    j92 = ids["jobs"]["J-92"]
    x = a[j92]
    a[j92] = Assignment(j92, ids["techs"]["mike"], x.bay_id, x.start, x.end)
    assert "ACTIVE_FIXED" in {v.rule for v in guardian.validate(snap, a, {ids["jobs"]["J-105"]: "x"})}


def test_tech_absence_reassigns_to_qualified_or_reports_reason():
    snap, ids = snap_and_ids(absences={"mike": (585, 1080)})
    cands = planner.generate_candidates(snap, time_limit=0.8, risk_samples=50)
    mike = ids["techs"]["mike"]
    for c in cands:
        assert all(a.tech_id != mike or a.end <= 585 for a in c.assignments.values())
        for jid, reason in c.unassigned.items():
            assert reason


def test_impact_simulation_is_computed_not_hardcoded():
    from app.scheduling import simulation
    r = simulation.compare(7, False)
    assert r["static"]["pickups_total"] == r["recovery"]["pickups_total"]
    assert r["recovery"]["pickups_on_time"] >= r["static"]["pickups_on_time"]
    assert r["recovery"]["mean_pickup_delay_min"] <= r["static"]["mean_pickup_delay_min"]
    assert r["label"].startswith("SIMULATION")
