"""Invoices, payments, refunds, credit notes, checkout. Server-side pricing, integer paise."""
from __future__ import annotations

import datetime as dt
import io
import uuid

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import timeutil
from ..events import emit, next_number, notify, users_with_role
from ..models import (CreditNote, Customer, Dealership, Invoice, InvoiceItem, Job, JobPart, Part, Payment,
                      QuoteItem, RepairOrder, User, Vehicle)
from . import ledger

DEFAULT_TAX_BP = 1800  # illustrative GST rate; configurable per dealership settings["tax_rate_bp"]


def tax_rate(db, did) -> int:
    return int((db.get(Dealership, did).settings or {}).get("tax_rate_bp", DEFAULT_TAX_BP))


def _cust_users(db, customer_id):
    c = db.get(Customer, customer_id)
    return [c.user_id] if c and c.user_id else []


def recompute(inv: Invoice, items: list[InvoiceItem]):
    sub = disc = tax = 0
    for it in items:
        net = it.qty * it.unit_price_paise - it.discount_paise
        if net < 0:
            raise HTTPException(422, f"Discount exceeds line amount on '{it.description}'")
        it.tax_paise = ledger.round_half_up(net * inv.tax_rate_bp, 10000)
        it.line_total_paise = net + it.tax_paise
        sub += it.qty * it.unit_price_paise
        disc += it.discount_paise
        tax += it.tax_paise
    inv.subtotal_paise, inv.discount_paise, inv.tax_paise = sub, disc, tax
    inv.total_paise = sub - disc + tax


def balance(inv: Invoice) -> int:
    return inv.total_paise - inv.credited_paise - (inv.paid_paise - inv.refunded_paise)


def payment_status(inv: Invoice) -> str:
    if inv.status != "issued":
        return inv.status
    net_paid = inv.paid_paise - inv.refunded_paise
    due = inv.total_paise - inv.credited_paise
    if inv.refunded_paise > 0 and net_paid <= 0:
        return "refunded"
    if net_paid <= 0:
        return "unpaid"
    if net_paid < due:
        return "partially_paid"
    return "paid"


def build_draft(db: Session, user: User, ro: RepairOrder) -> Invoice:
    if not ro.qc_passed or ro.status not in ("ready", "invoiced", "closed"):
        raise HTTPException(409, "Invoice requires completed work and a passed quality check (mark ready first)")
    existing = db.scalars(select(Invoice).where(Invoice.ro_id == ro.id, Invoice.status.in_(["draft", "issued"]))).first()
    if existing:
        return existing
    inv = Invoice(dealership_id=ro.dealership_id, ro_id=ro.id, customer_id=ro.customer_id, status="draft",
                  tax_rate_bp=tax_rate(db, ro.dealership_id))
    db.add(inv)
    db.flush()
    items = []
    for j in db.scalars(select(Job).where(Job.ro_id == ro.id, Job.status == "completed", Job.authorized.is_(True))
                        .order_by(Job.id)):
        qi = db.get(QuoteItem, j.quote_item_id) if j.quote_item_id else None
        if qi is not None and qi.decision != "approved":
            continue
        labor = qi.labor_paise if qi else j.labor_paise
        items.append(InvoiceItem(invoice_id=inv.id, category="labor", description=f"{j.code} – {j.name} (labour)",
                                 qty=1, unit_price_paise=labor, job_id=j.id, quote_item_id=qi.id if qi else None))
        quoted_prices = {p["sku"]: int(p["unit_price_paise"]) for p in (qi.parts or [])} if qi else {}
        for jp, p in db.execute(select(JobPart, Part).join(Part, Part.id == JobPart.part_id)
                                .where(JobPart.job_id == j.id, JobPart.status == "issued")):
            unit = quoted_prices.get(p.sku, p.unit_price_paise)
            items.append(InvoiceItem(invoice_id=inv.id, category="parts", description=p.name, qty=jp.qty,
                                     unit_price_paise=unit, job_id=j.id, quote_item_id=qi.id if qi else None))
    if not items:
        raise HTTPException(409, "No completed, authorized work to invoice")
    for it in items:
        it.discount_paise = it.discount_paise or 0
    recompute(inv, items)
    for it in items:
        db.add(it)
    db.flush()
    emit(db, ro.dealership_id, "invoice.drafted", actor=user, entity="invoice", entity_id=inv.id,
         payload={"invoice_id": inv.id, "ro_id": ro.id}, roles=("manager",), planning=False)
    return inv


