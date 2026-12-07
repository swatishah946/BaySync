"""Release 1.2 acceptance tests: publication cleanup, arrival, expiry, outcomes, bay holds, ranking, dates."""
import datetime as dt

from app.db import SessionLocal
from app.scheduling import planner
from app.scheduling.core import Assignment, BaySpec, JobSpec, Snapshot, TechSpec
from app.workers.main import monitor_once
from conftest import Api, job_id, jp_id, run_planner


def cases(mgr, status="open", date=None):
    return mgr.ok("get", f"/manager/disruptions?status={status}" + (f"&date={date}" if date else ""))


def walk_in_dev(mgr, waiting=True):
    svc = next(s for s in mgr.ok("get", "/catalog/services") if s["code"] == "AC-SVC")
    c = mgr.ok("get", "/manager/customers?q=Dev")[0]
    return mgr.ok("post", "/manager/walk-in", {"customer_id": c["id"], "vehicle_id": c["vehicles"][0]["id"],
                                               "service_ids": [svc["id"]], "waiting": waiting})


def overdue_part_task(mgr, parts):
    """A parts ETA that has passed (owned by the parts counter) — unrelated to the walk-in."""
    jp = jp_id(parts, "J-90")
    parts.ok("post", f"/parts/job-parts/{jp}/delayed", {"eta_time": "10:00", "note": "vendor truck"})
    run_planner()
    mgr.ok("post", "/_test/clock", {"set_time": "10:01"})
    with SessionLocal() as db:
        monitor_once(db)
    t = next(d for d in cases(mgr) if d["family"] == "parts_overdue")
    assert t["owner"] == "parts" and "Confirm receipt" in t["next_action"]
    return t


