"""'Ask about my service' — a visit-specific assistant for the authenticated customer.

Scope (deliberately small): it answers from the customer's OWN visit data (pickup times and why they changed, quotes,
photos, what declining means), and it can SUBMIT one kind of request — a requested deadline — only after the
customer explicitly confirms it. Decisions (approve/decline a quote, pay, cancel) always stay explicit actions on
their own screens. Staff drafts, internal plans and other customers' data are never read.
"""
from __future__ import annotations

import datetime as dt
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import timeutil
from ..events import emit, notify, users_with_role
from ..models import (Customer, Dealership, Disruption, Job, Notification, Quote, RepairOrder, User, Vehicle)
from . import ai, chat_facts
from . import disruptions as dsvc

ACTIVE = ("open", "active", "ready", "invoiced")


def _ros(db: Session, c: Customer) -> list[RepairOrder]:
    return list(db.scalars(select(RepairOrder).where(RepairOrder.customer_id == c.id,
                                                     RepairOrder.status.in_(ACTIVE)).order_by(RepairOrder.id.desc())))


def _vehicle(db, ro) -> str:
    v = db.get(Vehicle, ro.vehicle_id)
    return f"{v.make} {v.model} ({v.registration})"


def parse_time(q: str, date: dt.date, zone) -> dt.datetime | None:
    s = q.lower()
    if "noon" in s or "midday" in s:
        h, m = 12, 0
    else:
        mt = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b", s)
        if not mt:
            return None
        h, m = int(mt.group(1)), int(mt.group(2) or 0)
        if mt.group(3) == "pm" and h < 12:
            h += 12
        if mt.group(3) is None and h < 8:
            h += 12        # "by 5" in a workshop context means 5 PM
        if not (0 <= h < 24 and 0 <= m < 60):
            return None
    return dt.datetime.combine(date, dt.time(h, m), tzinfo=zone).astimezone(dt.timezone.utc)