def items_of(db, inv) -> list[InvoiceItem]:
    return list(db.scalars(select(InvoiceItem).where(InvoiceItem.invoice_id == inv.id).order_by(InvoiceItem.id)))


def set_discount(db, user, inv: Invoice, item_id: int, discount_paise: int):
    if inv.status != "draft":
        raise HTTPException(409, "Issued invoices are immutable; use a credit note")
    it = db.get(InvoiceItem, item_id)
    if it is None or it.invoice_id != inv.id:
        raise HTTPException(404, "Line not found")
    if discount_paise < 0:
        raise HTTPException(422, "Discount must be non-negative")
    it.discount_paise = int(discount_paise)
    recompute(inv, items_of(db, inv))
    inv.revision += 1
    return inv


def validate_against_quotes(db, inv: Invoice, items: list[InvoiceItem]):
    by_qi: dict[int, int] = {}
    for it in items:
        if it.quote_item_id:
            by_qi[it.quote_item_id] = by_qi.get(it.quote_item_id, 0) + it.qty * it.unit_price_paise - it.discount_paise
    for qid, amount in by_qi.items():
        qi = db.get(QuoteItem, qid)
        if qi.decision != "approved":
            raise HTTPException(409, f"Quote item '{qi.description}' was not approved")
        if amount > qi.parts_paise + qi.labor_paise:
            raise HTTPException(409, f"Charges for '{qi.description}' exceed the approved quote "
                                     f"(₹{amount / 100:,.2f} > ₹{(qi.parts_paise + qi.labor_paise) / 100:,.2f}); "
                                     "fresh customer consent required")


def issue(db: Session, user: User, inv: Invoice) -> Invoice:
    db.execute(select(Invoice).where(Invoice.id == inv.id).with_for_update())
    db.refresh(inv)
    if inv.status != "draft":
        raise HTTPException(409, "Invoice already issued")
    items = items_of(db, inv)
    recompute(inv, items)
    validate_against_quotes(db, inv, items)
    now = timeutil.now(db, inv.dealership_id)
    year = timeutil.local_date(now, timeutil.tz(db.get(Dealership, inv.dealership_id))).year
    inv.number = f"INV-{year}-{next_number(db, inv.dealership_id, f'inv{year}'):04d}"
    inv.status, inv.issued_at = "issued", now
    labor_net = sum(i.qty * i.unit_price_paise - i.discount_paise for i in items if i.category == "labor")
    parts_net = sum(i.qty * i.unit_price_paise - i.discount_paise for i in items if i.category == "parts")
    ledger.post(db, inv.dealership_id, source_type="invoice", source_id=inv.id, source_ref=f"INVOICE-{inv.number}",
                memo=f"Invoice {inv.number} issued", posted_at=now,
                lines=[("1100", inv.total_paise, 0), ("4000", 0, labor_net), ("4100", 0, parts_net),
                       ("2100", 0, inv.tax_paise)])
    ro = db.get(RepairOrder, inv.ro_id)
    ro.status = "invoiced" if ro.status == "ready" else ro.status
    ev = emit(db, inv.dealership_id, "invoice.issued", actor=user, entity="invoice", entity_id=inv.id,
              payload={"invoice_id": inv.id, "number": inv.number, "ro_id": ro.id}, roles=("manager",),
              users=_cust_users(db, inv.customer_id), planning=False)
    notify(db, ev, _cust_users(db, inv.customer_id), "invoice.issued", f"Invoice {inv.number} is ready",
           f"Total ₹{inv.total_paise / 100:,.2f} for {ro.number}. You can pay online or at the desk.",
           {"invoice_id": inv.id}, channels=("in_app", "email"))
    return inv


def _get_inv_locked(db, inv_id) -> Invoice:
    inv = db.scalars(select(Invoice).where(Invoice.id == inv_id).with_for_update()).one_or_none()
    if inv is None:
        raise HTTPException(404, "Invoice not found")
    return inv


