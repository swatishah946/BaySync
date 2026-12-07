"""'What needs my attention?' — the manager briefing.

Stage 1 (backend, authoritative): compute every item from workshop records — who, why, who acts next, the one
exact action (a validated in-app destination), and when (a real deadline or a clear status).
Stage 2 (optional): Gemini rewrites the explanations. It can only reword items that stage 1 produced; unknown item
keys and any new numbers are rejected, and the backend wording is always available as the fallback.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..models import (Dealership, Disruption, Finding, Job, Quote, RepairOrder, ScheduleVersion, SlotOffer,
                      Technician, TechnicianAvailability, User)
from ..scheduling.core import fmt_min
from . import chat_facts, ai, board, people, state
from . import disruptions as dsvc
from . import leave as lsvc

OWNER = {"manager": "You", "customer": "Customer", "parts": "Parts counter", "technician": "Technician",
         "desk": "You (service desk)"}


def _first(name: str | None) -> str:
    return (name or "").split(" ")[0]


def build(db: Session, user: User, date: dt.date | None = None) -> dict:
    did = user.dealership_id
    d = db.get(Dealership, did)
    zone = timeutil.tz(d)
    now = timeutil.now(db, did)
    today = timeutil.local_date(now, zone)
    date = date or today
    version, ver = state.published(db, did, date)
    items: list[dict] = []
    by_ro: dict[int, dict] = {}

    def add(item: dict):
        ro = item["refs"].get("ro_id")
        if ro and ro in by_ro:                       # group duplicate alerts for the same visit
            prev = by_ro[ro]
            prev["also"].append(item["headline"])
            if _rank(item) < _rank(prev):           # keep the most urgent action as the visible one
                for k in ("headline", "why", "owner", "action", "when", "deadline_iso"):
                    prev[k], item[k] = item[k], prev[k]
            prev["refs"].update({k: v for k, v in item["refs"].items() if v})
            return
        item.setdefault("also", [])
        items.append(item)
        if ro:
            by_ro[ro] = item

    # 1) leave requests waiting for a decision (any date from today)
    for av in lsvc.pending(db, did):
        if av.date < today:
            continue
        try:
            pv = lsvc.preview(db, user, av.id)
        except Exception:  # noqa: BLE001
            pv = {**lsvc.view(db, av), "affected": [], "summary": ""}
        emerg = av.request_kind == "emergency"
        start = timeutil.from_min(av.start_min, av.date, zone)
        add({"key": f"leave:{av.id}", "who": pv["technician"],
             "headline": ("stopped work now · leave approval pending" if emerg else
                          f"requested leave {pv['label']}"),
             "why": pv["summary"] or f"{pv['technician']} {'is unavailable now' if emerg else 'asked for leave'}.",
             "owner": "manager", "kind": "leave",
             "action": {"label": "Review request", "href": f"/manager?leave={av.id}&date={av.date}",
                        "kind": "leave", "leave_id": av.id},
             "when": "Decide now" if emerg else f"Before {av.date.strftime('%a %d %b')} {fmt_min(av.start_min)}",
             "deadline_iso": start.isoformat(), "refs": {"leave_id": av.id},
             "facts": [pv["summary"]] + [f"{a['customer']} · {a['vehicle']} · {a['service']}: {a['option_label']}"
                                         for a in pv.get("affected", [])]})
    # 2) open cases for the selected date, customer-first
    for dd in db.scalars(select(Disruption).where(Disruption.dealership_id == did, Disruption.date == date,
                                                  Disruption.status.in_(dsvc.OPEN))
                         .order_by(Disruption.created_at)):
        v = board.disruption_view(dd, zone, db)
        vis = v["visit"]
        ro_id = vis["ro_id"] if vis else None
        who = f"{vis['customer']} · {vis['vehicle']}" if vis else v["title"]
        owner = dd.owner or ("manager" if dd.status in ("plans_ready", "awaiting_decision") else "manager")
        if dd.status in ("detected", "analyzing"):
            continue                                  # being checked; not a decision yet
        oc = dd.outcome or {}
        if dd.status == "plans_ready":
            act = {"label": "Review recovery plan", "href": f"/manager/recovery?case={dd.id}&date={date}",
                   "kind": "plan", "case_id": dd.id}
            head, when = f"{v['family_label']}: recommendation ready", "Before the first move in the plan"
        elif owner == "customer":
            o = db.get(SlotOffer, oc.get("offer_id")) if oc.get("offer_id") else None
            act = {"label": "View offer", "href": f"/manager/appointments?ro={ro_id}&date={date}", "kind": "visit",
                   "ro_id": ro_id}
            head = f"Awaiting {_first(vis['customer'] if vis else '')}'s response"
            when = f"Hold expires {timeutil.fmt_time(o.expires_at, zone)}" if o else "Awaiting reply"
        elif owner == "parts":
            act = {"label": "Open parts request", "href": f"/manager/parts?date={date}", "kind": "parts"}
            head, when = v["family_label"], (dd.entity or {}).get("eta") and f"ETA was {dd.entity['eta']}" or \
                "Awaiting supplier ETA"
        elif dd.family == "no_show":
            act = {"label": "Confirm arrival or absence", "href": f"/manager/appointments?ro={ro_id}&date={date}",
                   "kind": "visit", "ro_id": ro_id}
            head, when = "Not arrived yet", "Now"
        else:
            needs_slot = bool(oc.get("open_job_ids") or oc.get("blocked_jobs") or oc.get("partial"))
            if needs_slot and ro_id:
                act = {"label": f"Offer {_first(vis['customer'])} a new slot",
                       "href": f"/manager/appointments?ro={ro_id}&offer=1&date={date}", "kind": "offer",
                       "ro_id": ro_id}
                head = "needs a new slot"
            else:
                act = {"label": "Open case", "href": f"/manager/recovery?case={dd.id}&date={date}", "kind": "case",
                       "case_id": dd.id}
                head = v["status_label"]
            when = "Today" if date == today else date.strftime("%a %d %b")
        if not ro_id and dd.family == "tech_absence":
            # resource case: list the visits it affects so the manager sees customers, not a technician id
            aff = oc.get("affected") or []
            if aff:
                who = v["title"]
        add({"key": f"case:{dd.id}", "who": who, "headline": head,
             "why": (dd.next_action if dd.status == "needs_intervention" and dd.next_action else dd.reason),
             "owner": owner if owner in OWNER else "manager", "kind": dd.family, "action": act, "when": when,
             "deadline_iso": None, "refs": {"case_id": dd.id, "ro_id": ro_id},
             "facts": [dd.reason] + ([dd.next_action] if dd.next_action else [])})
    # 3) offers awaiting customers without a case
    for o in db.scalars(select(SlotOffer).where(SlotOffer.dealership_id == did, SlotOffer.status == "offered")):
        if o.disruption_id and db.get(Disruption, o.disruption_id) and \
                db.get(Disruption, o.disruption_id).status in dsvc.OPEN:
            continue
        vis = people.visit(db, o.ro_id, zone)
        add({"key": f"offer:{o.id}", "who": f"{vis['customer']} · {vis['vehicle']}",
             "headline": f"Awaiting {_first(vis['customer'])}'s response",
             "why": f"Offered {o.date.strftime('%a %d %b')} at {fmt_min(o.start_min)}.", "owner": "customer",
             "kind": "offer", "action": {"label": "View offer", "href": f"/manager/appointments?ro={o.ro_id}",
                                         "kind": "visit", "ro_id": o.ro_id},
             "when": f"Hold expires {timeutil.fmt_time(o.expires_at, zone)}", "deadline_iso": o.expires_at.isoformat(),
             "refs": {"offer_id": o.id, "ro_id": o.ro_id}, "facts": []})
    # 4) findings waiting for a quote, quotes waiting for customers (selected date's visits)
    ros = {r.id: r for r in db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == did,
                                                                RepairOrder.date == date))}
    for f in db.scalars(select(Finding).where(Finding.status == "new")):
        j = db.get(Job, f.job_id)
        if j is None or j.ro_id not in ros:
            continue
        vis = people.visit(db, j.ro_id, zone)
        add({"key": f"finding:{f.id}", "who": f"{vis['customer']} · {vis['vehicle']}",
             "headline": "extra work found — prepare a quote" if f.confidence != "needs_advisor"
             else "possible extra work — confirm with the technician",
             "why": f.description[:160], "owner": "manager", "kind": "finding",
             "action": {"label": "Prepare quote", "href": f"/manager/appointments?ro={j.ro_id}&date={date}",
                        "kind": "visit", "ro_id": j.ro_id},
             "when": "Today", "deadline_iso": None, "refs": {"ro_id": j.ro_id, "finding_id": f.id}, "facts": []})
    for q in db.scalars(select(Quote).where(Quote.status == "sent")):
        if q.ro_id not in ros:
            continue
        vis = people.visit(db, q.ro_id, zone)
        add({"key": f"quote:{q.id}", "who": f"{vis['customer']} · {vis['vehicle']}",
             "headline": f"Awaiting {_first(vis['customer'])}'s quote decision", "why": "Quote sent; no decision yet.",
             "owner": "customer", "kind": "quote",
             "action": {"label": "Open visit", "href": f"/manager/appointments?ro={q.ro_id}&date={date}",
                        "kind": "visit", "ro_id": q.ro_id},
             "when": "Awaiting reply", "deadline_iso": None, "refs": {"quote_id": q.id, "ro_id": q.ro_id},
             "facts": []})
    # 5) technicians unavailable without a recorded return
    for t in db.scalars(select(Technician).where(Technician.dealership_id == did,
                                                 Technician.operational_status == "unavailable")):
        add({"key": f"tech:{t.id}", "who": t.name, "headline": "unavailable — return not recorded yet",
             "why": "No new work is dispatched until the return is recorded.", "owner": "technician",
             "kind": "availability", "action": {"label": "Open team", "href": "/manager/team", "kind": "team"},
             "when": f"Since {timeutil.fmt_time(t.unavailable_since, zone)}", "deadline_iso": None,
             "refs": {"technician_id": t.id}, "facts": []})
    mine = sorted([i for i in items if i["owner"] in ("manager", "desk")], key=_rank)
    others = sorted([i for i in items if i["owner"] not in ("manager", "desk")], key=_rank)
    for i in items:
        i["owner_label"] = OWNER.get(i["owner"], i["owner"].capitalize())
        i["explanation"] = i["why"]
    payload = {"date": str(date), "date_label": date.strftime("%a %d %b %Y"),
               "relative": "today" if date == today else ("future date" if date > today else "past date"),
               "version": version, "as_of": timeutil.fmt_time(now, zone), "as_of_iso": now.isoformat(),
               "mine": mine, "others": others,
               "headline": (f"You have {len(mine)} decision{'s' if len(mine) != 1 else ''} to make" if mine else
                            "Nothing needs your decision"),
               "others_line": (f"{len(others)} other {'person owes an update' if len(others) == 1 else 'people owe updates'}"
                               if others else "Nobody else owes an update"),
               "quiet": not items,
               "quiet_line": f"The workshop is quiet for {date.strftime('%a %d %b')}: no open decisions or "
                             "outstanding updates." if not items else None,
               "published_by": _pub_line(db, ver, zone)}
    payload["facts_hash"] = hashlib.sha256(json.dumps({"m": mine, "o": others, "v": version}, sort_keys=True,
                                                      default=str).encode()).hexdigest()[:16]
    return payload


def _rank(i: dict) -> tuple:
    order = {"leave": 0, "plan": 1, "offer": 2, "visit": 3, "case": 4, "parts": 5, "team": 6}
    return (0 if i["owner"] in ("manager", "desk") else 1, order.get(i["action"].get("kind"), 9),
            i.get("deadline_iso") or "9999")


def _pub_line(db, ver, zone):
    if ver is None:
        return None
    u = db.get(User, ver.actor_id) if getattr(ver, "actor_id", None) else None
    return {"version": ver.version, "by": u.name.split(" (")[0] if u else None,
            "at": timeutil.fmt_time(ver.created_at, zone), "reason": ver.reason}


BRIEF_SCHEMA = {"type": "object", "properties": {
    "summary": {"type": "string"},
    "items": {"type": "array", "items": {"type": "object", "properties": {
        "key": {"type": "string"}, "explanation": {"type": "string"}}, "required": ["key", "explanation"]}}},
    "required": ["summary", "items"]}


def with_ai(db: Session, user: User, date: dt.date | None, expected_hash: str | None) -> dict:
    """Stage 2. If the facts changed since the client asked, say so instead of returning stale wording."""
    b = build(db, user, date)
    if expected_hash and expected_hash != b["facts_hash"]:
        return {"stale": True, "facts_hash": b["facts_hash"]}
    allitems = b["mine"] + b["others"]
    if not allitems:
        return {"stale": False, "facts_hash": b["facts_hash"], "source": "rules", "summary": b["quiet_line"],
                "items": {}}
    facts = [{"key": i["key"], "who": i["who"], "headline": i["headline"], "why": i["why"], "next": i["owner_label"],
              "when": i["when"], "action": i["action"]["label"], "facts": i.get("facts", [])} for i in allitems]
    sys = ("You brief a car-dealership service manager. For each item write ONE or TWO plain sentences explaining "
           "what happened, what is blocked and what waiting would cost, using ONLY the given facts. Do not invent "
           "names, times, counts or prices. Keep every item key exactly. summary: one sentence that separates the "
           "manager's own decisions from updates other people owe.")
    res, outcome = ai.gemini("manager_briefing", sys, [{"text": json.dumps({"date": b["date_label"],
                                                                            "decisions": len(b["mine"]),
                                                                            "others": len(b["others"]),
                                                                            "items": facts})}],
                             schema=BRIEF_SCHEMA, max_tokens=900)
    out: dict[str, str] = {}
    keys = {i["key"]: i for i in allitems}
    if isinstance(res, dict):
        for row in res.get("items") or []:
            k = row.get("key")
            if k in keys:                              # references validated against stage-1 items
                src = json.dumps(facts[[f["key"] for f in facts].index(k)])
                txt = str(row.get("explanation") or "")[:400]
                if txt and ai.no_new_numbers(txt, src):
                    out[k] = txt
    summary = res.get("summary") if isinstance(res, dict) else None
    if summary and not ai.no_new_numbers(summary, json.dumps(facts) + f" {len(b['mine'])} {len(b['others'])}"):
        summary = None
    return {"stale": False, "facts_hash": b["facts_hash"], "source": "gemini" if out else "rules",
            "ai_outcome": outcome, "summary": summary, "items": out}


# ------------------------------------------------------------------------------------------- manager questions
def ask(db: Session, user: User, question: str, date: dt.date | None, previous: str = "") -> dict:
    b = build(db, user, date)
    q = question.lower()
    zone = timeutil.tz(db.get(Dealership, user.dealership_id))
    acts: list[dict] = []
    if chat_facts.is_schedule(q) or not re.search(r"why|cannot|blocked|can.t|changed|since|last publish|new|decision|need me|attention|act now|what should", q):
        workshop = board.board(db, user.dealership_id, date)
        rows = chat_facts.board_lines(workshop)
        title = f"Published schedule v{workshop['version']} · {b['date_label']}"
        fallback = "I couldn't locate a specific answer. Ask about a technician, vehicle, booking, or open decision."
        named = [t for t in workshop["technicians"] if t["short"].lower() in q.split()]
        if chat_facts.is_schedule(q) and not named and not _match_customer(db, user.dealership_id, question):
            text, src = title + "\n" + ("\n".join(rows) or "No jobs are assigned.") + f"\nUnassigned: {len(workshop['unassigned'])}.", "rules"
        else:
            facts = rows + [f"{j['customer']} · {j['vehicle']} · {j['name']}: unassigned." for j in workshop["unassigned"]]
            facts += [f"{t['name']}: {t['availability']}, {t['load_pct']}% workload." for t in workshop["technicians"]]
            facts += [f"{i['who']}: {i['why']} Next: {i['owner_label']} — {i['action']['label']}." for i in b["mine"] + b["others"]]
            if named and chat_facts.is_schedule(q):
                fallback = "\n".join(r for r in rows if named[0]["name"] in r) or "No assigned jobs for this technician."
            text, src = chat_facts.choose(question, previous, facts, fallback, "manager_workshop_question")
            text = title + "\n" + text
        return {"answer": text, "source": src, "actions": [{"kind": "board", "label": "Open dated workshop board",
                "href": f"/manager/board?date={workshop['date']}"}], "as_of": b["as_of"], "facts_hash": b["facts_hash"]}
    if re.search(r"why|can'?t|cannot|not be finished|blocked", q):
        name = _match_customer(db, user.dealership_id, question)
        it = next((i for i in b["mine"] + b["others"] if name and name.lower() in i["who"].lower()), None)
        if it is None and name:
            text = f"There is no open decision about {name} on {b['date_label']}."
        elif it is None:
            text = "Which customer do you mean? Name them, for example: 'Why can't Neha's car be finished today?'"
        else:
            extra = _constraint_facts(db, user, it)
            text = f"{it['who']}: {it['why']}" + (f" {extra}" if extra else "") + \
                   f" Next: {it['owner_label']} — {it['action']['label']} ({it['when']})."
            acts.append(it["action"])
    elif re.search(r"changed|since|last publish|what's new|what is new", q):
        text = _changes_since(db, user, b, zone)
    elif re.search(r"act|need me|decision|which customers|what should|attention|now", q):
        if not b["mine"]:
            text = f"Nothing needs your decision for {b['date_label']}. " + b["others_line"] + "."
        else:
            text = b["headline"] + ": " + "; ".join(f"{i['who']} — {i['headline']} ({i['action']['label']})"
                                                     for i in b["mine"][:6]) + f". {b['others_line']}."
            acts += [i["action"] for i in b["mine"][:4]]
    else:
        text = (f"{b['headline']}. {b['others_line']}. You can ask: 'Which customers need me to act now?', "
                "'Why can't <customer>'s car be finished today?', or 'What changed since the last published plan?'")
    worded, src = ai.phrase({"text": text}, question, workflow="manager_question")
    valid = {json.dumps(i["action"], sort_keys=True) for i in b["mine"] + b["others"]}
    acts = [a for a in acts if json.dumps(a, sort_keys=True) in valid]   # only actions the backend produced
    return {"answer": worded, "facts_text": text, "source": src, "actions": acts, "as_of": b["as_of"],
            "facts_hash": b["facts_hash"]}


def _match_customer(db, did, question: str) -> str | None:
    from ..models import Customer
    words = {w.lower().strip("'s?,.") for w in question.split()}
    for c in db.scalars(select(Customer).where(Customer.dealership_id == did)):
        parts = [p.lower() for p in c.name.split()]
        if any(p in words or p + "'s" in words for p in parts):
            return c.name
    return None


def _constraint_facts(db, user, item) -> str:
    """The actual constraint: who is qualified, who is unavailable, what the slot search found."""
    ro_id = item["refs"].get("ro_id")
    if not ro_id:
        return ""
    ro = db.get(RepairOrder, ro_id)
    jobs = list(db.scalars(select(Job).where(Job.ro_id == ro_id, Job.status.in_(["unscheduled", "scheduled",
                                                                                   "paused"]))))
    out = []
    for j in jobs[:2]:
        q = [t for t in db.scalars(select(Technician).where(Technician.dealership_id == user.dealership_id,
                                                            Technician.active.is_(True)))
             if (t.skills or {}).get(j.required_skill, 0) >= j.min_proficiency and
             (not j.certification or j.certification in (t.certifications or []))]
        names = ", ".join(t.name.split()[0] + ("" if t.operational_status == "available" else " (unavailable)")
                          for t in q) or "nobody"
        out.append(f"{j.name} needs {j.required_skill}" + (f" with {j.certification} certification"
                                                           if j.certification else "") +
                   f" and a {j.bay_capability} bay; qualified: {names}.")
    try:
        from . import offers
        fs = offers.find_slots(db, ro, limit=1)
        if fs["options"]:
            o = fs["options"][0]
            out.append(f"Earliest feasible slot: {o['date_label']} {o['start_label']} with {o['tech']} "
                       f"(ready about {o['finish_label']}).")
        elif fs.get("blocker"):
            out.append(f"Slot search: {fs['blocker']}.")
    except Exception:  # noqa: BLE001
        pass
    return " ".join(out)


def _changes_since(db, user, b, zone) -> str:
    from ..models import Event
    ver = db.scalars(select(ScheduleVersion).where(ScheduleVersion.dealership_id == user.dealership_id,
                                                   ScheduleVersion.date == dt.date.fromisoformat(b["date"]))
                     .order_by(ScheduleVersion.version.desc())).first()
    if ver is None:
        return f"No schedule has been published for {b['date_label']} yet."
    by = db.get(User, ver.actor_id) if getattr(ver, "actor_id", None) else None
    head = (f"Schedule v{ver.version} was published at {timeutil.fmt_time(ver.created_at, zone)}"
            f"{' by ' + by.name.split(' (')[0] if by else ''}: {ver.reason or 'no reason recorded'}.")
    labels = {"leave.requested": "leave requested", "leave.decided": "leave decided", "offer.created": "slot offered",
              "offer.accepted": "customer accepted a new time", "offer.declined": "customer declined an offer",
              "disruption.detected": "new case", "quote.decided": "customer decided a quote",
              "vehicle.arrived": "vehicle arrived", "part.delayed": "part delayed", "part.received": "part received",
              "finding.created": "extra work found"}
    evs = list(db.scalars(select(Event).where(Event.dealership_id == user.dealership_id,
                                              Event.created_at > ver.created_at,
                                              Event.type.in_(list(labels))).order_by(Event.created_at).limit(40)))
    if not evs:
        return head + " Nothing relevant has happened since."
    counts: dict[str, int] = {}
    for e in evs:
        counts[labels[e.type]] = counts.get(labels[e.type], 0) + 1
    return head + " Since then: " + ", ".join(f"{n} × {k}" for k, n in counts.items()) + "."