def answer(db: Session, user: User, c: Customer, question: str, ro_id: int | None, previous: str = "") -> dict:
    zone = timeutil.tz(db.get(Dealership, user.dealership_id))
    ros = _ros(db, c)
    if not ros:
        return {"text": "You have no active visit right now. You can book a service or message the service desk.",
                "actions": [{"type": "book"}, {"type": "message_advisor"}], "source": "rules"}
    ro = next((r for r in ros if r.id == ro_id), None) if ro_id else (ros[0] if len(ros) == 1 else None)
    if ro is None:
        return {"text": "Which vehicle is this about?", "source": "rules", "actions": [],
                "choices": [{"ro_id": r.id, "label": _vehicle(db, r)} for r in ros]}
    now = timeutil.now(db, user.dealership_id)
    asof = timeutil.fmt_time(now, zone)
    intent = ai.classify(question)
    veh = _vehicle(db, ro)
    f = lambda t: timeutil.fmt_time(t, zone)  # noqa: E731
    promise, estimate = f(ro.promised_pickup), f(ro.committed_pickup or ro.promised_pickup)
    actions: list[dict] = []
    facts: dict = {"intent": intent, "ro_id": ro.id, "vehicle": veh, "as_of": asof}

    pending_review = db.scalar(select(Disruption.id).where(
        Disruption.dealership_id == ro.dealership_id, Disruption.date == ro.date,
        Disruption.status.in_(("detected", "analyzing", "plans_ready")),
        (Disruption.entity["ro_id"].as_integer() == ro.id))) is not None

    if intent == "other" or (chat_facts.is_status(question) and intent == "pickup_change"):
        jobs = list(db.scalars(select(Job).where(Job.ro_id == ro.id, Job.authorized.is_(True)).order_by(Job.id)))
        stage = ("Ready for collection" if ro.status in ("ready", "invoiced") else
                 "In service" if any(j.status == "active" for j in jobs) else
                 "Checked in" if ro.arrived_at else "Awaiting arrival")
        lines = [f"{veh} · {stage}."] + [f"{j.name}: {j.status}." for j in jobs]
        lines.append(f"Published pickup estimate: {f(ro.committed_pickup) or 'pending'}.")
        recent = db.scalars(select(Notification).where(Notification.recipient_id == user.id,
            Notification.channel == "in_app", Notification.status == "delivered",
            Notification.data["ro_id"].as_integer() == ro.id).order_by(Notification.id.desc()).limit(3))
        updates = [f"Visit update: {n.body}" for n in recent]
        if chat_facts.is_status(question):
            text, source = " ".join(lines), "rules"
        else:
            text, source = chat_facts.choose(question, previous, lines + updates,
                "I could not match that question to a specific visit record. " + " ".join(lines),
                "customer_visit_question")
        return {"text": text, "source": source, "ro_id": ro.id, "as_of": asof,
                "actions": [{"type": "message_advisor"}], "facts_text": text, "intent": intent, "facts": facts}
    if intent == "pickup_change":
        last = db.scalars(select(Notification).where(
            Notification.recipient_id == user.id, Notification.type == "pickup.changed",
            Notification.channel == "in_app", Notification.status == "delivered",
            Notification.data["ro_id"].as_integer() == ro.id).order_by(Notification.id.desc())).first()
        if last is not None:
            text = (f"{last.body} (update sent {timeutil.fmt_time(last.created_at, zone)}). Your original promise was "
                    f"{promise}; the current published estimate is {estimate}.")
        elif ro.committed_pickup and ro.promised_pickup and ro.committed_pickup != ro.promised_pickup:
            text = f"The promise was {promise}; the published estimate is {estimate}. A visit-specific reason was not recorded."
        else:
            text = f"Your pickup has not changed: the current estimate for your {veh} is {estimate}."
        if pending_review:
            text += (" The workshop is reviewing a schedule change right now. Your confirmed time stays "
                     f"{estimate} until the service manager approves a new one; you will be told if it changes.")
        if ro.requested_deadline:
            text += f" Your requested deadline of {f(ro.requested_deadline)} is {_deadline_status(ro)}."
    elif intent == "photo":
        from ..models import Finding
        q = db.scalars(select(Quote).where(Quote.ro_id == ro.id, Quote.status.in_(("sent", "decided")))
                       .order_by(Quote.revision.desc())).first()
        fs = []
        if q is not None:
            from ..views import quote_view
            qv = quote_view(db, q, zone, for_customer=True)
            fs = [it for it in qv["items"] if it.get("photo_id")]
        if not fs:
            text = (f"There is no reviewed photo on your {veh} yet. Photos appear here after your advisor has "
                    "checked the technician's finding.")
        else:
            it = fs[0]
            text = (f"The photo shows what the technician found: {it['description']}. "
                    + (it.get("explanation") or "") + " Prices are on the quote.")
            facts["photo_ids"] = [x["photo_id"] for x in fs]
            if q.status == "sent":
                actions.append({"type": "review_quote", "quote_id": q.id})
    elif intent == "reschedule":
        from ..models import SlotOffer
        o = db.scalars(select(SlotOffer).where(SlotOffer.ro_id == ro.id, SlotOffer.status == "offered")
                       .order_by(SlotOffer.id.desc())).first()
        if o is not None:
            text = (f"Yes — the service desk has offered {o.date.strftime('%a %d %b')} at "
                    f"{timeutil.fmt_time(timeutil.from_min(o.start_min, o.date, zone), zone)} for your {veh}. "
                    f"You can accept it or ask for another time before {timeutil.fmt_time(o.expires_at, zone)}.")
            actions.append({"type": "review_offer", "offer_id": o.id})
        else:
            text = (f"I can ask the service desk to move your {veh} to another day. This is a request: nothing "
                    f"changes until they offer you a time and you accept it. Shall I send the request?")
            actions.append({"type": "confirm_reschedule", "ro_id": ro.id, "label": "Yes, ask for another day",
                            "preferred": question[:120]})
    elif intent in ("extra_charge", "decline"):
        q = db.scalars(select(Quote).where(Quote.ro_id == ro.id, Quote.status.in_(("sent", "decided")))
                       .order_by(Quote.revision.desc())).first()
        if q is None:
            text = f"There are no extra charges on your {veh} at the moment. Your approved work is unchanged."
        else:
            from ..views import quote_view
            qv = quote_view(db, q, zone, for_customer=True)
            lines = []
            for it in qv["items"]:
                if it.get("total_paise") is None:
                    lines.append(f"{it['description']}: estimate pending")
                    continue
                lines.append(f"{it['description']}: parts ₹{it['parts_paise'] / 100:,.0f} + labour "
                             f"₹{it['labor_paise'] / 100:,.0f} + GST ₹{it['tax_paise'] / 100:,.0f} = "
                             f"₹{it['total_paise'] / 100:,.0f}" + (f" ({it['decision']})" if it.get("decision") else ""))
            authorised = [j.name for j in db.scalars(select(Job).where(Job.ro_id == ro.id, Job.authorized.is_(True),
                                                                       Job.quote_item_id.is_(None)))]
            if intent == "extra_charge":
                expl = next((it.get("explanation") for it in qv["items"] if it.get("explanation")), None)
                text = ((expl + " ") if expl else "") + "Itemised: " + "; ".join(lines) + \
                       f". Total ₹{qv['total_paise'] / 100:,.0f}."
                if any(it.get("photo_id") for it in qv["items"]):
                    text += " The technician's photo is attached to the quote."
                facts["photo_ids"] = [it["photo_id"] for it in qv["items"] if it.get("photo_id")]
            else:
                pend = [it["description"] for it in qv["items"] if not it.get("decision")]
                text = (f"If you decline {', '.join(pend) or 'the extra item'}, it will not be done and you will not "
                        f"be charged for it. Your already approved work ({', '.join(authorised) or 'the booked service'}) "
                        f"continues. Declining does not delay your pickup: the current estimate is {estimate}.")
            if q.status == "sent":
                actions.append({"type": "review_quote", "quote_id": q.id})
            else:
                text += " You already recorded your decision on this quote."
    elif intent == "deadline":
        want = parse_time(question, ro.date, zone)
        if want is None:
            text = "What time do you need the car by? For example: 'I need it by 12:30 PM'."
        elif ro.status in ("ready", "invoiced"):
            text = f"Good news: your {veh} is already ready for collection."
        else:
            text = (f"I can ask the workshop to evaluate {f(want)} as a requested deadline for your {veh}. This is a "
                    f"request, not a promise: your current estimate stays {estimate} until the service manager "
                    "confirms a new time. Shall I send the request?")
            actions.append({"type": "confirm_deadline", "ro_id": ro.id, "time": want.astimezone(zone).strftime("%H:%M"),
                            "label": f"Yes, request {f(want)}"})
    elif intent == "human":
        text = "I'll connect you with your service advisor. Your message goes to the service desk chat."
    else:
        text = (f"I can tell you about your {veh}: the pickup time and why it changed, extra charges and photos, "
                "or what happens if you decline extra work. For anything else, message your advisor.")
    actions.append({"type": "message_advisor"})
    if intent == "pickup_change":
        return {"text": text, "facts_text": text, "source": "rules", "actions": actions, "ro_id": ro.id,
                "vehicle": veh, "as_of": asof, "intent": intent, "facts": facts}
    worded, source = ai.phrase({"text": text}, question)
    return {"text": worded, "facts_text": text, "source": source, "actions": actions, "ro_id": ro.id,
            "vehicle": veh, "as_of": asof, "intent": intent, "facts": facts}