def record_payment(db: Session, user: User, inv_id: int, *, amount_paise: int, method: str, idempotency_key: str,
                   reference: str | None = None, simulate: str = "success") -> tuple[Payment, bool]:
    """Returns (payment, created). Idempotent by key: a retry returns the original result without a second capture."""
    if not idempotency_key or len(idempotency_key) < 8:
        raise HTTPException(422, "Idempotency-Key header (>= 8 chars) is required")
    prior = db.scalars(select(Payment).where(Payment.idempotency_key == idempotency_key)).one_or_none()
    if prior:
        if prior.invoice_id != inv_id or prior.amount_paise != amount_paise:
            raise HTTPException(409, "Idempotency key reused with different parameters")
        return prior, False
    inv = _get_inv_locked(db, inv_id)
    if inv.status != "issued":
        raise HTTPException(409, "Only issued invoices can be paid")
    if method not in ("simulator", "cash", "upi", "external"):
        raise HTTPException(422, "Unknown payment method")
    if method != "simulator" and user.role != "manager":
        raise HTTPException(403, "Only a manager can record offline payments")
    if method != "simulator" and not (reference or "").strip() and method != "cash":
        raise HTTPException(422, "UPI/external payments need the external reference")
    if amount_paise <= 0:
        raise HTTPException(422, "Amount must be positive")
    bal = balance(inv)
    if amount_paise > bal:
        raise HTTPException(409, f"Amount exceeds outstanding balance (₹{bal / 100:,.2f})")
    ref = f"PAY-{uuid.uuid4().hex[:10].upper()}"
    if reference and method in ("upi", "external"):
        if db.scalars(select(Payment).where(Payment.reference == f"EXT-{reference.strip()}")).first():
            raise HTTPException(409, "This external payment reference was already recorded")
        ref = f"EXT-{reference.strip()}"
    now = timeutil.now(db, inv.dealership_id)
    ok = simulate != "fail" if method == "simulator" else True
    pay = Payment(dealership_id=inv.dealership_id, invoice_id=inv.id, kind="payment", method=method,
                  amount_paise=amount_paise, status="succeeded" if ok else "failed", reference=ref,
                  idempotency_key=idempotency_key, recorded_by=user.id,
                  failure_reason=None if ok else "Simulated decline (demo simulator)", created_at=now)
    db.add(pay)
    db.flush()
    if ok:
        inv.paid_paise += amount_paise
        inv.revision += 1
        ledger.post(db, inv.dealership_id, source_type="payment", source_id=pay.id, source_ref=f"PAYMENT-{ref}",
                    memo=f"Payment {ref} for {inv.number} ({method})", posted_at=now,
                    lines=[("1000", amount_paise, 0), ("1100", 0, amount_paise)])
        ev = emit(db, inv.dealership_id, "payment.recorded", actor=user, entity="invoice", entity_id=inv.id,
                  payload={"invoice_id": inv.id, "payment_id": pay.id, "status": payment_status(inv)},
                  roles=("manager",), users=_cust_users(db, inv.customer_id), planning=False)
        notify(db, ev, _cust_users(db, inv.customer_id), "payment.receipt", f"Payment received – {inv.number}",
               f"₹{amount_paise / 100:,.2f} received ({method}). Receipt {ref}. Balance ₹{balance(inv) / 100:,.2f}.",
               {"invoice_id": inv.id, "payment_id": pay.id}, channels=("in_app", "email"))
        notify(db, ev, users_with_role(db, inv.dealership_id, "manager"), "payment.recorded",
               f"Payment {ref} on {inv.number}", f"₹{amount_paise / 100:,.2f} via {method}", {"invoice_id": inv.id})
    else:
        emit(db, inv.dealership_id, "payment.failed", actor=user, entity="invoice", entity_id=inv.id,
             payload={"invoice_id": inv.id, "payment_id": pay.id}, roles=("manager",),
             users=_cust_users(db, inv.customer_id), planning=False)
    return pay, True


