"""Role-aware serializers. Redaction happens here (server side): technicians never receive customer
contact details or pricing; customers never receive internal notes, staff data or drafts."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import timeutil
from .models import (Appointment, Attachment, CreditNote, Customer, Dealership, Finding, Invoice, Job, JobPart, Part,
                     Payment, Quote, QuoteItem, RepairOrder, ServiceCatalog, Technician, User, Vehicle)
from .services import billing


def zone_of(db, did):
    return timeutil.tz(db.get(Dealership, did))


def scoped(db: Session, model, obj_id: int, user: User):
    obj = db.get(model, obj_id)
    if obj is None or getattr(obj, "dealership_id", user.dealership_id) != user.dealership_id:
        raise HTTPException(404, f"{model.__name__} not found")
    return obj


def customer_ro(db: Session, user: User, ro_id: int) -> RepairOrder:
    ro = db.get(RepairOrder, ro_id)
    c = db.scalars(select(Customer).where(Customer.user_id == user.id)).one_or_none()
    if ro is None or c is None or ro.customer_id != c.id:
        raise HTTPException(404, "Repair order not found")
    return ro


def vehicle_view(v: Vehicle) -> dict:
    return {"id": v.id, "make": v.make, "model": v.model, "registration": v.registration, "vin": v.vin,
            "mileage": v.mileage}


def appointment_view(db, a: Appointment, zone) -> dict:
    ro = db.scalars(select(RepairOrder).where(RepairOrder.appointment_id == a.id)).one_or_none()
    services = [db.get(ServiceCatalog, i) for i in a.service_ids or []]
    v = db.get(Vehicle, a.vehicle_id)
    c = db.get(Customer, a.customer_id)
    return {"id": a.id, "date": str(a.date), "slot": timeutil.fmt_dt(a.slot_start, zone),
            "slot_time": timeutil.fmt_time(a.slot_start, zone), "slot_iso": a.slot_start.isoformat(),
            "status": a.status, "waiting": a.waiting, "walk_in": a.walk_in, "priority": a.priority,
            "promised_pickup": timeutil.fmt_time(a.promised_pickup, zone),
            "committed_pickup": timeutil.fmt_time(ro.committed_pickup, zone) if ro else None,
            "late_eta": timeutil.fmt_time(a.late_eta, zone), "concerns": a.concerns,
            "services": [{"id": s.id, "name": s.name, "minutes": s.duration_min} for s in services if s],
            "vehicle": vehicle_view(v), "customer": {"id": c.id, "name": c.name},
            "ro_id": ro.id if ro else None, "ro": ro.number if ro else None,
            "ro_status": ro.status if ro else None, "arrived": bool(ro and ro.arrived_at),
            "arrived_at": timeutil.fmt_time(ro.arrived_at, zone) if ro else None,
            "verification": ro.verification_status if ro else None, "estimate_paise": a.estimate_paise,
            "precheck": {"mileage": a.precheck_mileage, "vin": a.precheck_vin, "phone": a.contact_phone},
            "revision": a.revision}


def _provisional_impact(db, did: int, item) -> dict:
    """Labour minutes vs a PROVISIONAL pickup impact (a part that must be sourced can make them very different).
    Upper-bound estimate for the customer's information; the confirmed time only changes after publication."""
    from .models import Part, SupplierOffer
    wait, src = 0, None
    for pr in item.parts or []:
        p = db.scalars(select(Part).where(Part.dealership_id == did, Part.sku == pr.get("sku"))).first()
        if p is None:
            continue
        if p.on_hand - p.reserved >= int(pr.get("qty", 1)):
            continue
        offers = list(db.scalars(select(SupplierOffer).where(SupplierOffer.part_id == p.id)))
        if offers:
            best = min(offers, key=lambda o: o.eta_minutes)
            if best.eta_minutes > wait:
                wait, src = best.eta_minutes, best.supplier
        else:
            return {"labor_minutes": item.est_minutes, "part_wait_minutes": None,
                    "label": f"{item.est_minutes} min of extra work; the part has no confirmed source yet, so the "
                             "pickup impact is unknown"}
    up = wait + item.est_minutes
    lbl = (f"{item.est_minutes} min of extra work; part in stock, so pickup may move by up to {up} min"
           if not wait else f"{item.est_minutes} min of extra work; the part needs about {wait} min to arrive, so "
                            f"pickup may move by up to {up} min")
    return {"labor_minutes": item.est_minutes, "part_wait_minutes": wait, "pickup_upper_bound_minutes": up,
            "source": src, "label": lbl + " (provisional)"}


