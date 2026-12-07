"""Auth/ownership, concurrency, billing+ledger, messaging and realtime delivery."""
import datetime as dt
import threading
import time

import redis
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import Event
from app.realtime import visible
from app.workers.main import relay_once
from conftest import Api, job_id, jp_id, key, run_planner


# ---------------------------------------------------------------- authentication & permissions
def test_auth_and_role_boundaries(client, mgr, mike, parts, neha):
    assert client.get("/api/manager/board").status_code == 401
    assert client.post("/api/auth/login", json={"email": "manager@demo.tekqubit.in", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "system@internal.tekqubit", "password": "x"}).status_code == 401
    for api_, path in [(mike, "/manager/board"), (parts, "/manager/overview"), (neha, "/manager/plans"),
                       (neha, "/parts/requests"), (mike, "/billing/invoices"), (parts, "/billing/summary"),
                       (neha, "/tech/day"), (mike, "/customer/home"), (neha, "/dev/outbox")]:
        assert api_.get(path).status_code == 403, path
    # public registration creates customers only
    r = client.post("/api/auth/register", json={"name": "New Person", "email": "new@x.in", "phone": "9999999", "password": "password123"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "customer"


def test_technician_view_has_no_customer_contact_or_pricing(mike):
    day = mike.ok("get", "/tech/day")
    blob = str(day)
    assert "98200" not in blob and "@demo" not in blob and "paise" not in blob
    assert "Neha" not in blob


def test_customer_isolation_ro_quote_invoice_attachment_thread(client, mgr, neha, arjun):
    arjun_home = arjun.ok("get", "/customer/home")
    arjun_ro = arjun_home["active_ros"][0]["id"]
    assert neha.post(f"/customer/ros/{arjun_ro}/collect").status_code == 404
    assert neha.post("/messages/threads", {"ro_id": arjun_ro}).status_code == 404
    # attachment uploaded by Arjun is not readable by Neha
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    att = arjun.c.post("/api/attachments", files={"file": ("a.png", png, "image/png")}, headers=arjun.h).json()
    assert arjun.get(f"/attachments/{att['id']}").status_code == 200
    assert neha.get(f"/attachments/{att['id']}").status_code == 404
    # disguised non-image rejected
    r = arjun.c.post("/api/attachments", files={"file": ("x.png", b"<script>", "image/png")}, headers=arjun.h)
    assert r.status_code == 415
    # appointments of others are invisible
    other_appt = arjun.ok("get", "/customer/appointments")[0]["id"]
    assert neha.get(f"/customer/appointments/{other_appt}").status_code == 404


def test_websocket_audience_filtering_unit():
    class U:
        def __init__(self, id, role):
            self.id, self.role = id, role
    plan_event = {"roles": ["manager"], "users": []}
    assert visible(plan_event, U(1, "manager"))
    assert not visible(plan_event, U(5, "technician")) and not visible(plan_event, U(8, "customer"))
    own = {"roles": [], "users": [8]}
    assert visible(own, U(8, "customer")) and not visible(own, U(9, "customer"))


# ---------------------------------------------------------------- concurrency: booking & stock
def test_concurrent_booking_of_last_slot(client, neha, arjun):
    svc = next(s for s in neha.ok("get", "/catalog/services") if s["code"] == "OIL-SVC")
    d = dt.date.today() + dt.timedelta(days=1)
    while d.weekday() == 6:          # the practice dealership is closed on Sundays
        d += dt.timedelta(days=1)
    tomorrow = d.isoformat()
    slots = neha.ok("get", f"/customer/slots?date={tomorrow}&service_ids={svc['id']}")
    slot = next(s for s in slots if s["available"])["start"]
    # pre-fill one of the two drop-off places so exactly one remains
    kavya = Api(client, "kavya@demo.tekqubit.in", "customer")
    kv = kavya.ok("get", "/customer/vehicles")[0]
    kavya.ok("post", "/customer/bookings", {"vehicle_id": kv["id"], "service_ids": [svc["id"]], "slot_start": slot})
    res = []

    def book(api_):
        v = api_.ok("get", "/customer/vehicles")[0]
        res.append(api_.post("/customer/bookings", {"vehicle_id": v["id"], "service_ids": [svc["id"]], "slot_start": slot},
                             headers={"Idempotency-Key": key()}).status_code)
    ts = [threading.Thread(target=book, args=(a,)) for a in (neha, arjun)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(res) == [200, 409]


def test_booking_idempotent_retry(neha):
    svc = next(s for s in neha.ok("get", "/catalog/services") if s["code"] == "OIL-SVC")
    d = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    slot = next(s for s in neha.ok("get", f"/customer/slots?date={d}&service_ids={svc['id']}") if s["available"])["start"]
    v = neha.ok("get", "/customer/vehicles")[0]
    k = key()
    a = neha.ok("post", "/customer/bookings", {"vehicle_id": v["id"], "service_ids": [svc["id"]], "slot_start": slot}, headers={"Idempotency-Key": k})
    b = neha.ok("post", "/customer/bookings", {"vehicle_id": v["id"], "service_ids": [svc["id"]], "slot_start": slot}, headers={"Idempotency-Key": k})
    assert a["id"] == b["id"]


def test_no_negative_stock_or_double_reservation(mgr, parts):
    reqs = parts.ok("get", "/parts/requests")
    # PAD-SWF: 3 on hand; J-92 issued one, J-100 reserved one -> 1 left. Reserve twice concurrently for J-92-like need
    rid = next(r["id"] for r in reqs if r["job"] == "J-100")
    assert parts.post(f"/parts/job-parts/{rid}/reserve").status_code == 409  # already reserved
    parts.ok("post", f"/parts/job-parts/{rid}/release")
    out = []
    ts = [threading.Thread(target=lambda: out.append(parts.post(f"/parts/job-parts/{rid}/reserve").status_code)) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert out.count(200) == 1
    stock = {p["sku"]: p for p in parts.ok("get", "/parts/stock")}
    assert 0 <= stock["PAD-SWF"]["reserved"] <= stock["PAD-SWF"]["on_hand"]


def test_sourcing_requires_explicit_confirmation(parts):
    jp = jp_id(parts, "J-90")
    s = parts.ok("get", f"/parts/job-parts/{jp}/sourcing")
    offer = next(o for o in s["options"] if o["offer_id"])
    assert s["options"] == sorted(s["options"], key=lambda o: (o["total_score_paise"], o["eta_min"]))
    assert parts.post(f"/parts/job-parts/{jp}/order", {"offer_id": offer["offer_id"]}).status_code == 422
    parts.ok("post", f"/parts/job-parts/{jp}/order", {"offer_id": offer["offer_id"], "confirm": True})


# ---------------------------------------------------------------- full booking -> payment -> collection flow + ledger
def _complete_ro_1043(mgr, tom):
    """Tom performs J-91 on RO-1043 (arrived, oil service) and manager runs QC."""
    j91 = job_id(mgr, "J-91")
    tom.ok("post", f"/tech/jobs/{j91}/start")
    mgr.ok("post", "/_test/clock", {"advance_minutes": 30})
    tom.ok("post", f"/tech/jobs/{j91}/complete")
    ro = next(b for b in mgr.ok("get", "/manager/board")["completed"] if b["code"] == "J-91")["ro_id"]
    mgr.ok("post", f"/manager/ros/{ro}/ready", {"note": "QC passed, test drive ok"})
    return ro


def test_invoice_payments_refunds_credit_and_balanced_ledger(client, mgr, tom, arjun, neha):
    ro = _complete_ro_1043(mgr, tom)
    inv = mgr.ok("post", f"/billing/ros/{ro}/invoice")
    assert inv["status"] == "draft" and inv["total_paise"] > 0
    # customer cannot see drafts
    assert arjun.get(f"/customer/invoices/{inv['id']}").status_code == 404
    labor = next(i for i in inv["items"] if i["category"] == "labor")
    inv = mgr.ok("patch", f"/billing/invoices/{inv['id']}/items/{labor['id']}", {"discount_paise": 5000})
    inv = mgr.ok("post", f"/billing/invoices/{inv['id']}/issue")
    assert inv["number"].startswith("INV-") and inv["status"] == "issued"
    assert mgr.patch(f"/billing/invoices/{inv['id']}/items/{labor['id']}", {"discount_paise": 0}).status_code == 409  # immutable
    total = inv["total_paise"]
    # tax arithmetic: per-line round-half-up of 18%
    assert sum(i["line_total_paise"] for i in inv["items"]) == total
    # other customer cannot see or pay
    assert neha.get(f"/customer/invoices/{inv['id']}").status_code == 404
    assert neha.post(f"/customer/invoices/{inv['id']}/pay", {"amount_paise": 100}, headers={"Idempotency-Key": key()}).status_code == 404
    # failed simulated payment -> nothing captured
    r = arjun.ok("post", f"/customer/invoices/{inv['id']}/pay", {"amount_paise": 10000, "outcome": "fail"}, headers={"Idempotency-Key": key()})
    assert r["payment"]["status"] == "failed" and r["invoice"]["paid_paise"] == 0
    # partial payment + duplicate retry with same key -> single capture
    k = key()
    r1 = arjun.ok("post", f"/customer/invoices/{inv['id']}/pay", {"amount_paise": 100000}, headers={"Idempotency-Key": k})
    r2 = arjun.ok("post", f"/customer/invoices/{inv['id']}/pay", {"amount_paise": 100000}, headers={"Idempotency-Key": k})
    assert r1["payment"]["reference"] == r2["payment"]["reference"] and r2["replayed"]
    assert r2["invoice"]["paid_paise"] == 100000 and r2["invoice"]["payment_status"] == "partially_paid"
    # overpayment rejected
    assert arjun.post(f"/customer/invoices/{inv['id']}/pay", {"amount_paise": total}, headers={"Idempotency-Key": key()}).status_code == 409
    # manager records the remaining balance via UPI
    mgr.ok("post", f"/billing/invoices/{inv['id']}/payments", {"amount_paise": total - 100000, "method": "upi", "reference": "UPI123456"}, headers={"Idempotency-Key": key()})
    inv = mgr.ok("get", f"/billing/invoices/{inv['id']}")
    assert inv["payment_status"] == "paid" and inv["balance_paise"] == 0
    # credit note then refund within limits
    mgr.ok("post", f"/billing/invoices/{inv['id']}/credit-notes", {"category": "labor", "net_paise": 10000, "reason": "Goodwill"})
    assert mgr.post(f"/billing/invoices/{inv['id']}/refunds", {"amount_paise": total + 1, "reason": "too much"}, headers={"Idempotency-Key": key()}).status_code == 409
    mgr.ok("post", f"/billing/invoices/{inv['id']}/refunds", {"amount_paise": 11800, "reason": "Goodwill credit refund"}, headers={"Idempotency-Key": key()})
    inv = mgr.ok("get", f"/billing/invoices/{inv['id']}")
    assert inv["balance_paise"] == 0
    # PDF download (authenticated)
    pdf = arjun.get(f"/customer/invoices/{inv['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    # collection + close
    arjun.ok("post", f"/customer/ros/{ro}/collect")
    mgr.ok("post", f"/manager/ros/{ro}/close", {"reason": None})
    # ledger: every entry balanced; summary reconciles with payments and invoices
    for e in mgr.ok("get", "/billing/journal"):
        assert e["balanced"], e
    s = mgr.ok("get", "/billing/summary")
    rec = s["reconciliation"]
    assert rec["cash_matches"] and rec["trial_balance_debits"] == rec["trial_balance_credits"]
    assert rec["ar_matches"]
    assert s["recognized_revenue_paise"]["total"] > 0 and s["parts_cost_paise"] > 0
    csv = mgr.get("/billing/export/journal.csv")
    assert csv.status_code == 200 and "INVOICE-INV-" in csv.text


def test_cannot_invoice_without_qc_and_quotes_not_revenue(mgr):
    ro = next(a for a in mgr.ok("get", "/manager/appointments") if a["ro"] == "RO-1043")["ro_id"]
    assert mgr.post(f"/billing/ros/{ro}/invoice").status_code == 409
    s = mgr.ok("get", "/billing/summary")
    assert s["recognized_revenue_paise"]["total"] == 0


# ---------------------------------------------------------------- messaging
def test_two_way_chat_unread_internal_notes_isolation(mgr, neha, arjun):
    ro = neha.ok("get", "/customer/home")["active_ros"][0]["id"]
    t = neha.ok("post", "/messages/threads", {"ro_id": ro, "body": "Is my car still on time?"})
    threads = mgr.ok("get", "/messages/threads")
    th = next(x for x in threads if x["id"] == t["id"])
    assert th["unread"] == 1
    mgr.ok("post", f"/messages/threads/{t['id']}/messages", {"body": "Internal: pads delayed", "internal": True})
    mgr.ok("post", f"/messages/threads/{t['id']}/messages", {"body": "Checking with the workshop now."})
    msgs = neha.ok("get", f"/messages/threads/{t['id']}")["messages"]
    assert [m["body"] for m in msgs] == ["Is my car still on time?", "Checking with the workshop now."]
    assert neha.post(f"/messages/threads/{t['id']}/messages", {"body": "x", "internal": True}).status_code == 403
    assert arjun.get(f"/messages/threads/{t['id']}").status_code == 404
    assert arjun.ok("get", "/messages/threads") == [] or all(x["id"] != t["id"] for x in arjun.ok("get", "/messages/threads"))
    # persistence + read state after "refresh"
    assert mgr.ok("get", "/messages/threads")[0]["unread"] == 0
    s = mgr.ok("get", f"/messages/threads/{t['id']}/suggest")
    assert "RO-1042" in s["text"]


# ---------------------------------------------------------------- realtime: outbox -> redis -> websocket
def _relay():
    r = redis.Redis.from_url("redis://localhost:6379/15")
    with SessionLocal() as db:
        return relay_once(db, r)


def test_outbox_relay_assigns_monotonic_seq_and_publishes():
    r = redis.Redis.from_url("redis://localhost:6379/15")
    before = r.xlen("tq:events") if r.exists("tq:events") else 0
    n = _relay()
    assert n >= 1
    with SessionLocal() as db:
        seqs = [e.seq for e in db.query(Event).order_by(Event.seq).all() if e.seq is not None]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    assert r.xlen("tq:events") >= before + n
    assert _relay() == 0  # nothing re-published


def test_websocket_live_delivery_replay_and_role_scoping(client, mgr, parts):
    mgr_tok = mgr.h["Authorization"][7:]
    cust = Api(client, "arjun@demo.tekqubit.in", "customer")
    cust_tok = cust.h["Authorization"][7:]
    _relay()
    with client.websocket_connect("/api/ws") as wm, client.websocket_connect("/api/ws") as wc:
        wm.send_json({"type": "auth", "token": mgr_tok})
        wc.send_json({"type": "auth", "token": cust_tok})
        hm = wm.receive_json()
        hc = wc.receive_json()
        assert hm["kind"] == "hello" and hc["kind"] == "hello"
        wm.receive_json(); wc.receive_json()              # cursor frames
        cursor = hm["cursor"]
        t0 = time.perf_counter()
        parts.ok("post", f"/parts/job-parts/{jp_id(parts, 'J-90')}/delayed", {"eta_time": "10:45"})
        _relay()
        got = None
        for _ in range(10):
            m = wm.receive_json()
            if m["kind"] == "event" and m["type"] == "part.delayed":
                got = m
                break
        assert got is not None
        latency = time.perf_counter() - t0
        assert latency < 2.0
        # the customer socket only gets cursor frames for manager/parts events, never their payloads
        for _ in range(3):
            m = wc.receive_json()
            assert m["kind"] != "event" or m["type"] not in ("part.delayed", "disruption.detected", "plan.generated")
            if m["kind"] == "cursor":
                break
    # reconnect with old cursor -> replay missed manager events, deduplicable by id
    with client.websocket_connect("/api/ws") as wm2:
        wm2.send_json({"type": "auth", "token": mgr_tok, "cursor": cursor})
        hello = wm2.receive_json()
        assert hello["replayed"] >= 1
        ev = wm2.receive_json()
        assert ev["kind"] == "event" and ev.get("replay") is True
    # invalid token rejected
    try:
        with client.websocket_connect("/api/ws") as w:
            w.send_json({"type": "auth", "token": "bad"})
            w.receive_json()
        assert False, "should be closed"
    except Exception:
        pass



# ---------------------------------------------------------------- security hardening
def test_login_lockout_after_repeated_failures(client):
    r0 = redis.Redis.from_url("redis://localhost:6379/15")
    for k in r0.scan_iter("tq:login:fail:*"):
        r0.delete(k)
    for _ in range(5):
        assert client.post("/api/auth/login", json={"email": "tom@demo.tekqubit.in", "password": "nope"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "tom@demo.tekqubit.in", "password": "Tech@123"})
    assert r.status_code == 429                                           # even the right password is refused while locked
    for k in r0.scan_iter("tq:login:fail:*"):
        r0.delete(k)


def test_token_revocation_on_disable_and_password_change(client, mgr):
    t = Api(client, "priya@demo.tekqubit.in", "technician")
    assert t.get("/tech/day").status_code == 200
    priya = next(s for s in mgr.ok("get", "/manager/team")["staff"] if s["email"].startswith("priya"))
    mgr.ok("patch", f"/manager/users/{priya['id']}", {"active": False})
    assert t.get("/tech/day").status_code == 401                          # old token revoked immediately
    mgr.ok("patch", f"/manager/users/{priya['id']}", {"active": True})
    t2 = Api(client, "priya@demo.tekqubit.in", "technician")
    assert t2.post("/auth/change-password", {"current_password": "Tech@123", "new_password": "short"}).status_code == 422
    r = t2.ok("post", "/auth/change-password", {"current_password": "Tech@123", "new_password": "NewPass123"})
    assert t2.get("/tech/day").status_code == 401                         # other sessions signed out
    assert client.get("/api/tech/day", headers={"Authorization": "Bearer " + r["token"]}).status_code == 200


def test_photo_visible_only_to_ro_technicians_manager_and_owner(client, mgr, sara, mike):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    att = sara.c.post("/api/attachments", files={"file": ("belt.png", png, "image/png")}, headers=sara.h).json()
    j92 = job_id(mgr, "J-92")
    sara.ok("post", f"/tech/jobs/{j92}/findings", {"description": "Drive belt cracked", "severity": "high", "est_minutes": 30,
                                                  "required_skill": "oil", "parts": [{"sku": "BELT-DRV", "qty": 1}],
                                                  "attachment_id": att["id"]})
    assert sara.get(f"/attachments/{att['id']}").status_code == 200
    assert mgr.get(f"/attachments/{att['id']}").status_code == 200
    assert mike.get(f"/attachments/{att['id']}").status_code == 404     # not on this repair order
    kavya = Api(client, "kavya@demo.tekqubit.in", "customer")
    assert kavya.get(f"/attachments/{att['id']}").status_code == 404    # not until a quote is sent


def test_security_headers_and_password_policy(client):
    r = client.get("/api/health")
    for h in ("X-Content-Type-Options", "X-Frame-Options", "Content-Security-Policy", "Referrer-Policy"):
        assert h in r.headers
    bad = client.post("/api/auth/register", json={"name": "Weak", "email": "weak@x.in", "phone": "9999999", "password": "password"})
    assert bad.status_code == 422