def refund(db: Session, user: User, inv_id: int, *, amount_paise: int, reason: str, idempotency_key: str) -> Payment:
    if user.role != "manager":
        raise HTTPException(403, "Only a manager can refund")
    if not reason.strip():
        raise HTTPException(422, "A refund reason is required")
    prior = db.scalars(select(Payment).where(Payment.idempotency_key == idempotency_key)).one_or_none()
    if prior:
        return prior
    inv = _get_inv_locked(db, inv_id)
    refundable = inv.paid_paise - inv.refunded_paise
    if amount_paise <= 0 or amount_paise > refundable:
        raise HTTPException(409, f"Refund must be between ₹0.01 and refundable amount ₹{refundable / 100:,.2f}")
    now = timeutil.now(db, inv.dealership_id)
    ref = f"RFD-{uuid.uuid4().hex[:10].upper()}"
    pay = Payment(dealership_id=inv.dealership_id, invoice_id=inv.id, kind="refund", method="cash",
                  amount_paise=amount_paise, status="succeeded", reference=ref, idempotency_key=idempotency_key,
                  recorded_by=user.id, reason=reason, created_at=now)
    db.add(pay)
    db.flush()
    inv.refunded_paise += amount_paise
    inv.revision += 1
    # reverses the cash receipt: receivable re-opened (or customer credit cleared after a credit note)
    ledger.post(db, inv.dealership_id, source_type="refund", source_id=pay.id, source_ref=f"REFUND-{ref}",
                memo=f"Refund {ref} on {inv.number}: {reason}", posted_at=now,
                lines=[("1100", amount_paise, 0), ("1000", 0, amount_paise)])
    ev = emit(db, inv.dealership_id, "payment.refunded", actor=user, entity="invoice", entity_id=inv.id,
              payload={"invoice_id": inv.id, "payment_id": pay.id}, roles=("manager",),
              users=_cust_users(db, inv.customer_id), planning=False)
    notify(db, ev, _cust_users(db, inv.customer_id), "payment.refund", f"Refund issued – {inv.number}",
           f"₹{amount_paise / 100:,.2f} refunded. Reason: {reason}. Reference {ref}.", {"invoice_id": inv.id},
           channels=("in_app", "email"))
    return pay


def credit_note(db: Session, user: User, inv_id: int, *, category: str, net_paise: int, reason: str) -> CreditNote:
    if user.role != "manager":
        raise HTTPException(403, "Only a manager can issue credit notes")
    if category not in ("labor", "parts") or net_paise <= 0 or not reason.strip():
        raise HTTPException(422, "Category, positive amount and reason are required")
    inv = _get_inv_locked(db, inv_id)
    if inv.status != "issued":
        raise HTTPException(409, "Credit notes apply to issued invoices")
    items = items_of(db, inv)
    cat_net = sum(i.qty * i.unit_price_paise - i.discount_paise for i in items if i.category == category)
    already = int(db.scalar(select(func.coalesce(func.sum(CreditNote.net_paise), 0)).where(
        CreditNote.invoice_id == inv.id, CreditNote.category == category)) or 0)
    if net_paise > cat_net - already:
        raise HTTPException(409, f"Credit exceeds remaining {category} amount (₹{(cat_net - already) / 100:,.2f})")
    tax = ledger.round_half_up(net_paise * inv.tax_rate_bp, 10000)
    now = timeutil.now(db, inv.dealership_id)
    year = timeutil.local_date(now, timeutil.tz(db.get(Dealership, inv.dealership_id))).year
    cn = CreditNote(dealership_id=inv.dealership_id, number=f"CN-{year}-{next_number(db, inv.dealership_id, f'cn{year}'):04d}",
                    invoice_id=inv.id, category=category, net_paise=net_paise, tax_paise=tax,
                    total_paise=net_paise + tax, reason=reason, created_by=user.id, created_at=now)
    db.add(cn)
    db.flush()
    inv.credited_paise += cn.total_paise
    inv.revision += 1
    ledger.post(db, inv.dealership_id, source_type="credit_note", source_id=cn.id, source_ref=f"CREDIT-{cn.number}",
                memo=f"Credit note {cn.number} on {inv.number}: {reason}", posted_at=now,
                lines=[("4000" if category == "labor" else "4100", net_paise, 0), ("2100", tax, 0),
                       ("1100", 0, cn.total_paise)])
    emit(db, inv.dealership_id, "invoice.credited", actor=user, entity="invoice", entity_id=inv.id,
         payload={"invoice_id": inv.id, "credit_note": cn.number}, roles=("manager",),
         users=_cust_users(db, inv.customer_id), planning=False)
    return cn