def _deadline_status(ro: RepairOrder) -> str:
    return {"requested": "with the workshop for evaluation", "feasible_pending_approval":
            "feasible and waiting for the service manager's approval", "confirmed": "confirmed",
            "not_possible": "not possible today — your advisor will contact you",
            "conflict": "under review by your advisor"}.get(ro.requested_deadline_status or "", "being evaluated")


def request_deadline(db: Session, user: User, c: Customer, ro_id: int, hhmm: str) -> dict:
    """Customer CONFIRMED the request. Record it (never as a promise) and evaluate feasibility right away."""
    ro = db.get(RepairOrder, ro_id)
    if ro is None or ro.customer_id != c.id:
        raise HTTPException(404, "Visit not found")
    if ro.status not in ("open", "active"):
        raise HTTPException(409, "This visit is no longer in the workshop")
    zone = timeutil.tz(db.get(Dealership, ro.dealership_id))
    h, m = [int(x) for x in hhmm.split(":")]
    want = dt.datetime.combine(ro.date, dt.time(h, m), tzinfo=zone).astimezone(dt.timezone.utc)
    if want <= timeutil.now(db, ro.dealership_id):
        raise HTTPException(422, "That time has already passed")
    ro.requested_deadline, ro.requested_deadline_status = want, "requested"
    ro.revision += 1
    ev = emit(db, ro.dealership_id, "ro.deadline_requested", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "ro": ro.number, "deadline": timeutil.fmt_time(want, zone)},
              roles=("manager",), users=[user.id], planning=False)
    d = dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="deadline_request",
                    source=f"{c.name} asks for the car by {timeutil.fmt_time(want, zone)}",
                    reason=f"Requested deadline {timeutil.fmt_time(want, zone)} (current estimate "
                           f"{timeutil.fmt_time(ro.committed_pickup or ro.promised_pickup, zone)})",
                    condition_key=f"deadline:{ro.id}:{ro.revision}", severity="medium",
                    entity={"ro_id": ro.id}, fact=ev, planning=False, actor=user)
    result = evaluate_deadline(db, ro, d, want, zone)
    return {"status": ro.requested_deadline_status, "message": result}