def quote_view(db, q: Quote, zone, for_customer: bool = False) -> dict:
    items = list(db.scalars(select(QuoteItem).where(QuoteItem.quote_id == q.id).order_by(QuoteItem.id)))
    ro = db.get(RepairOrder, q.ro_id)
    out_items = []
    for i in items:
        f = db.get(Finding, i.finding_id) if i.finding_id else None
        net = i.parts_paise + i.labor_paise
        tax = billing.ledger.round_half_up(net * q.tax_rate_bp, 10000)
        out_items.append({"id": i.id, "description": i.description, "severity": i.severity, "parts": i.parts,
                          "parts_paise": i.parts_paise, "labor_paise": i.labor_paise, "tax_paise": tax,
                          "total_paise": net + tax, "est_minutes": i.est_minutes, "decision": i.decision,
                          # an explicit zero is a free item ("No charge · ₹0"); a missing price is never shown as ₹0
                          "price_label": "No charge · ₹0" if net == 0 else None,
                          "photo_id": f.attachment_id if f else None,
                          "explanation": (f.customer_explanation if f else None),
                          "confidence": (f.confidence if f else None),
                          "provisional": _provisional_impact(db, q.dealership_id, i),
                          **({} if for_customer else {"required_skill": i.required_skill,
                                                       "finding_id": i.finding_id})})
    total = sum(x["total_paise"] for x in out_items)
    return {"id": q.id, "ro_id": ro.id, "ro": ro.number, "revision": q.revision, "status": q.status,
            "tax_rate_bp": q.tax_rate_bp, "note": q.note, "sent_at": timeutil.fmt_dt(q.sent_at, zone),
            "decided_at": timeutil.fmt_dt(q.decided_at, zone), "consent_method": q.consent_method,
            "consent_reason": None if for_customer else q.consent_reason, "items": out_items, "total_paise": total,
            "pickup_note": "Estimated added time; your confirmed pickup time is updated only after the workshop "
                           "publishes a new schedule."}


def invoice_view(db, inv: Invoice, zone) -> dict:
    items = billing.items_of(db, inv)
    ro = db.get(RepairOrder, inv.ro_id)
    c = db.get(Customer, inv.customer_id)
    v = db.get(Vehicle, ro.vehicle_id)
    pays = list(db.scalars(select(Payment).where(Payment.invoice_id == inv.id).order_by(Payment.id)))
    cns = list(db.scalars(select(CreditNote).where(CreditNote.invoice_id == inv.id)))
    return {"id": inv.id, "number": inv.number, "status": inv.status, "payment_status": billing.payment_status(inv),
            "ro_id": ro.id, "ro": ro.number, "ro_status": ro.status, "collected": bool(ro.collected_at),
            "customer": {"id": c.id, "name": c.name}, "vehicle": vehicle_view(v),
            "issued_at": timeutil.fmt_dt(inv.issued_at, zone), "tax_rate_bp": inv.tax_rate_bp,
            "subtotal_paise": inv.subtotal_paise, "discount_paise": inv.discount_paise, "tax_paise": inv.tax_paise,
            "total_paise": inv.total_paise, "credited_paise": inv.credited_paise, "paid_paise": inv.paid_paise,
            "refunded_paise": inv.refunded_paise, "balance_paise": billing.balance(inv), "revision": inv.revision,
            "items": [{"id": i.id, "category": i.category, "description": i.description, "qty": i.qty,
                       "unit_price_paise": i.unit_price_paise, "discount_paise": i.discount_paise,
                       "tax_paise": i.tax_paise, "line_total_paise": i.line_total_paise} for i in items],
            "payments": [{"id": p.id, "kind": p.kind, "method": p.method, "amount_paise": p.amount_paise,
                          "status": p.status, "reference": p.reference, "reason": p.reason or p.failure_reason,
                          "at": timeutil.fmt_dt(p.created_at, zone)} for p in pays],
            "credit_notes": [{"number": cn.number, "category": cn.category, "total_paise": cn.total_paise,
                              "reason": cn.reason, "at": timeutil.fmt_dt(cn.created_at, zone)} for cn in cns],
            "void_reason": inv.void_reason}


def job_for_role(db, j: Job, role: str, zone) -> dict:
    ro = db.get(RepairOrder, j.ro_id)
    v = db.get(Vehicle, ro.vehicle_id)
    d = {"id": j.id, "code": j.code, "name": j.name, "status": j.status, "ro_id": ro.id, "ro": ro.number,
         "vehicle": f"{v.make} {v.model}", "registration": v.registration, "skill": j.required_skill,
         "est_minutes": j.est_minutes, "remaining_minutes": j.remaining_minutes,
         "actual_start": timeutil.fmt_time(j.actual_start, zone), "actual_end": timeutil.fmt_time(j.actual_end, zone),
         "defer_reason": j.defer_reason, "authorized": j.authorized, "priority": j.priority,
         "instructions": j.instructions}
    if role == "manager":
        d["labor_paise"] = j.labor_paise
    return d


