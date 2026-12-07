"""Reproducible demo scenarios driven through the REAL HTTP API (no direct DB writes, no fake UI state).

Usage:
  python scripts/scenarios.py --api http://localhost:8000 <scenario>
Scenarios:
  reset            TEST HARNESS: rebuild practice data with the clock pinned at 09:40 (needs TQ_TEST_CLOCK=true)
  parts-delay      1. parts counter delays J-90 brake pads to 10:45 AM (canonical RO-1042)
  no-show          2. (test harness) move the test clock to 11:50 AM so the monitor flags RO-1047, then manager confirms
  walk-in          3. urgent walk-in brake inspection, customer waiting
  absence          4. Tom reports an emergency absence from his own portal
  overrun          5. Sara reports J-92 running +30 min; then an early finish on J-98 is shown by the board
  extra-work       6. Sara reports extra work -> manager quote -> Kavya approves digitally
  checkin          7. VIN mismatch at arrival of RO-1053 (verification alert, no replan)
  concurrent       parts delay + technician absence within the 2-3 s batching window
  dispatch         show ranked recommendations for unassigned J-105 (unqualified rejected)
  full-flow        booking -> arrival -> dispatch -> publish -> perform -> ready -> invoice -> pay -> collect
Every action is something a real user does in the UI; the script just calls the same endpoints.
"""
import argparse
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

API = "http://localhost:8000"
PW = {"manager": "Manager@123", "tech": "Tech@123", "parts": "Parts@123", "customer": "Customer@123"}


def call(path, body=None, tok=None, method=None, headers=None):
    req = urllib.request.Request(API + "/api" + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + tok} if tok else {}), **(headers or {})},
                                 method=method or ("POST" if body is not None else "GET"))
    try:
        return json.loads(urllib.request.urlopen(req).read() or "null")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method or 'POST'} {path} -> {e.code}: {e.read().decode()[:400]}")


def publish(pid, reason, tok):
    """Approve a plan the way the UI does: if facts changed, review the updated plan and approve that instead."""
    req = urllib.request.Request(API + f"/api/manager/plans/{pid}/publish", data=json.dumps({"reason": reason}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok}, method="POST")
    try:
        return json.loads(urllib.request.urlopen(req).read())
    except urllib.error.HTTPError as e:
        d = json.loads(e.read().decode()).get("detail", {})
        if e.code == 409 and isinstance(d, dict) and d.get("revised_proposal_id") and d.get("revised_valid"):
            print(f"   not published: {d.get('cause_label')} -> approving the reviewed update")
            return call(f"/manager/plans/{d['revised_proposal_id']}/publish", {"reason": reason + " (updated)"}, tok=tok)
        raise SystemExit(f"publish {pid} -> {e.code}: {d}")


def login(email, kind):
    return call("/auth/login", {"email": email, "password": PW[kind]})["token"]


def M():
    return login("manager@demo.tekqubit.in", "manager")


def board(m):
    return call("/manager/board", tok=m)


def job(m, code):
    b = board(m)
    return next(x for x in b["blocks"] + b["unassigned"] + b["completed"] if x["code"] == code)


def wait_plans(m, secs=15, family=None, ro_id=None):
    t = time.time()
    while time.time() - t < secs:
        ds = [d for d in call("/manager/disruptions?status=all", tok=m) if (family is None or d["family"] == family)
              and (ro_id is None or (d.get("entity") or {}).get("ro_id") == ro_id)]
        if ds and ds[0]["status"] not in ("detected", "analyzing"):
            print(f"  -> disruption '{ds[0]['family']}' status: {ds[0]['status']} ({time.time() - t:.1f}s)")
            for p in call("/manager/plans", tok=m):
                if p["status"] == "ready":
                    print(f"     candidate #{p['id']} {p['label']}{' [recommended]' if p['recommended'] else ''}: moved {p['jobs_moved']}, on-time {p['on_time']}, P(on-time) {p['on_time_prob']}")
            return
        time.sleep(0.5)
    print("  (worker not running? no analysis within timeout)")


def s_reset():
    call("/_test/reset", tok=M(), method="POST")
    print("Demo reset to 09:40 AM. Everyone is signed out.")


def s_parts_delay():
    m, p = M(), login("parts@demo.tekqubit.in", "parts")
    jp = next(r for r in call("/parts/requests", tok=p) if r["job"] == "J-90")
    call(f"/parts/job-parts/{jp['id']}/delayed", {"eta_time": "10:45", "note": "Vendor truck delayed"}, tok=p)
    print("Parts counter: J-90 Tucson pads delayed to 10:45 AM. Mike's card shows blocked; manager gets alert.")
    wait_plans(m)


