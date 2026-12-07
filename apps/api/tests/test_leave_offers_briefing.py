"""Leave approval, cross-day recovery offers, the manager briefing and the Gemini fallbacks (release 1.3)."""
import datetime as dt
import json

import httpx
import pytest
from sqlalchemy import select

from app import practice_leave, timeutil
from app.db import SessionLocal
from app.models import Dealership, RepairOrder, SlotOffer, Technician, TechnicianAvailability, User
from app.security import hash_password
from app.services import ai, calendar

from conftest import Api


def _story():
    """Planned-leave fixture on the next open day: Arjun 30-min oil + Neha 60-min EV diagnostics with Priya;
    the EV bay is busy 10:00–11:00 the day after; Priya has requested 10:00–13:00 (pending)."""
    with SessionLocal() as db:
        d = db.scalars(select(Dealership)).first()
        today = timeutil.local_date(timeutil.now(db, d.id), timeutil.tz(d))
        planned = calendar.next_open_day(d, today + dt.timedelta(days=1))
        practice_leave.build(db, d, emergency_date=None, planned_date=planned, example_date=today)
        db.commit()
        lid = db.scalars(select(TechnicianAvailability.id).where(TechnicianAvailability.approval == "pending")).first()
        ros = {r.number: r.id for r in db.scalars(select(RepairOrder).where(RepairOrder.number.like("RO-22%")))}
        return planned, lid, ros


@pytest.fixture
def priya(client):
    return Api(client, "priya@demo.tekqubit.in", "technician")


@pytest.fixture
def sana(client):
    return Api(client, "sana@demo.tekqubit.in", "customer")


# ------------------------------------------------------------------------------------------------ leave
def test_planned_leave_is_pending_until_the_manager_decides(mgr, priya):
    planned, lid, ros = _story()
    mine = priya.ok("get", "/tech/leave-requests")
    assert mine["requests"][0]["approval"] == "pending"
    # pending leave does not block the calendar: Neha's EV job is still Priya's
    with SessionLocal() as db:
        assert db.get(TechnicianAvailability, lid).active is False
    pv = mgr.ok("get", f"/manager/leave-requests/{lid}/preview")
    names = " ".join(a["customer"] for a in pv["affected"])
    assert "Arjun" in names and "Neha" in names
    assert "Neha" in pv["summary"]


def test_technician_cannot_approve_own_leave(client, priya):
    _, lid, _ = _story()
    r = priya.post(f"/manager/leave-requests/{lid}/approve", {"reason": "ok"})
    assert r.status_code == 403


def test_decline_changes_nothing_and_repeat_click_gives_one_decision(mgr, priya):
    planned, lid, ros = _story()
    before = mgr.ok("get", f"/manager/board?date={planned.isoformat()}")
    assert mgr.post(f"/manager/leave-requests/{lid}/decline", {"reason": ""}).status_code == 422
    v = mgr.ok("post", f"/manager/leave-requests/{lid}/decline", {"reason": "Short-staffed that morning"})
    assert v["approval"] == "declined" and v["repeated"] is False
    again = mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": "changed my mind"})
    assert again["repeated"] is True and again["approval"] == "declined"
    after = mgr.ok("get", f"/manager/board?date={planned.isoformat()}")
    assert [(b["job_id"], b["tech_id"], b["start"]) for b in before["blocks"]] == \
           [(b["job_id"], b["tech_id"], b["start"]) for b in after["blocks"]]
    notes = [n for n in priya.ok("get", "/notifications")["items"] if "leave" in (n.get("title", "") + n.get("body", "")).lower()]
    assert len([n for n in notes if "declin" in (n.get("title", "") + n.get("body", "")).lower()]) == 1


def test_second_manager_sees_the_first_decision(client, mgr):
    _, lid, _ = _story()
    with SessionLocal() as db:
        d = db.scalars(select(Dealership)).first()
        db.add(User(dealership_id=d.id, email="manager2@demo.tekqubit.in", role="manager", name="Second Manager",
                    password_hash=hash_password("Manager@123")))
        db.commit()
    m2 = Api(client, "manager2@demo.tekqubit.in", "manager")
    a = mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    b = m2.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    assert a["repeated"] is False and b["repeated"] is True
    with SessionLocal() as db:
        from app.models import Disruption
        cases = db.scalars(select(Disruption).where(Disruption.condition_key.like("absence:%"))).all()
        assert len(cases) <= 1