def void(db: Session, user: User, inv_id: int, reason: str) -> Invoice:
    inv = _get_inv_locked(db, inv_id)
    if inv.status != "issued":
        raise HTTPException(409, "Only issued invoices can be voided")
    if inv.paid_paise - inv.refunded_paise != 0 or inv.credited_paise:
        raise HTTPException(409, "Refund payments / resolve credit notes before voiding")
    if not reason.strip():
        raise HTTPException(422, "A reason is required")
    items = items_of(db, inv)
    labor = sum(i.qty * i.unit_price_paise - i.discount_paise for i in items if i.category == "labor")
    parts = sum(i.qty * i.unit_price_paise - i.discount_paise for i in items if i.category == "parts")
    now = timeutil.now(db, inv.dealership_id)
    ledger.post(db, inv.dealership_id, source_type="invoice_void", source_id=inv.id, source_ref=f"VOID-{inv.number}",
                memo=f"Void {inv.number}: {reason}", posted_at=now,
                lines=[("4000", labor, 0), ("4100", parts, 0), ("2100", inv.tax_paise, 0), ("1100", 0, inv.total_paise)])
    inv.status, inv.void_reason = "void", reason
    ro = db.get(RepairOrder, inv.ro_id)
    if ro.status == "invoiced":
        ro.status = "ready"
    emit(db, inv.dealership_id, "invoice.voided", actor=user, entity="invoice", entity_id=inv.id,
         payload={"invoice_id": inv.id, "reason": reason}, roles=("manager",), users=_cust_users(db, inv.customer_id),
         planning=False)
    return inv


def mark_ready(db: Session, user: User, ro: RepairOrder, qc_note: str):
    open_jobs = db.scalar(select(func.count()).select_from(Job).where(
        Job.ro_id == ro.id, Job.status.in_(["unscheduled", "scheduled", "active", "paused", "pending_auth"])))
    if open_jobs:
        raise HTTPException(409, f"{open_jobs} job(s) still open; complete or explicitly defer them first")
    if ro.status not in ("open", "active"):
        raise HTTPException(409, f"Repair order is {ro.status}")
    from ..models import Quote
    if db.scalars(select(Quote).where(Quote.ro_id == ro.id, Quote.status == "sent")).first():
        raise HTTPException(409, "A quote is awaiting the customer's decision")
    now = timeutil.now(db, ro.dealership_id)
    ro.qc_passed, ro.status, ro.ready_at = True, "ready", now
    ro.revision += 1
    zone = timeutil.tz(db.get(Dealership, ro.dealership_id))
    ev = emit(db, ro.dealership_id, "ro.ready", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "ro": ro.number, "qc": qc_note}, roles=("manager",),
              users=_cust_users(db, ro.customer_id), planning=False)
    v = db.get(Vehicle, ro.vehicle_id)
    notify(db, ev, _cust_users(db, ro.customer_id), "ro.ready", f"Your {v.make} {v.model} is ready",
           f"{ro.number} passed quality check at {timeutil.fmt_time(now, zone)}. Your invoice will follow shortly.",
           {"ro_id": ro.id}, channels=("in_app", "sms", "email"))
    return ro


def acknowledge_collection(db: Session, user: User, ro: RepairOrder):
    if ro.status not in ("ready", "invoiced"):
        raise HTTPException(409, "Vehicle is not ready for collection")
    if ro.collected_at:
        raise HTTPException(409, "Collection already recorded")
    ro.collected_at, ro.collection_ack_by = timeutil.now(db, ro.dealership_id), user.id
    ro.revision += 1
    emit(db, ro.dealership_id, "ro.collected", actor=user, entity="repair_order", entity_id=ro.id,
         payload={"ro_id": ro.id, "ro": ro.number}, roles=("manager",), users=_cust_users(db, ro.customer_id),
         planning=False)
    return ro


def close_ro(db: Session, user: User, ro: RepairOrder, reason: str | None):
    if ro.status not in ("invoiced", "ready"):
        raise HTTPException(409, "Only invoiced repair orders can be closed")
    if not ro.collected_at:
        raise HTTPException(409, "Record vehicle collection before closing")
    inv = db.scalars(select(Invoice).where(Invoice.ro_id == ro.id, Invoice.status == "issued")).first()
    outstanding = balance(inv) if inv else 0
    if outstanding > 0 and not (reason or "").strip():
        raise HTTPException(409, f"Outstanding balance ₹{outstanding / 100:,.2f}: closing requires an authorized reason")
    ro.status, ro.close_reason = "closed", reason
    ro.revision += 1
    appt = None
    if ro.appointment_id:
        from ..models import Appointment
        appt = db.get(Appointment, ro.appointment_id)
        appt.status = "completed"
    ev = emit(db, ro.dealership_id, "ro.closed", actor=user, entity="repair_order", entity_id=ro.id,
              payload={"ro_id": ro.id, "ro": ro.number, "outstanding_paise": outstanding, "reason": reason},
              roles=("manager",), users=_cust_users(db, ro.customer_id), planning=False)
    notify(db, ev, _cust_users(db, ro.customer_id), "ro.closed", f"Thank you – {ro.number} completed",
           "Your service visit is complete. Your receipt and service summary are available in Bills & Payments.",
           {"ro_id": ro.id})
    return ro