def s_no_show():
    m = M()
    call("/_test/clock", {"set_time": "11:50"}, tok=m)
    print("Demo clock -> 11:50 AM. Waiting for the arrival monitor (MONITOR_INTERVAL_S)…")
    for _ in range(30):
        ds = [d for d in call("/manager/disruptions", tok=m) if d["family"] == "no_show"]
        ds.sort(key=lambda d: "RO-1047" not in d["source"])
        if ds:
            d = ds[0]
            print(f"  monitor: {d['reason']}")
            call(f"/manager/ros/{d['entity']['ro_id']}/no-show", {"note": "Customer unreachable by phone"}, tok=m)
            print("  manager confirmed no-show -> slot freed, planner looks for ready work to advance")
            wait_plans(m, family="no_show", ro_id=d["entity"]["ro_id"])
            return
        time.sleep(1)
    print("  no suspected no-show yet")


def s_walk_in():
    m = M()
    svc = next(s for s in call("/catalog/services", tok=m) if s["code"] == "BRK-INS")
    c = call("/manager/customers?q=Rohan", tok=m)[0]
    r = call("/manager/walk-in", {"customer_id": c["id"], "vehicle_id": c["vehicles"][0]["id"], "service_ids": [svc["id"]],
                                 "waiting": True, "concerns": "Pulling to one side when braking"}, tok=m)
    print(f"Urgent walk-in {r['number']} created (customer waiting).")
    wait_plans(m)


def s_absence():
    m, t = M(), login("tom@demo.tekqubit.in", "tech")
    call("/tech/availability", {"kind": "emergency_absence", "until_min": 15 * 60, "reason": "Family emergency"}, tok=t)
    print("Tom reported an emergency absence until 03:00 PM from his portal.")
    wait_plans(m)


def s_overrun():
    m, s = M(), login("sara@demo.tekqubit.in", "tech")
    j = job(m, "J-92")
    call(f"/tech/jobs/{j['job_id']}/duration", {"add_minutes": 30, "note": "Seized caliper bolt"}, tok=s)
    print("Sara: J-92 running +30 min.")
    wait_plans(m)


def s_extra_work():
    m, s = M(), login("sara@demo.tekqubit.in", "tech")
    j = job(m, "J-92")
    f = call(f"/tech/jobs/{j['job_id']}/findings", {"description": "Front brake rotors scored below minimum thickness", "severity": "high",
                                                   "est_minutes": 40, "required_skill": "brakes", "parts": []}, tok=s)
    print(f"Sara reported finding #{f['id']} on J-92 (RO-1044, Kavya). Manager notified.")
    q = call(f"/manager/ros/{j['ro_id']}/quotes", {"items": [{"finding_id": f["id"], "description": "Replace front brake rotors", "severity": "high",
                                                              "parts": [], "est_minutes": 40, "required_skill": "brakes",
                                                              "certification": "brake_cert"}], "send": True}, tok=m)
    print(f"Manager sent quote #{q['id']} (rev {q['revision']}, {q['total_paise'] / 100:.2f} INR). Not schedulable yet.")
    k = login("kavya@demo.tekqubit.in", "customer")
    call(f"/customer/quotes/{q['id']}/decision", {"decisions": {str(i["id"]): "approved" for i in q["items"]}, "revision": q["revision"]},
         tok=k, headers={"Idempotency-Key": uuid.uuid4().hex})
    print("Kavya approved digitally -> authorized job created -> planner runs.")
    wait_plans(m)


def s_checkin():
    m = M()
    ro = next(a for a in call("/manager/appointments", tok=m) if a["ro"] == "RO-1053")
    r = call(f"/manager/ros/{ro['ro_id']}/arrive", {"vin": "MAT62EV19MLA1053X", "mileage": 15100}, tok=m)
    print(f"RO-1053 arrived with mismatches: {r['mismatches']} -> verification alert (no bay replan).")


def s_concurrent():
    m, p, t = M(), login("parts@demo.tekqubit.in", "parts"), login("tom@demo.tekqubit.in", "tech")
    jp = next(r for r in call("/parts/requests", tok=p) if r["job"] == "J-90")
    call(f"/parts/job-parts/{jp['id']}/delayed", {"eta_time": "10:45"}, tok=p)
    call("/tech/availability", {"kind": "emergency_absence", "until_min": 13 * 60, "reason": "Unwell"}, tok=t)
    print("Parts delay + Tom absence reported within one batching window -> one combined analysis.")
    wait_plans(m)