# ------------------------------------------------------------------ 1. publication settles the right cases
def test_publish_b_settles_walk_in_retires_siblings_keeps_unrelated_task(client, mgr, parts):
    task = overdue_part_task(mgr, parts)
    # settle the parts-delay recommendation first so the walk-in is the only scheduling decision
    for p in [p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready"][:1]:
        mgr.ok("post", f"/manager/plans/{p['id']}/publish", {"reason": "parts delay"})
    walk_in_dev(mgr)
    run_planner()
    wi = next(d for d in cases(mgr) if d["family"] == "walk_in")
    assert wi["status"] == "plans_ready" and wi["title"].startswith("Dev Malhotra · Hyundai Venue")
    plans = [p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready" and wi["id"] in p["disruption_ids"]]
    assert plans, "walk-in must produce at least one option"
    b = plans[-1]
    second = Api(client, "manager@demo.tekqubit.in", "manager")          # a second manager session
    v = mgr.ok("post", f"/manager/plans/{b['id']}/publish", {"reason": "walk-in fitted"})
    # the walk-in case is closed with who/when/version, and links to the published option
    open_now = cases(mgr)
    assert wi["id"] not in {d["id"] for d in open_now}
    hist = next(d for d in cases(mgr, "history") if d["id"] == wi["id"])
    assert hist["outcome"]["kind"] == "handled" and hist["resolved_version"] == v["version"]
    assert "Handled in schedule v%d" % v["version"] in hist["status_label"]
    assert hist["entity"]["published_proposal_id"] == b["id"]
    # the unrelated parts task stays open with its owner and action
    t = next(d for d in open_now if d["id"] == task["id"])
    assert t["status"] == "needs_intervention" and t["owner"] == "parts"
    # siblings retired; the other manager approving A gets a clear "already published" answer
    for p in plans[:-1]:
        r = second.post(f"/manager/plans/{p['id']}/publish", {"reason": "other manager"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "STALE_PLAN"
        assert r.json()["detail"]["published_by"]["version"] == v["version"]
    assert not [p for p in second.ok("get", "/manager/plans") if p["status"] == "ready" and wi["id"] in p["disruption_ids"]]
    # counts agree everywhere
    ov = second.ok("get", "/manager/overview")
    assert ov["counts"]["open_decisions"] == len(cases(second))
    # another worker cycle (monitor + planner) never resurrects the handled walk-in
    with SessionLocal() as db:
        monitor_once(db)
    run_planner()
    assert wi["id"] not in {d["id"] for d in cases(mgr)}
    assert not [d for d in cases(mgr) if d["family"] == "walk_in"]


def test_unchanged_overdue_observation_never_reopens_but_new_eta_follows_up(mgr, parts):
    task = overdue_part_task(mgr, parts)
    jp = jp_id(parts, "J-90")
    # the counter enters a revised ETA: the task closes and the schedule case re-evaluates
    parts.ok("post", f"/parts/job-parts/{jp}/delayed", {"eta_time": "11:00", "note": "new truck"})
    assert task["id"] not in {d["id"] for d in cases(mgr)}
    with SessionLocal() as db:
        monitor_once(db)
    assert not [d for d in cases(mgr) if d["family"] == "parts_overdue"]   # 11:00 not passed yet
    mgr.ok("post", "/_test/clock", {"set_time": "11:02"})
    with SessionLocal() as db:
        monitor_once(db)
        monitor_once(db)                                                  # repeated observation
    follow = [d for d in cases(mgr) if d["family"] == "parts_overdue"]
    assert len(follow) == 1 and follow[0]["entity"]["follows_case"] == task["id"]


def test_failed_publish_leaves_case_open(mgr, parts):
    parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/delayed", {"eta_time": "10:45", "note": "late"})
    run_planner()
    plan = next(p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready")
    p = mgr.ok("get", f"/manager/plans/{plan['id']}")
    active = job_id(mgr, "J-92")
    movable = [x for x in p["assignments"] if x["job_id"] != active]
    a = movable[0]
    other = next(x for x in movable if x["job_id"] != a["job_id"] and x["tech_id"] != a["tech_id"])
    d = mgr.ok("post", f"/manager/plans/{p['id']}/edit", {"op": "move", "job_id": a["job_id"], "tech_id": other["tech_id"],
                                                         "bay_id": other["bay_id"], "start": other["start"]})
    r = mgr.post(f"/manager/plans/{d['id']}/publish", {"reason": "broken"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "VALIDATION_FAILED"
    assert any(c["family"] == "parts" and c["status"] == "plans_ready" for c in cases(mgr))   # still actionable
    assert mgr.ok("get", "/manager/board")["version"] == 1


def test_partial_resolution_keeps_open_work_with_owner(mgr):
    # three simultaneous walk-ins needing a brake-certified technician: not all can fit
    svc = next(s for s in mgr.ok("get", "/catalog/services") if s["code"] == "ELEC-REP")
    custs = [mgr.ok("get", f"/manager/customers?q={n}")[0] for n in ("Dev", "Farhan", "Isha")]
    for c in custs:
        mgr.ok("post", "/manager/walk-in", {"customer_id": c["id"], "vehicle_id": c["vehicles"][0]["id"],
                                            "service_ids": [svc["id"], svc["id"]] if c is custs[0] else [svc["id"]],
                                            "waiting": False})
    run_planner()
    ready = [p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready"]
    assert ready
    rec = next(p for p in ready if p["recommended"])
    assert rec["summary_line"] and rec["visits"][0]["customer"]
    mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "fit what we can"})
    after = cases(mgr)
    if rec["unassigned_count"]:
        part = [d for d in after if d["family"] == "walk_in" and d["status"] == "needs_intervention"]
        assert part and part[0]["owner"] == "manager" and "still need" in part[0]["next_action"]
    else:
        assert not [d for d in after if d["family"] == "walk_in"]


# ------------------------------------------------------------------ 2. arrival retires the overdue-arrival case
def test_arrival_retires_overdue_alert_idempotently(client, mgr):
    mgr.ok("post", "/_test/clock", {"set_time": "11:20"})
    with SessionLocal() as db:
        monitor_once(db)
    ns = next(d for d in cases(mgr) if d["family"] == "no_show" and d["visit"]["ro"] == "RO-1055")
    assert ns["owner"] == "desk" and ns["visit"]["customer"] == "Kabir Menon"
    ro = ns["visit"]["ro_id"]
    stale_tab = Api(client, "manager@demo.tekqubit.in", "manager")
    r1 = mgr.ok("post", f"/manager/ros/{ro}/arrive", {"vin": "MALC381CLNM105512", "mileage": 36800})
    r2 = mgr.ok("post", f"/manager/ros/{ro}/arrive", {"vin": "MALC381CLNM105512", "mileage": 36800})  # duplicate
    assert r1["ok"] and r2.get("already")
    assert ns["id"] not in {d["id"] for d in cases(mgr)}
    h = next(d for d in cases(mgr, "history") if d["id"] == ns["id"])
    assert h["outcome"]["kind"] == "handled" and "arrived" in h["status_label"].lower()
    # an old tab can never cancel a visit already marked arrived
    r = stale_tab.post(f"/manager/ros/{ro}/no-show", {"note": "old tab"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALREADY_ARRIVED"
    with SessionLocal() as db:                                            # monitor again: not resurrected
        monitor_once(db)
    assert not [d for d in cases(mgr) if d["family"] == "no_show" and d["visit"]["ro"] == "RO-1055"]
    late = [d for d in cases(mgr) if d["family"] == "late_arrival"]
    assert late and late[0]["visit"]["ro"] == "RO-1055"                   # accurately named follow-up


def test_return_after_confirmed_no_show_becomes_late_arrival(mgr):
    mgr.ok("post", "/_test/clock", {"set_time": "11:50"})
    with SessionLocal() as db:
        monitor_once(db)
    ns = next(d for d in cases(mgr) if d["family"] == "no_show" and d["visit"]["ro"] == "RO-1047")
    mgr.ok("post", f"/manager/ros/{ns['visit']['ro_id']}/no-show", {"note": "phone off"})
    mgr.ok("post", f"/manager/ros/{ns['visit']['ro_id']}/arrive", {"vin": "MAT626219KLA10475", "mileage": 27400})
    ro = mgr.ok("get", f"/manager/ros/{ns['visit']['ro_id']}")
    assert ro["status"] in ("open", "active")
    assert any(d["family"] == "late_arrival" and "new feasible slot" in d["reason"] for d in cases(mgr))


# ------------------------------------------------------------------ 3. outcomes
def test_early_finish_without_useful_move_says_why(mgr, sara):
    mgr.ok("post", "/_test/clock", {"set_time": "09:50"})
    day = sara.ok("get", "/tech/day")
    j = next(c for c in ([day["current"]] if day["current"] else []) + day["queue"] if c["code"] == "J-92")
    sara.ok("post", f"/tech/jobs/{j['id']}/complete", {"note": "done early"})
    res = run_planner()
    d = next(x for x in cases(mgr, "all") if x["family"] == "duration")
    assert d["status"] in ("plans_ready", "no_impact")
    if d["status"] == "no_impact":
        assert d["outcome"]["kind"] == "keep" and "free for" in d["outcome"]["reason"]
    else:
        rec = next(p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready" and p["recommended"])
        assert rec["benefits"] or rec["summary_line"]
    assert res


def test_vehicle_on_lift_holds_bay_until_released(mgr, sara):
    day = sara.ok("get", "/tech/day")
    j = next(c for c in ([day["current"]] if day["current"] else []) + day["queue"] if c["code"] == "J-92")
    sara.ok("post", f"/tech/jobs/{j['id']}/part-issue", {"note": "wrong pad size"})
    b = mgr.ok("get", "/manager/board")
    held = [x for x in b["bays"] if x["held_by"]]
    assert held and held[0]["held_by"]["ro"] == "RO-1044"
    run_planner()
    for p in [p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready"]:
        det = mgr.ok("get", f"/manager/plans/{p['id']}")
        hb = held[0]["id"]
        others = [a for a in det["assignments"] if a["bay_id"] == hb and a["start"] < b["now"] + 600
                  and a["job_id"] != j["id"]]
        assert all(a["start"] >= 18 * 60 for a in others) or not others   # nobody else uses the held lift
    mgr.ok("post", f"/manager/ros/{held[0]['held_by']['ro_id']}/release-bay", {"note": "car moved to parking"})
    assert not [x for x in mgr.ok("get", "/manager/board")["bays"] if x["held_by"]]


# ------------------------------------------------------------------ 4. ranking (worked comparisons)
def _snap(now=600):
    techs = {1: TechSpec(1, "Mike", {"oil": 5}, set(), [(540, 1080)]), 2: TechSpec(2, "Tom", {"oil": 5}, set(), [(540, 1080)])}
    bays = {1: BaySpec(1, "B1", {"lift"}, [(540, 1080)]), 2: BaySpec(2, "B2", {"lift"}, [(540, 1080)])}
    jobs = {1: JobSpec(1, "J-1", 1, "Oil", "oil", 1, None, "lift", 30, waiting=True),
            2: JobSpec(2, "J-2", 2, "Oil", "oil", 1, None, "lift", 30)}
    pub = {1: Assignment(1, 1, 1, 615, 645), 2: Assignment(2, 2, 2, 840, 870)}
    return Snapshot("2026-12-07", now, 540, 1080, techs, bays, jobs, pub,
                    ro_promise={1: 660, 2: 960}, ro_code={1: "RO-1", 2: "RO-2"}, ro_waiting={1: True, 2: False})


class C:  # minimal candidate wrapper for rank_key
    def __init__(self, m):
        self.metrics = m


def test_ranking_prefers_shifting_flexible_dropoff_over_delaying_onsite_customer():
    s = _snap()
    a = {1: Assignment(1, 1, 1, 650, 680), 2: Assignment(2, 2, 2, 840, 870)}   # onsite customer 20 min late
    b = {1: Assignment(1, 1, 1, 615, 645), 2: Assignment(2, 2, 2, 860, 890)}   # drop-off moved, promise kept
    ma, mb = (planner.compute_metrics(s, x, {}, risk_samples=50) for x in (a, b))
    assert ma["waiting_late_minutes"] == 20 and mb["waiting_late_minutes"] == 0
    assert planner.rank_key(C(mb)) < planner.rank_key(C(ma))


def test_ranking_prefers_moving_afternoon_job_over_imminent_staged_work():
    s = _snap(now=610)
    s.ro_promise = {1: 900, 2: 960}
    s.staged = {1}
    a = {1: Assignment(1, 1, 1, 700, 730), 2: Assignment(2, 2, 2, 840, 870)}   # moves the staged 10:15 job
    b = {1: Assignment(1, 1, 1, 615, 645), 2: Assignment(2, 2, 2, 870, 900)}   # moves the afternoon job
    ma, mb = (planner.compute_metrics(s, x, {}, risk_samples=50) for x in (a, b))
    assert ma["jobs_moved"] == mb["jobs_moved"] == 1
    assert ma["move_cost"] > mb["move_cost"] and planner.rank_key(C(mb)) < planner.rank_key(C(ma))


def test_repeated_moves_to_same_customer_cost_more():
    s = _snap(now=540)
    s.ro_promise = {1: 900, 2: 960}
    s.ro_moves = {2: 1}
    a = {1: Assignment(1, 1, 1, 640, 670), 2: Assignment(2, 2, 2, 840, 870)}
    b = {1: Assignment(1, 1, 1, 615, 645), 2: Assignment(2, 2, 2, 860, 890)}
    ma, mb = (planner.compute_metrics(s, x, {}, risk_samples=50) for x in (a, b))
    assert mb["repeat_moved"] == 1 and planner.rank_key(C(ma)) < planner.rank_key(C(mb))


def test_keep_current_order_baseline_is_reported(mgr, parts):
    parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/delayed", {"eta_time": "10:45", "note": "late"})
    run_planner()
    rec = next(p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready" and p["recommended"])
    cmp = rec["comparison"]
    assert cmp and set(cmp) == {"keep_order", "recovery"}
    assert cmp["recovery"]["deterministic_late_minutes_total"] <= cmp["keep_order"]["deterministic_late_minutes_total"]


# ------------------------------------------------------------------ 5. dates and time
def test_viewing_future_date_never_triggers_monitors_and_is_isolated(mgr):
    today = mgr.ok("get", "/clock")["date"]
    nxt = str(dt.date.fromisoformat(today) + dt.timedelta(days=2))
    b = mgr.ok("get", f"/manager/board?date={nxt}")
    assert b["date"] == nxt and b["blocks"] == []
    with SessionLocal() as db:
        monitor_once(db)
    assert cases(mgr, date=nxt) == []
    assert mgr.ok("get", "/clock")["time_source"] == "server time"


def test_no_simulated_clock_endpoints_in_product(client, mgr):
    assert mgr.post("/demo/clock", {"advance_minutes": 5}).status_code == 404
    assert mgr.post("/demo/reset").status_code == 404
    meta = client.get("/api/meta").json()
    assert meta["name"] and meta["hours"] and "demo" not in str(meta).lower()


# ------------------------------------------------------------------ 6. emergency leave when everyone already has work
def _mike_mid_job_then_absent(mgr, mike, via="tech"):
    mgr.ok("post", "/_test/clock", {"set_time": "10:50"})
    day = mike.ok("get", "/tech/day")
    j93 = next(c for c in day["queue"] if c["code"] == "J-93")
    mike.ok("post", f"/tech/jobs/{j93['id']}/start")
    mgr.ok("post", "/_test/clock", {"set_time": "11:00"})
    if via == "tech":
        mike.ok("post", "/tech/availability", {"kind": "emergency_absence", "reason": "family emergency"})
    else:
        tech_id = next(t["id"] for t in mgr.ok("get", "/manager/team")["technicians"] if t["name"].startswith("Mike"))
        mgr.ok("post", f"/manager/technicians/{tech_id}/leave",
               {"start_min": 660, "end_min": 1080, "reason": "family emergency"})
    return j93


def test_leave_entry_points_record_the_same_facts(client, mgr, mike):
    j93 = _mike_mid_job_then_absent(mgr, mike, via="manager")
    c = next(d for d in cases(mgr) if d["family"] == "tech_absence")
    assert "J-93" in c["entity"]["paused"] and "J-93" in c["entity"]["escalate"]   # same as the technician path
    ro = mgr.ok("get", f"/manager/ros/{j93['ro_id']}") if "ro_id" in j93 else None  # noqa: F841
    assert any(j["status"] == "paused" for j in mgr.ok("get", "/manager/board")["unassigned"] +
               mgr.ok("get", "/manager/board")["blocks"] if j["code"] == "J-93")


def test_leave_resequences_and_leaves_residual_with_owner(mgr, mike, tom, sara):
    _mike_mid_job_then_absent(mgr, mike)
    run_planner()
    c = next(d for d in cases(mgr, "all") if d["family"] == "tech_absence")
    assert c["status"] in ("plans_ready", "needs_intervention")
    rec = next(p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready" and p["recommended"])
    det = mgr.ok("get", f"/manager/plans/{rec['id']}")
    mike_id = next(t["id"] for t in mgr.ok("get", "/manager/team")["technicians"] if t["name"].startswith("Mike"))
    assert not [a for a in det["assignments"] if a["tech_id"] == mike_id and a["end"] > 660 and a["start"] >= 660]
    handed = [v for v in rec["visits"] if any("technician" in (ch.get("change") or []) for ch in v["changes"])]
    assert handed, "at least one vehicle changes hands"
    assert det["valid"] if "valid" in det else rec["valid"]
    v = mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "Mike on leave"})
    after = [d for d in cases(mgr) if d["family"] == "tech_absence"]
    if rec["unassigned_count"]:
        assert after and after[0]["status"] == "needs_intervention" and after[0]["owner"] == "manager"
    # technicians' queues show the published version
    assert tom.ok("get", "/tech/day")["version"] == v["version"] == sara.ok("get", "/tech/day")["version"]


def test_no_qualified_technician_returns_concrete_intervention(mgr, mike):
    j93 = _mike_mid_job_then_absent(mgr, mike)
    run_planner()
    mgr.ok("post", f"/manager/jobs/{j93['id']}/handoff", {"authorize": True, "note": "any qualified tech may continue"})
    run_planner()
    open_ = cases(mgr)
    # nobody else has the suspension skill: the case cannot end as a silent recommendation
    assert any(d["status"] == "needs_intervention" and d["next_action"] for d in open_ if d["family"] == "tech_absence")


def test_partial_capacity_uses_whole_jobs_and_reports_shortfall():
    techs = {1: TechSpec(1, "Mike", {"brakes": 5}, set(), [(540, 660)]),          # leaves at 11:00
             2: TechSpec(2, "Sara", {"brakes": 5}, set(), [(540, 645), (1005, 1080)])}  # 75 usable min left
    bays = {1: BaySpec(1, "B1", {"lift"}, [(540, 1080)]), 2: BaySpec(2, "B2", {"lift"}, [(540, 1080)])}
    jobs = {1: JobSpec(1, "J-1", 1, "Brake service", "brakes", 1, None, "lift", 60),
            2: JobSpec(2, "J-2", 2, "Brake service", "brakes", 1, None, "lift", 60)}
    pub = {1: Assignment(1, 1, 1, 700, 760), 2: Assignment(2, 1, 1, 780, 840)}   # 120 min of Mike's work
    s = Snapshot("2026-12-07", 690, 540, 1080, techs, bays, jobs, pub, ro_promise={1: 1080, 2: 1080},
                 ro_code={1: "RO-1", 2: "RO-2"}, ro_waiting={1: False, 2: False})
    cands = planner.generate_candidates(s, use_cpsat=True, time_limit=0.5, risk_samples=50)
    rec = next(c for c in cands if c.recommended)
    assert len(rec.assignments) == 1 and len(rec.unassigned) == 1                  # whole jobs only, no splitting
    assert rec.metrics["unassigned_minutes"] == 60                                # 120 needed - 60 placed
    assert all(a.tech_id == 2 for a in rec.assignments.values())


# ------------------------------------------------------------------ 7. AI (fallback path: no provider key in tests)
def test_technician_ai_draft_preserves_uncertainty_and_retry_is_idempotent(client, mgr, sara):
    kavya = Api(client, "kavya@demo.tekqubit.in", "customer")
    j92 = job_id(mgr, "J-92")
    d = sara.ok("post", f"/tech/jobs/{j92}/finding-draft",
                {"note": "Drive belt cracked. Replacement recommended. About 30 minutes of extra labor."})
    assert d["part_sku"] == "BELT-DRV" and d["labor_minutes"] == 30 and not d["uncertain"]
    assert d["source"] == "rules" and d["customer_explanation"] and d["stock"]["available"] >= 1
    u = sara.ok("post", f"/tech/jobs/{j92}/finding-draft", {"note": "belt looks worn; confirm replacement with advisor"})
    assert u["uncertain"] and u["recommendation"] == "needs_advisor"
    body = {"description": d["description"], "severity": d["severity"], "est_minutes": d["labor_minutes"],
            "required_skill": "oil", "parts": [{"sku": "BELT-DRV", "qty": 1}], "client_key": "tap-1",
            "customer_explanation": d["customer_explanation"], "ai_draft": d}
    a = sara.ok("post", f"/tech/jobs/{j92}/findings", body)
    b = sara.ok("post", f"/tech/jobs/{j92}/findings", body)                # network retry
    assert a["id"] == b["id"] and b.get("duplicate")
    ro = next(x for x in mgr.ok("get", "/manager/board")["blocks"] if x["code"] == "J-92")["ro_id"]
    q = mgr.ok("post", f"/manager/ros/{ro}/quotes", {"items": [{"finding_id": a["id"], "description": "Drive belt",
                                                             "severity": "high", "parts": [{"sku": "BELT-DRV", "qty": 1}],
                                                             "est_minutes": 30, "required_skill": "oil"}],
                                                   "send": True})
    cq = kavya.ok("get", f"/customer/quotes/{q['id']}")
    it = cq["items"][0]
    assert it["explanation"] and it["provisional"]["labor_minutes"] == 30
    assert "provisional" in it["provisional"]["label"]


def test_customer_assistant_answers_from_own_visit_and_needs_confirmation(client, mgr):
    kavya = Api(client, "kavya@demo.tekqubit.in", "customer")
    r = kavya.ok("post", "/customer/assistant", {"question": "Why did my pickup change?"})
    assert r["intent"] == "pickup_change" and "Honda City" in r["vehicle"] and r["source"] in ("rules", "ai")
    r = kavya.ok("post", "/customer/assistant", {"question": "I need the car by noon. Can you help?"})
    act = next(a for a in r["actions"] if a["type"] == "confirm_deadline")
    assert act["time"] == "12:00"
    before = mgr.ok("get", f"/manager/ros/{r['ro_id']}")
    assert not before.get("requested_deadline")                           # nothing recorded without consent
    assert kavya.post(f"/customer/ros/{r['ro_id']}/deadline-request", {"time": "12:00", "confirm": False}).status_code == 422
    out = kavya.ok("post", f"/customer/ros/{r['ro_id']}/deadline-request", {"time": "12:00", "confirm": True})
    assert out["status"] in ("feasible_pending_approval", "conflict", "not_possible")
    case = next(d for d in cases(mgr) if d["family"] == "deadline_request")
    assert case["visit"]["customer"] == "Kavya Rao"
    if out["status"] == "feasible_pending_approval":
        p = next(p for p in mgr.ok("get", "/manager/plans") if case["id"] in p["disruption_ids"])
        mgr.ok("post", f"/manager/plans/{p['id']}/publish", {"reason": "customer asked for noon"})
        home = kavya.ok("get", "/customer/home")
        assert home["active_ros"][0]["requested_deadline_status"] == "confirmed"
    # another customer's data is never reachable
    neha = Api(client, "neha@demo.tekqubit.in", "customer")
    assert neha.post(f"/customer/ros/{r['ro_id']}/deadline-request", {"time": "12:00", "confirm": True}).status_code == 404


def test_registration_document_extracts_vin_with_evidence(mgr):
    import os
    from app.samples import make
    path = [p for p in make("/tmp/tq-samples") if "1053" in p][0]
    ro = next(r for r in mgr.ok("get", "/manager/appointments") if r.get("ro") == "RO-1053") \
        if isinstance(mgr.ok("get", "/manager/appointments"), list) else None
    ro_id = ro["ro_id"] if ro and ro.get("ro_id") else next(
        b["ro_id"] for b in mgr.ok("get", "/manager/board")["blocks"] if b["code"] == "J-103")
    with open(path, "rb") as fh:
        r = mgr.c.post(f"/api/manager/ros/{ro_id}/registration", files={"file": ("reg.pdf", fh, "application/pdf")},
                       headers=mgr.h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["vin"] == "MAT62EV19MLA1053X" and out["method"] == "pdf text layer"
    assert any(c["field"] == "VIN" and not c["match"] for c in out["checks"])  # mismatch surfaced, not auto-fixed
    assert os.path.exists(path)


def test_booking_respects_opening_hours_on_real_dates(neha):
    svc = next(s for s in neha.ok("get", "/catalog/services") if s["code"] == "OIL-SVC")
    d = dt.date.today()
    while d.weekday() != 6:
        d += dt.timedelta(days=1)
    closed = neha.ok("get", f"/customer/slots?date={d}&service_ids={svc['id']}")
    assert not any(s["available"] for s in closed) and "closed" in closed[0]["reason"].lower()
    mon = d + dt.timedelta(days=1)
    open_ = neha.ok("get", f"/customer/slots?date={mon}&service_ids={svc['id']}")
    assert any(s["available"] for s in open_)