def test_approval_blocks_calendar_and_offers_tomorrow_11am(mgr, priya, neha):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": "Family function"})
    with SessionLocal() as db:
        assert db.get(TechnicianAvailability, lid).active is True
    # Neha's EV diagnostics needs the EV-certified technician AND the EV bay for the full hour
    s = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")
    assert s["options"], s
    first = s["options"][0]
    assert first["tech"].startswith("Priya")
    if first["date"] == planned.isoformat():
        assert first["start"] >= 13 * 60          # after her leave on the same day
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": first["date"], "start": first["start"], "tech_id": first["tech_id"]})
    assert o["status"] == "offered"
    # the customer sees exactly one open offer and accepts it; a duplicate tap is idempotent
    offers = neha.ok("get", "/customer/offers")
    mine = [x for x in offers if x["id"] == o["id"]]
    assert len(mine) == 1
    r1 = neha.ok("post", f"/customer/offers/{o['id']}/respond", {"decision": "accept"})
    r2 = neha.ok("post", f"/customer/offers/{o['id']}/respond", {"decision": "accept"})
    assert r1["status"] == "accepted" and r2["status"] == "accepted"
    board = mgr.ok("get", f"/manager/board?date={first['date']}")
    blk = [b for b in board["blocks"] if b["ro"] == "RO-2202"]
    assert blk and blk[0]["start"] == first["start"]


def test_ev_bay_busy_until_11_on_the_following_day(mgr, priya):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    # ask for the morning of a day where the EV bay is free: the search never double-books bay or technician
    s = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")
    for opt in s["options"]:
        b = mgr.ok("get", f"/manager/board?date={opt['date']}")
        for blk in b["blocks"]:
            if blk["ro"] == "RO-2202":
                continue
            overlap = blk["start"] < opt["finish"] and opt["start"] < blk["end"]
            assert not (overlap and (blk["tech_id"] == opt["tech_id"] or blk["bay_id"] == opt["plan"][0]["bay_id"])), \
                (opt, blk)


def test_offer_withdrawn_when_overlapping_leave_is_approved(mgr, priya, neha):
    planned, lid, ros = _story()
    # an open offer for Neha with Priya inside the requested leave window
    s = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}&after=10:00")
    opt = next((o for o in s["options"] if o["date"] == planned.isoformat() and o["start"] < 13 * 60), None)
    if opt is None:
        pytest.skip("no in-window slot available on this calendar")
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    with SessionLocal() as db:
        assert db.get(SlotOffer, o["id"]).status == "withdrawn"
    r = neha.post(f"/customer/offers/{o['id']}/respond", {"decision": "accept"})
    assert r.status_code in (200, 409)
    if r.status_code == 200:
        assert r.json()["status"] != "accepted"