def s_dispatch():
    m = M()
    j = job(m, "J-105")
    r = call(f"/manager/dispatch/{j['job_id']}", tok=m)
    for o in r["options"]:
        print(f"  #{o['rank']} {o['summary']}  score={o['score']}")
    for x in r["rejected"]:
        print(f"  rejected {x['tech']}: {x['reason']}")


def s_full_flow():
    m = M()
    n = login("neha@demo.tekqubit.in", "customer")
    svc = next(s for s in call("/catalog/services", tok=n) if s["code"] == "OIL-SVC")
    v = call("/customer/vehicles", tok=n)[0]
    date = call("/clock", tok=n)["date"]
    slot = next(s for s in call(f"/customer/slots?date={date}&service_ids={svc['id']}", tok=n) if s["available"])
    a = call("/customer/bookings", {"vehicle_id": v["id"], "service_ids": [svc["id"]], "slot_start": slot["start"], "waiting": True},
             tok=n, headers={"Idempotency-Key": uuid.uuid4().hex})
    print(f"1 booked {a['ro']} at {a['slot']}")
    call(f"/customer/appointments/{a['id']}/precheck", {"mileage": v["mileage"] + 120, "vin": v["vin"]}, tok=n)
    from zoneinfo import ZoneInfo
    local = dt.datetime.fromisoformat(slot["start"]).astimezone(ZoneInfo(call("/clock", tok=n)["timezone"]))
    call("/_test/clock", {"set_time": local.strftime("%H:%M")}, tok=m)
    call(f"/manager/ros/{a['ro_id']}/arrive", {"vin": v["vin"], "mileage": v["mileage"] + 120}, tok=m)
    print("2 pre-checked, clock moved to slot, vehicle verified & arrived")
    ro = call(f"/manager/ros/{a['ro_id']}", tok=m)
    jid = ro["jobs"][0]["id"]
    rec = call(f"/manager/dispatch/{jid}", tok=m)["options"][0]
    d = call(f"/manager/dispatch/{jid}/draft", {"tech_id": rec["tech_id"], "bay_id": rec["bay_id"], "start": rec["start"]}, tok=m)
    if d["validation"]:
        raise SystemExit(f"draft invalid: {d['validation']}")
    publish(d["id"], f"Dispatch {ro['jobs'][0]['code']} to {rec['tech']}", m)
    print(f"3 dispatched to {rec['tech']} at {rec['start_label']} and published")
    tech_email = rec["tech"].lower() + "@demo.tekqubit.in"
    t = login(tech_email, "tech")
    cur = call("/tech/day", tok=t)["current"]
    if cur:  # the technician finishes what they are clocked on first
        call(f"/tech/jobs/{cur['id']}/complete", tok=t, method="POST")
        print(f"  {rec['tech']} completed {cur['code']} first")
    call(f"/tech/jobs/{jid}/start", tok=t, method="POST")
    call("/_test/clock", {"advance_minutes": 30}, tok=m)
    call(f"/tech/jobs/{jid}/complete", tok=t, method="POST")
    print("4 technician started and completed the job")
    call(f"/manager/ros/{a['ro_id']}/ready", {"note": "QC passed"}, tok=m)
    inv = call(f"/billing/ros/{a['ro_id']}/invoice", tok=m, method="POST")
    inv = call(f"/billing/invoices/{inv['id']}/issue", tok=m, method="POST")
    print(f"5 ready; invoice {inv['number']} issued, total {inv['total_paise'] / 100:.2f} INR")
    r = call(f"/customer/invoices/{inv['id']}/pay", {"amount_paise": inv["total_paise"]}, tok=n, headers={"Idempotency-Key": uuid.uuid4().hex})
    print(f"6 paid via simulator: {r['payment']['reference']} -> {r['invoice']['payment_status']}")
    call(f"/customer/ros/{a['ro_id']}/collect", tok=n, method="POST")
    call(f"/manager/ros/{a['ro_id']}/close", {"reason": None}, tok=m)
    s = call("/billing/summary", tok=m)
    print(f"7 collected & closed. Ledger balanced: {s['reconciliation']['trial_balance_debits'] == s['reconciliation']['trial_balance_credits']}, cash reconciled: {s['reconciliation']['cash_matches']}")


S = {"reset": s_reset, "parts-delay": s_parts_delay, "no-show": s_no_show, "walk-in": s_walk_in, "absence": s_absence,
     "overrun": s_overrun, "extra-work": s_extra_work, "checkin": s_checkin, "concurrent": s_concurrent,
     "dispatch": s_dispatch, "full-flow": s_full_flow}

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default=API)
    ap.add_argument("scenario", choices=sorted(S))
    a = ap.parse_args()
    API = a.api.rstrip("/")
    S[a.scenario]()
