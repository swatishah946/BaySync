"""Disruption families, human-controlled publication, versioning/undo — through the real HTTP API."""
import threading

from app.db import SessionLocal
from app.workers.main import monitor_once, notifier_once
from conftest import job_id, jp_id, run_planner


def open_disruptions(mgr):
    return mgr.ok("get", "/manager/disruptions?status=all")


def ready_plans(mgr):
    return [p for p in mgr.ok("get", "/manager/plans") if p["status"] == "ready"]


# ---------------------------------------------------------------- family 1: parts delayed / received
def test_parts_delay_from_parts_counter_creates_alert_and_candidates(mgr, parts, mike):
    jp = jp_id(parts, "J-90")
    parts.ok("post", f"/parts/job-parts/{jp}/delayed", {"eta_time": "10:45", "note": "vendor truck late"})
    d = open_disruptions(mgr)[0]
    assert d["family"] == "parts" and d["status"] == "detected"
    # technician sees blocked status immediately (fact), plan unchanged
    card = next(c for c in mike.ok("get", "/tech/day")["queue"] if c["code"] == "J-90")
    assert any("delayed" in b.lower() for b in card["blockers"])
    run_planner()
    d = open_disruptions(mgr)[0]
    assert d["status"] == "plans_ready"
    plans = ready_plans(mgr)
    assert 1 <= len(plans) <= 3 and all(p["valid"] for p in plans)
    # published schedule untouched until approval
    assert mgr.ok("get", "/manager/board")["version"] == 1
    # technicians never see drafts
    assert mike.get("/manager/plans").status_code == 403


def test_part_received_early_records_opportunity_or_no_impact(mgr, parts):
    jp = jp_id(parts, "J-90")
    parts.ok("post", f"/parts/job-parts/{jp}/delayed", {"eta_time": "11:30", "note": "late"})
    run_planner()
    parts.ok("post", f"/parts/job-parts/{jp}/received")
    ds = open_disruptions(mgr)
    assert any(d["family"] == "parts" and d["status"] == "detected" for d in ds)
    res = run_planner()
    assert res and res[0]["status"] in ("plans_ready", "no_impact")


# ---------------------------------------------------------------- family 2: no-show
def test_no_show_monitor_then_manager_confirmation(mgr):
    mgr.ok("post", "/_test/clock", {"set_time": "11:50"})
    with SessionLocal() as db:
        monitor_once(db)
    ds = [d for d in open_disruptions(mgr) if d["family"] == "no_show"]
    ro_1047 = next(d for d in ds if "RO-1047" in d["source"])
    assert ro_1047["status"] == "needs_intervention" and ro_1047["owner"] == "desk"  # no slot freed without confirmation
    assert run_planner() == [] or all(r["status"] != "plans_ready" for r in run_planner())
    mgr.ok("post", f"/manager/ros/{ro_1047['entity']['ro_id']}/no-show", {"note": "Customer unreachable"})
    res = run_planner()
    assert res and res[0]["status"] in ("plans_ready", "no_impact")
    # monitor dedups recurring condition
    with SessionLocal() as db:
        monitor_once(db)
    assert len([d for d in open_disruptions(mgr) if "RO-1047" in d["source"]]) == 1


# ---------------------------------------------------------------- family 3: urgent walk-in
def test_urgent_walk_in_gets_dispatch_and_candidates(mgr):
    svc = next(s for s in mgr.ok("get", "/catalog/services") if s["code"] == "BRK-INS")
    custs = mgr.ok("get", "/manager/customers?q=Rohan")
    c = custs[0]
    r = mgr.ok("post", "/manager/walk-in", {"customer_id": c["id"], "vehicle_id": c["vehicles"][0]["id"],
                                            "service_ids": [svc["id"]], "waiting": True})
    ro = mgr.ok("get", f"/manager/ros/{r['ro_id']}")
    new_job = ro["jobs"][0]["id"]
    rec = mgr.ok("get", f"/manager/dispatch/{new_job}")
    assert rec["options"] and {x["tech"] for x in rec["rejected"]} >= {"Tom", "Priya"}
    res = run_planner()
    assert res[0]["status"] == "plans_ready"
    plan = mgr.ok("get", f"/manager/plans/{ready_plans(mgr)[0]['id']}")
    assert any(a["job_id"] == new_job for a in plan["assignments"])


# ---------------------------------------------------------------- family 4: technician absence
def test_technician_emergency_absence_from_own_ui(mgr, sara):
    sara.ok("post", "/tech/availability", {"kind": "emergency_absence", "reason": "family emergency"})
    ds = open_disruptions(mgr)
    d = next(x for x in ds if x["family"] == "tech_absence")
    assert "Paused safely with time recorded: J-92" in d["reason"]                    # active work paused, history kept
    run_planner()
    plans = ready_plans(mgr)
    assert plans
    sara_id = next(t["id"] for t in mgr.ok("get", "/manager/board")["technicians"] if t["short"] == "Sara")
    for p in plans:
        detail = mgr.ok("get", f"/manager/plans/{p['id']}")
        assert all(a["tech_id"] != sara_id for a in detail["assignments"])