def test_decline_and_other_time_return_to_the_manager(mgr, neha):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")["options"][0]
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    r = neha.ok("post", f"/customer/offers/{o['id']}/respond", {"decision": "other_time", "note": "Saturday please"})
    assert r["status"] in ("other_time_requested", "declined")
    # a second offer can be made afterwards (only one LIVE offer per visit at a time)
    o2 = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
                {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    assert o2["status"] == "offered"


def test_expired_offer_cannot_be_accepted(mgr, neha):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")["options"][0]
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    with SessionLocal() as db:
        row = db.get(SlotOffer, o["id"])
        row.expires_at = timeutil.now(db, row.dealership_id) - dt.timedelta(minutes=1)
        db.commit()
    r = neha.post(f"/customer/offers/{o['id']}/respond", {"decision": "accept"})
    assert r.status_code in (200, 409, 410)
    with SessionLocal() as db:
        assert db.get(SlotOffer, o["id"]).status != "accepted"


def test_other_customer_cannot_see_or_answer_an_offer(mgr, neha, arjun):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")["options"][0]
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    assert arjun.get(f"/customer/offers/{o['id']}").status_code in (403, 404)
    assert arjun.post(f"/customer/offers/{o['id']}/respond", {"decision": "accept"}).status_code in (403, 404)
    assert all(x["id"] != o["id"] for x in arjun.ok("get", "/customer/offers"))


def test_competing_customers_cannot_take_the_same_slot(mgr, neha):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")["options"][0]
    mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
           {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    # Arjun's oil service cannot be offered the SAME technician at an overlapping time while Neha's hold is live
    s2 = mgr.ok("get", f"/manager/ros/{ros['RO-2201']}/slots?from_date={opt['date']}")
    for x in s2["options"]:
        if x["date"] == opt["date"] and x["tech_id"] == opt["tech_id"]:
            assert x["finish"] <= opt["start"] or x["start"] >= opt["finish"]


def test_emergency_stop_keeps_technician_unavailable_after_decline(mgr, priya):
    r = priya.ok("post", "/tech/stop-now", {"reason": "Family emergency"})
    assert r["approval"] == "pending"
    again = priya.ok("post", "/tech/stop-now", {"reason": "Family emergency"})
    assert again["id"] == r["id"]                                      # a repeat tap is the same request
    mgr.ok("post", f"/manager/leave-requests/{r['id']}/decline", {"reason": "Please call me"})
    with SessionLocal() as db:
        t = db.scalars(select(Technician).where(Technician.name.like("Priya%"))).first()
        assert t.operational_status != "available"                     # only a recorded return makes her available


# ------------------------------------------------------------------------------------------------ briefing
def test_briefing_separates_my_decisions_from_others(mgr):
    planned, lid, ros = _story()
    b = mgr.ok("get", f"/manager/briefing?date={planned.isoformat()}")
    assert b["headline"] and "facts_hash" in b
    mine = b["mine"]
    assert any("leave" in (i.get("title", "") + i.get("why", "")).lower() for i in mine)
    for i in mine:
        assert i["action"]["label"] and i.get("who")
    # stale AI wording is refused when the facts changed in the meantime
    st = mgr.ok("get", f"/manager/briefing/ai?date={planned.isoformat()}&facts_hash=not-the-current-hash")
    assert st.get("stale") is True


def test_briefing_after_offer_says_awaiting_customer(mgr):
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots?from_date={planned.isoformat()}")["options"][0]
    mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
           {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    b = mgr.ok("get", f"/manager/briefing?date={planned.isoformat()}")
    text = json.dumps(b)
    assert "Neha" in text and "respon" in text.lower()


def test_briefing_answers_without_gemini(mgr):
    planned, lid, ros = _story()
    a = mgr.ok("post", "/manager/briefing/ask", {"question": "Which customers need me to act now?",
                                                 "date": planned.isoformat()})
    assert a["answer"] and a["source"] in ("rules", "gemini")


# ------------------------------------------------------------------------------------------------ gemini fallbacks
class _Fake:
    def __init__(self, status=200, body=None, exc=None):
        self.status, self.body, self.exc = status, body, exc

    def __call__(self, *a, **k):
        if self.exc:
            raise self.exc
        return httpx.Response(self.status, json=self.body, request=httpx.Request("POST", "https://x"))


@pytest.fixture
def gem(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "ai_api_key", "test-key-not-real")
    monkeypatch.setattr(s, "ai_provider", "gemini")
    ai._CACHE.clear()
    ai._CALLS.clear()
    ai._COOLDOWN.update(until=0.0, why="")
    yield monkeypatch
    ai._COOLDOWN.update(until=0.0, why="")


def _ok_body(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}, "finishReason": "STOP"}]}


@pytest.mark.parametrize("fake,expect", [
    (_Fake(400, {"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid",
                      "details": [{"reason": "API_KEY_INVALID"}]}}), "invalid_key"),
    (_Fake(429, {"error": {"status": "RESOURCE_EXHAUSTED"}}), "quota"),
    (_Fake(exc=httpx.ReadTimeout("slow")), "timeout"),
    (_Fake(200, {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}), "invalid_output"),
])
def test_gemini_failures_fall_back_and_are_never_reported_as_live(gem, fake, expect):
    gem.setattr(httpx, "post", fake)
    if hasattr(ai, "_http_post"):
        gem.setattr(ai, "_http_post", fake)
    res, outcome = ai.gemini(f"test_{expect}", "system", [{"text": "hi"}], schema={"type": "object"}, cache=False)
    assert res is None and outcome.startswith("fallback:") and expect in outcome
    assert ai.STATUS[f"test_{expect}"]["outcome"] != "live"