def render_pdf(db: Session, inv: Invoice) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet

    d = db.get(Dealership, inv.dealership_id)
    zone = timeutil.tz(d)
    ro = db.get(RepairOrder, inv.ro_id)
    c = db.get(Customer, inv.customer_id)
    v = db.get(Vehicle, ro.vehicle_id)
    items = items_of(db, inv)
    pays = list(db.scalars(select(Payment).where(Payment.invoice_id == inv.id, Payment.status == "succeeded")))
    cns = list(db.scalars(select(CreditNote).where(CreditNote.invoice_id == inv.id)))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=inv.number or "Draft invoice")
    ss = getSampleStyleSheet()
    rs = lambda p: f"Rs. {p / 100:,.2f}"  # noqa: E731
    el = [Paragraph(f"<b>{d.name}</b>", ss["Title"]),
          Paragraph(f"Tax invoice <b>{inv.number or 'DRAFT'}</b> &nbsp; Issued {timeutil.fmt_dt(inv.issued_at, zone) or '-'}"
                    f"{' &nbsp; <font color=red>VOID</font>' if inv.status == 'void' else ''}", ss["Normal"]),
          Spacer(1, 4 * mm),
          Paragraph(f"Customer: {c.name} &nbsp; | &nbsp; Vehicle: {v.make} {v.model} ({v.registration}) VIN {v.vin}"
                    f" &nbsp; | &nbsp; Repair order: {ro.number}", ss["Normal"]), Spacer(1, 5 * mm)]
    rows = [["Description", "Type", "Qty", "Unit", "Discount", "Tax", "Total"]]
    for it in items:
        rows.append([Paragraph(it.description, ss["BodyText"]), it.category, str(it.qty), rs(it.unit_price_paise),
                     rs(it.discount_paise), rs(it.tax_paise), rs(it.line_total_paise)])
    t = Table(rows, colWidths=[62 * mm, 16 * mm, 10 * mm, 22 * mm, 20 * mm, 20 * mm, 24 * mm], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#455230")),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                           ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#CBD5E1")),
                           ("ALIGN", (2, 1), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    el += [t, Spacer(1, 5 * mm)]
    summary = [["Subtotal", rs(inv.subtotal_paise)], ["Discounts", "-" + rs(inv.discount_paise)],
               [f"GST @ {inv.tax_rate_bp / 100:.2f}% (illustrative)", rs(inv.tax_paise)],
               ["Invoice total", rs(inv.total_paise)]]
    for cn in cns:
        summary.append([f"Credit note {cn.number}", "-" + rs(cn.total_paise)])
    summary += [["Paid", rs(inv.paid_paise)], ["Refunded", rs(inv.refunded_paise)], ["Balance due", rs(balance(inv))]]
    st = Table(summary, colWidths=[60 * mm, 34 * mm], hAlign="RIGHT")
    st.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                            ("LINEABOVE", (0, 3), (-1, 3), 0.6, colors.black)]))
    el += [st, Spacer(1, 5 * mm)]
    if pays:
        el.append(Paragraph("Payments / refunds: " + "; ".join(
            f"{p.kind} {p.reference} {rs(p.amount_paise)} ({p.method}) {timeutil.fmt_dt(p.created_at, zone)}" for p in pays),
            ss["BodyText"]))
    el.append(Spacer(1, 4 * mm))
    el.append(Paragraph("Demo document generated by BaySync. Tax treatment is illustrative and not a statutory "
                        "compliance claim. Payments made through the demo simulator are not real transactions.",
                        ss["Italic"]))
    doc.build(el)
    return buf.getvalue()