def evaluate_deadline(db: Session, ro: RepairOrder, d: Disruption, want: dt.datetime, zone) -> str:
    from ..config import get_settings
    from ..scheduling import planner
    from . import schedule as ssvc
    from . import state
    s = get_settings()
    ctx = state.build(db, ro.dealership_id, ro.date)
    snap = ctx.snap
    wmin = timeutil.to_min(want, ro.date, zone)
    base = state.effective_published(ctx)
    base_m = planner.compute_metrics(snap, base, {}, risk_samples=50)
    snap.ro_promise[ro.id] = min(snap.ro_promise.get(ro.id, wmin), wmin)
    snap.ro_waiting[ro.id] = True       # weight it like an onsite customer for this evaluation only
    cands = planner.generate_candidates(snap, time_limit=s.solver_time_limit_s, risk_samples=100,
                                        part_reliability=ctx.reliability, not_arrived=ctx.not_arrived,
                                        received=ctx.received)
    fits = []
    for cnd in cands:
        end = planner.ro_completion(snap, cnd.assignments).get(ro.id)
        if end is None or end > wmin or any(j for j in cnd.unassigned if snap.jobs[j].ro_id == ro.id):
            continue
        # would it break ANOTHER customer's existing promise?
        hurt = []
        comp_b = planner.ro_completion(snap, base)
        comp_a = planner.ro_completion(snap, cnd.assignments)
        for other, promise in snap.ro_promise.items():
            if other == ro.id:
                continue
            a, b = comp_a.get(other), comp_b.get(other)
            if a is not None and a > promise and (b is None or a > max(b, promise)):
                hurt.append(snap.ro_code.get(other))
        fits.append((len(hurt), cnd, hurt))
    if not fits:
        best_end = None
        for cnd in cands:
            e = planner.ro_completion(snap, cnd.assignments).get(ro.id)
            if e is not None:
                best_end = e if best_end is None else min(best_end, e)
        why = "; ".join(sorted({r for c in cands for j, r in c.unassigned.items()
                                if snap.jobs.get(j) and snap.jobs[j].ro_id == ro.id})) or None
        ro.requested_deadline_status = "not_possible"
        earliest = planner.fmt_min(best_end) if best_end else None
        dsvc.set_status(db, d, "needs_intervention", owner="desk",
                        next_action=f"Call the customer: {timeutil.fmt_time(want, zone)} is not possible"
                                    + (f" (earliest {earliest})" if earliest else "") + (f" — {why}" if why else ""),
                        outcome={"kind": "intervention", "owner": "desk", "earliest": earliest, "blocker": why})
        return (f"The workshop can't meet {timeutil.fmt_time(want, zone)} today"
                + (f"; the earliest realistic time is about {earliest}" if earliest else "")
                + ". Your advisor will contact you.")
    fits.sort(key=lambda x: (x[0], planner.rank_key(x[1])))
    nhurt, best, hurt = fits[0]
    if nhurt:
        ro.requested_deadline_status = "conflict"
        dsvc.set_status(db, d, "needs_intervention", owner="manager",
                        next_action=f"Meeting {timeutil.fmt_time(want, zone)} would break the promise to "
                                    f"{', '.join(hurt)}. Decide and call the customers.",
                        outcome={"kind": "intervention", "owner": "manager", "conflicts": hurt})
        return "Your request is with the service manager, who will review it and contact you."
    for cnd in cands:
        cnd.recommended = cnd is best
    props = ssvc.persist_candidates(db, ctx, [best], disruption_ids=[d.id])
    ro.requested_deadline_status = "feasible_pending_approval"
    dsvc.set_status(db, d, "plans_ready", outcome={"kind": "recommendation", "proposal_ids": [p.id for p in props],
                                                   "recommended_id": props[0].id})
    ev = emit(db, ro.dealership_id, "plan.generated", entity="plan", entity_id=props[0].id,
              payload={"proposal_ids": [p.id for p in props], "disruption_ids": [d.id]}, roles=("manager",),
              planning=False)
    notify(db, ev, users_with_role(db, ro.dealership_id, "manager"), "plan.generated",
           "Customer deadline request can be met", f"{ro.number}: requested {timeutil.fmt_time(want, zone)}",
           {"proposal_ids": [p.id for p in props], "disruption_ids": [d.id]})
    return (f"It looks possible to have it ready by {timeutil.fmt_time(want, zone)}. The service manager needs to "
            "approve the change first; your dashboard will show the confirmed time once it is published.")


def request_reschedule(db: Session, user: User, c: Customer, ro_id: int, preferred: str) -> dict:
    """Customer CONFIRMED: ask the desk for another day. Nothing moves until an offer is accepted."""
    ro = db.get(RepairOrder, ro_id)
    if ro is None or ro.customer_id != c.id:
        raise HTTPException(404, "Visit not found")
    if ro.status not in ("open", "active"):
        raise HTTPException(409, "This visit is no longer in the workshop")
    ev = emit(db, ro.dealership_id, "ro.reschedule_requested", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "preferred": preferred[:120]}, roles=("manager",), users=[user.id],
              planning=False)
    dsvc.raise_(db, dealership_id=ro.dealership_id, date=ro.date, family="appointment",
                source=f"{c.name} asks for another day", reason=f"Customer request: {preferred[:160]}",
                condition_key=f"reschedule:{ro.id}", severity="low", entity={"ro_id": ro.id}, fact=ev,
                planning=False, actor=user, owner="manager",
                next_action=f"Offer {c.name.split()[0]} another day (Offer slot)")
    return {"status": "requested", "message": "Request sent. The service desk will offer you a time; your current "
                                              "booking stays until you accept a new one."}