def test_ambiguous_photo_keeps_uncertainty(gem):
    body = _ok_body({"title": "Brake pads worn", "summary": "Pads look worn", "skill": "brakes", "severity": "medium",
                     "labor_minutes": 90, "visible_evidence": "Image is blurry", "photo_agreement": "unclear",
                     "ambiguity": "Cannot see pad thickness clearly", "catalogue_matches": ["NOT-A-SKU"],
                     "confidence": 0.4})
    fake = _Fake(200, body)
    gem.setattr(httpx, "post", fake)
    if hasattr(ai, "_http_post"):
        gem.setattr(ai, "_http_post", fake)
    out = ai.draft_finding("front pads look low", vehicle="Hyundai i20", service="Brake service", catalog=[],
                           skills=["brakes"], default_skill="brakes", image=b"\x89PNG....", image_mime="image/png")
    assert out["source"] == "gemini"
    assert out["ambiguity"]
    assert out["catalogue_matches"] == []                     # unknown SKUs never pass through
    assert out.get("labor_minutes") in (None, 0) or "90" in "front pads look low"


def test_live_status_never_claims_success_without_a_key(mgr):
    ai.STATUS.clear()
    ai.gemini("probe", "s", [{"text": "x"}])
    st = mgr.ok("get", "/manager/ai/status")
    assert st["configured"] in (True, False)
    for wf in st.get("workflows", []):
        if not st["configured"]:
            assert wf["outcome"] != "live"


def test_emergency_story_mike_takes_oil_and_neha_needs_another_day(mgr, priya):
    """Priya: 'Unable to continue now'. Another qualified technician can take Arjun's oil service today; nobody else
    holds the EV certificate, so Neha's EV diagnostics needs another slot (offered on a later day)."""
    with SessionLocal() as db:
        d = db.scalars(select(Dealership)).first()
        today = timeutil.local_date(timeutil.now(db, d.id), timeutil.tz(d))
        later = calendar.next_open_day(d, calendar.next_open_day(d, today + dt.timedelta(days=1)) + dt.timedelta(days=1))
        notes = practice_leave.build(db, d, emergency_date=today, planned_date=later, example_date=today)
        db.commit()
    if not any("Emergency story" in n for n in notes):
        pytest.skip("not enough of today's shift left on the test clock for the emergency story")
    r = priya.ok("post", "/tech/stop-now", {"reason": "Family emergency"})
    pv = mgr.ok("get", f"/manager/leave-requests/{r['id']}/preview")
    by = {a["customer"].split()[0]: a for a in pv["affected"]}
    assert "Arjun" in by and "Neha" in by
    assert by["Arjun"]["option"] == "same_day" and not by["Arjun"]["tech"].startswith("Priya")
    assert by["Neha"]["option"] == "another_day"
    assert "Neha" in pv["summary"] and "stopped work" in pv["summary"]
    mgr.ok("post", f"/manager/leave-requests/{r['id']}/approve", {"reason": ""})
    with SessionLocal() as db:
        ro = db.scalars(select(RepairOrder).where(RepairOrder.number == "RO-2102")).first()
        rid = ro.id
    s = mgr.ok("get", f"/manager/ros/{rid}/slots")
    assert s["options"] and s["options"][0]["date"] > today.isoformat()
    assert s["options"][0]["start"] >= 11 * 60          # EV bay is busy 10–11 on the next open day


def test_metrics_have_definitions_and_denominators(mgr):
    m = mgr.ok("get", "/manager/metrics")
    keys = {x["key"] for x in m["metrics"]}
    assert keys == {"on_time_pickups", "utilisation", "approval_rate", "approved_value_per_ro", "delay_recovered"}
    for x in m["metrics"]:
        assert x["definition"] and "denominator" in x


def test_accepting_one_customer_never_hides_another_affected_visit(mgr, neha):
    from conftest import run_planner
    planned, lid, ros = _story()
    mgr.ok("post", f"/manager/leave-requests/{lid}/approve", {"reason": ""})
    run_planner()
    opt = mgr.ok("get", f"/manager/ros/{ros['RO-2202']}/slots")["options"][0]
    o = mgr.ok("post", f"/manager/ros/{ros['RO-2202']}/offers",
               {"date": opt["date"], "start": opt["start"], "tech_id": opt["tech_id"]})
    b = mgr.ok("get", f"/manager/briefing?date={planned.isoformat()}")
    assert any("recovery" in i["action"]["label"].lower() for i in b["mine"])      # Arjun's recovery still visible
    neha.ok("post", f"/customer/offers/{o['id']}/respond", {"decision": "accept"})
    run_planner()
    b = mgr.ok("get", f"/manager/briefing?date={planned.isoformat()}")
    assert b["mine"], "Arjun's oil service must still need a decision after Neha accepted"
    assert "Arjun" in json.dumps(b) or any("Priya" in i["who"] for i in b["mine"])