def ro_detail(db, ro: RepairOrder, user: User) -> dict:
    zone = zone_of(db, ro.dealership_id)
    c = db.get(Customer, ro.customer_id)
    v = db.get(Vehicle, ro.vehicle_id)
    jobs = list(db.scalars(select(Job).where(Job.ro_id == ro.id).order_by(Job.id)))
    parts = []
    for jp, p in db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id)
                            .where(JobPart.job_id.in_([j.id for j in jobs] or [-1]))):
        parts.append({"id": jp.id, "job_id": jp.job_id, "part": p.name, "qty": jp.qty, "status": jp.status,
                      "eta": timeutil.fmt_dt(jp.eta, zone), "supplier": jp.supplier, "note": jp.note})
    findings = []
    for f in db.scalars(select(Finding).where(Finding.ro_id == ro.id).order_by(Finding.id)):
        t = db.get(Technician, f.technician_id)
        findings.append({"id": f.id, "job_id": f.job_id, "description": f.description, "severity": f.severity,
                         "est_minutes": f.est_minutes, "required_skill": f.required_skill, "parts": f.parts,
                         "attachment_id": f.attachment_id, "status": f.status, "technician": t.name,
                         "customer_explanation": f.customer_explanation, "confidence": f.confidence,
                         "ai_source": (f.ai_draft or {}).get("source"),
                         "at": timeutil.fmt_dt(f.created_at, zone)})
    quotes = [quote_view(db, q, zone) for q in db.scalars(select(Quote).where(Quote.ro_id == ro.id).order_by(Quote.revision))]
    invoices = [invoice_view(db, i, zone) for i in db.scalars(select(Invoice).where(Invoice.ro_id == ro.id).order_by(Invoice.id))]
    appt = db.get(Appointment, ro.appointment_id) if ro.appointment_id else None
    return {"id": ro.id, "number": ro.number, "status": ro.status, "date": str(ro.date),
            "customer": {"id": c.id, "name": c.name, "phone": c.phone, "email": c.email},
            "vehicle": vehicle_view(v), "waiting": ro.waiting, "concerns": ro.concerns,
            "expected_arrival": timeutil.fmt_time(ro.expected_arrival, zone),
            "arrived_at": timeutil.fmt_time(ro.arrived_at, zone), "verified_vin": ro.verified_vin,
            "verified_mileage": ro.verified_mileage, "verification_status": ro.verification_status,
            "promised_pickup": timeutil.fmt_time(ro.promised_pickup, zone),
            "committed_pickup": timeutil.fmt_time(ro.committed_pickup, zone), "qc_passed": ro.qc_passed,
            "ready_at": timeutil.fmt_time(ro.ready_at, zone), "collected_at": timeutil.fmt_dt(ro.collected_at, zone),
            "close_reason": ro.close_reason, "appointment": appointment_view(db, appt, zone) if appt else None,
            "jobs": [job_for_role(db, j, "manager", zone) for j in jobs], "parts": parts, "findings": findings,
            "quotes": quotes, "invoices": invoices, "revision": ro.revision}


def attachment_allowed(db, user: User, att: Attachment) -> bool:
    if att.dealership_id != user.dealership_id:
        return False
    if user.role == "manager" or att.owner_user_id == user.id:
        return True
    if user.role == "customer":
        c = db.scalars(select(Customer).where(Customer.user_id == user.id)).one_or_none()
        if c is None or not att.customer_visible:
            return False
        if att.customer_id == c.id:
            return True
        if att.ro_id:
            ro = db.get(RepairOrder, att.ro_id)
            return ro is not None and ro.customer_id == c.id
    if user.role == "technician" and att.ro_id:
        # only technicians who worked on / are assigned to this repair order
        tech = db.scalars(select(Technician).where(Technician.user_id == user.id)).one_or_none()
        if tech is None:
            return False
        jobs = list(db.scalars(select(Job).where(Job.ro_id == att.ro_id)))
        if any(j.last_tech_id == tech.id for j in jobs):
            return True
        from .services import state
        ro = db.get(RepairOrder, att.ro_id)
        _, ver = state.published(db, ro.dealership_id, ro.date)
        if ver:
            pub = state.assignments_from_json(ver.assignments)
            return any(pub.get(j.id) and pub[j.id].tech_id == tech.id for j in jobs)
    return False