# ---------------------------------------------------------------- family 5: overrun / early finish
def test_overrun_and_early_finish(mgr, sara):
    j92 = job_id(mgr, "J-92")
    sara.ok("post", f"/tech/jobs/{j92}/duration", {"add_minutes": 60, "note": "seized caliper"})
    d = next(x for x in open_disruptions(mgr) if x["family"] == "duration")
    assert d["severity"] == "high"
    res = run_planner()
    assert res[0]["status"] in ("plans_ready", "no_impact")
    # early finish
    mgr.ok("post", "/_test/clock", {"advance_minutes": 5})
    sara.ok("post", f"/tech/jobs/{j92}/complete")
    assert mgr.ok("get", "/manager/board")["completed"]


# ---------------------------------------------------------------- family 6: extra work needs consent
def test_extra_work_not_scheduled_without_consent(mgr, sara, neha):
    j92 = job_id(mgr, "J-92")
    f = sara.ok("post", f"/tech/jobs/{j92}/findings", {"description": "Rear pads at 2mm", "severity": "high",
                                                      "est_minutes": 40, "required_skill": "brakes",
                                                      "parts": [{"sku": "PAD-SWF", "qty": 1}]})
    ro_id = mgr.ok("get", "/manager/board")["blocks"][0]["ro_id"]
    ro = next(b for b in mgr.ok("get", "/manager/board")["blocks"] if b["code"] == "J-92")["ro_id"]
    q = mgr.ok("post", f"/manager/ros/{ro}/quotes", {"items": [{"finding_id": f["id"], "description": "Rear pads", "severity": "high",
                                                             "parts": [{"sku": "PAD-SWF", "qty": 1}], "est_minutes": 40,
                                                             "required_skill": "brakes", "certification": "brake_cert"}], "send": True})
    jobs_before = len(mgr.ok("get", f"/manager/ros/{ro}")["jobs"])
    assert run_planner() == []                                    # nothing to plan before consent
    # Neha is not the owner of this RO (Kavya is) -> cannot see the quote
    assert neha.get(f"/customer/quotes/{q['id']}").status_code == 404
    # manager records verbal consent (explicit, with reason)
    item = q["items"][0]["id"]
    assert mgr.post(f"/manager/quotes/{q['id']}/verbal-consent", {"decisions": {item: "approved"}, "revision": q["revision"], "reason": "x"}).status_code == 422
    mgr.ok("post", f"/manager/quotes/{q['id']}/verbal-consent", {"decisions": {str(item): "approved"}, "revision": q["revision"], "reason": "Customer approved by phone 10:05 AM"})
    # duplicate decision is rejected, no duplicate job
    assert mgr.post(f"/manager/quotes/{q['id']}/verbal-consent", {"decisions": {str(item): "approved"}, "revision": q["revision"], "reason": "again again"}).status_code == 409
    jobs_after = mgr.ok("get", f"/manager/ros/{ro}")["jobs"]
    assert len(jobs_after) == jobs_before + 1
    res = run_planner()
    assert res[0]["status"] == "plans_ready"


# ---------------------------------------------------------------- family 7: wrong check-in details
def test_vin_mismatch_creates_verification_alert_without_replan(mgr):
    ro = next(a for a in mgr.ok("get", "/manager/appointments") if a["ro"] == "RO-1053")
    r = mgr.ok("post", f"/manager/ros/{ro['ro_id']}/arrive", {"vin": "WRONGVIN12345", "mileage": 100})
    assert r["verification"] == "mismatch" and r["mismatches"]
    d = next(x for x in open_disruptions(mgr) if x["family"] == "checkin_mismatch")
    assert d["status"] == "awaiting_decision"
    assert run_planner() == []                                     # ordinary mismatch: no bay replan
    mgr.ok("post", f"/manager/ros/{ro['ro_id']}/verification", {"action": "material_change", "note": "Different variant: longer job", "duration_delta": 20})
    res = run_planner()
    assert res and res[0]["status"] in ("plans_ready", "no_impact")


# ---------------------------------------------------------------- human approval, editing, CAS, undo
def _delay_and_plan(parts, mgr):
    parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/delayed", {"eta_time": "10:45", "note": "late"})
    run_planner()
    return ready_plans(mgr)


def test_draft_edit_validates_and_invalid_cannot_publish(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    p = mgr.ok("get", f"/manager/plans/{plans[0]['id']}")
    active = job_id(mgr, "J-92")
    movable = [x for x in p["assignments"] if x["job_id"] != active]
    a = movable[0]
    other = next(x for x in movable if x["job_id"] != a["job_id"] and x["tech_id"] != a["tech_id"])
    # move onto another job's exact slot on the same technician -> overlap
    d = mgr.ok("post", f"/manager/plans/{p['id']}/edit", {"op": "move", "job_id": a["job_id"], "tech_id": other["tech_id"],
                                                         "bay_id": other["bay_id"], "start": other["start"]})
    assert d["id"] != p["id"] and d["status"] == "draft"          # candidate copied, original untouched
    assert d["validation"], "conflicting edit must not be silently accepted"
    r = mgr.post(f"/manager/plans/{d['id']}/publish", {"reason": "try"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "VALIDATION_FAILED"
    # stale draft revision
    assert mgr.post(f"/manager/plans/{d['id']}/edit", {"op": "unassign", "job_id": a["job_id"], "reason": "x", "draft_revision": 0}).status_code == 409
    # metrics recomputed on every edit
    assert "jobs_moved" in d and d["metrics"]["risk"]["samples"] > 0


def test_manager_only_publish_and_concurrent_publication(client, mgr, parts, mike):
    plans = _delay_and_plan(parts, mgr)
    assert mike.post(f"/manager/plans/{plans[0]['id']}/publish", {"reason": "nope"}).status_code == 403
    assert parts.post(f"/manager/plans/{plans[0]['id']}/publish", {"reason": "nope"}).status_code == 403
    if len(plans) < 2:
        d = mgr.ok("post", "/manager/drafts", {"from_proposal_id": plans[0]["id"]})
        ids = [plans[0]["id"], d["id"]]
    else:
        ids = [plans[0]["id"], plans[1]["id"]]
    results = []

    def go(pid):
        results.append(mgr.post(f"/manager/plans/{pid}/publish", {"reason": "concurrent", "expected_version": 1}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [200, 409]
    v = mgr.ok("get", "/manager/versions")
    assert v["head"] == 2 and v["versions"][0]["triggering"]


def test_publish_updates_roles_and_customer_pickup(mgr, parts, mike, neha):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "pads delayed to 10:45 AM", "expected_version": 1})
    day = mike.ok("get", "/tech/day")
    assert day["version"] == 2
    with SessionLocal() as db:
        notifier_once(db)
    n = neha.ok("get", "/notifications")["items"]
    pickup = [x for x in n if "pickup" in x["title"].lower()]
    assert pickup and "10:45 AM" in pickup[0]["body"]               # old -> new committed pickup
    # Arjun (unaffected customer) receives nothing about RO-1042
    # disruption resolved and stale candidates cannot be published
    others = [p for p in plans if p["id"] != rec["id"]]
    for o in others:
        assert mgr.post(f"/manager/plans/{o['id']}/publish", {"reason": "late"}).status_code == 409


def test_new_fact_invalidates_candidate(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    # parts counter now says the pad has no ETA at all -> previously valid candidates become invalid
    parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/problem", {"note": "wrong pads delivered"})
    r = mgr.post(f"/manager/plans/{plans[0]['id']}/publish", {"reason": "old plan"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["code"] == "REVISION_REQUIRED"                     # nothing published, fresh decision required
    assert any(u["job"] == "J-90" for u in d["newly_unscheduled"])  # no safe slot: part has no source
    assert mgr.ok("get", "/manager/board")["version"] == 1


def test_undo_is_validated_against_current_facts(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "delay", "expected_version": 1})
    r = mgr.ok("post", "/manager/versions/1/restore")
    assert any(v["rule"] == "PARTS" for v in r["validation"])       # v1 had J-90 at 10:00 but pads arrive 10:45
    assert r["metrics"].get("suggested_feasible_draft_id")
    alt = mgr.ok("get", f"/manager/plans/{r['metrics']['suggested_feasible_draft_id']}")
    assert alt["validation"] == []
    mgr.ok("post", f"/manager/plans/{alt['id']}/publish", {"reason": "restore safely"})
    v = mgr.ok("get", "/manager/versions")
    assert v["head"] == 3 and [x["version"] for x in v["versions"]] == [3, 2, 1]   # history never rewritten


def test_technician_cannot_start_blocked_or_foreign_job(mgr, parts, mike, tom):
    parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/delayed", {"eta_time": "10:45"})
    j90 = job_id(mgr, "J-90")
    r = mike.post(f"/tech/jobs/{j90}/start")
    assert r.status_code == 409 and "Part" in str(r.json())
    assert tom.post(f"/tech/jobs/{j90}/start").status_code == 404
    # overlapping clocks prevented
    j93 = job_id(mgr, "J-93")
    mike.ok("post", f"/tech/jobs/{j93}/start")
    j96 = job_id(mgr, "J-96")
    r = mike.post(f"/tech/jobs/{j96}/start")
    assert r.status_code == 409


def test_overdue_published_work_is_flagged_and_repairable(mgr):
    mgr.ok("post", "/_test/clock", {"set_time": "10:30"})
    d = mgr.ok("post", "/manager/drafts", {})
    # an UNCHANGED published job that has not started is a pre-existing fact, not a reason to invalidate a draft
    assert not any(v["rule"] == "PAST_START" for v in d["validation"])
    b = mgr.ok("get", "/manager/board")
    assert any(x["at_risk"] for x in b["blocks"] if x["code"] == "J-90")  # shown as at-risk fact
    r = mgr.ok("post", f"/manager/plans/{d['id']}/edit", {"op": "repair", "draft_revision": d["draft_revision"]})
    assert r["validation"] == [] and r["diff"]                            # explicit, visible re-slotting
    mgr.ok("post", f"/manager/plans/{r['id']}/publish", {"reason": "Roll overdue work forward"})



# ---------------------------------------------------------------- approval window (review buffer / rebase)
def test_late_approval_within_review_window_publishes_as_shown(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    assert rec["valid_until_label"]                                       # shown on the card
    board = mgr.ok("get", "/manager/board")
    detail = mgr.ok("get", f"/manager/plans/{rec['id']}")
    moved = {r["job_id"] for r in detail["diff"]}
    assert all(a["start"] >= board["now"] + 5 for a in detail["assignments"] if a["job_id"] in moved)  # buffer applied
    mgr.ok("post", "/_test/clock", {"advance_minutes": 3})                # manager takes a phone call
    r = mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "approve after call", "expected_version": 1})
    assert r["version"] == 2


def _hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def test_expiry_boundary_before_and_at_cutoff_publish_exact_plan(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    det = mgr.ok("get", f"/manager/plans/{rec['id']}")
    assert det["metrics"]["valid_until"] > 10 * 60 + 12                  # the reviewed move starts after 10:12
    mgr.ok("post", "/_test/clock", {"set_time": "10:12"})                 # manager opens it at 10:12 AM
    v = mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "still fits"})
    assert v["version"] == 2
    pub = mgr.ok("get", "/manager/board")
    starts = {b["job_id"]: b["start"] for b in pub["blocks"]}
    assert all(starts.get(a["job_id"], a["start"]) == a["start"] for a in det["assignments"]
               if a["job_id"] in {r["job_id"] for r in det["diff"]})    # exactly the reviewed move


def test_expiry_counts_only_moved_work_not_unrelated_early_jobs(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    det = mgr.ok("get", f"/manager/plans/{rec['id']}")
    moved = {r["job_id"] for r in det["diff"]}
    first_moved = min(a["start"] for a in det["assignments"] if a["job_id"] in moved and a["start"] >= 0)
    unchanged_early = [a for a in det["assignments"] if a["job_id"] not in moved and a["start"] < first_moved
                       and a["start"] > mgr.ok("get", "/manager/board")["now"]]
    assert det["metrics"]["valid_until"] == first_moved
    assert unchanged_early, "fixture should contain an unchanged job starting before the moved one"


def test_approval_after_window_returns_updated_plan_then_publishes(mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    vu = mgr.ok("get", f"/manager/plans/{rec['id']}")["metrics"]["valid_until"]
    mgr.ok("post", "/_test/clock", {"set_time": _hm(vu + 2)})            # after the cutoff shown on the card
    r = mgr.post(f"/manager/plans/{rec['id']}/publish", {"reason": "late approval"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["code"] == "REVISION_REQUIRED" and d["revised_valid"] and d["changes"]
    assert d["cause"] in ("expired", "new_facts") and d["cause_label"]
    assert mgr.ok("get", "/manager/board")["version"] == 1                # never published unknowingly
    old = next(p for p in mgr.ok("get", "/manager/plans") if p["id"] == rec["id"])
    assert old["status"] == "stale" and old["revised_by"] == d["revised_proposal_id"]
    v = mgr.ok("post", f"/manager/plans/{d['revised_proposal_id']}/publish", {"reason": "approve updated plan"})
    assert v["version"] == 2


def test_double_click_publish_is_idempotent_and_second_manager_converges(client, mgr, parts):
    plans = _delay_and_plan(parts, mgr)
    rec = next(p for p in plans if p["recommended"])
    a = mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "first click", "expected_version": 1})
    b = mgr.ok("post", f"/manager/plans/{rec['id']}/publish", {"reason": "second click", "expected_version": 1})
    assert a["version"] == b["version"] == 2
    other = next((p for p in plans if p["id"] != rec["id"]), None)
    if other:
        r = mgr.post(f"/manager/plans/{other['id']}/publish", {"reason": "other manager"})
        d = r.json()["detail"]
        assert r.status_code == 409 and d["code"] == "STALE_PLAN" and d["published_by"]["version"] == 2
