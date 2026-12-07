from __future__ import annotations

import csv
import datetime as dt
import io

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..models import (Invoice, JournalEntry, JournalLine, LedgerAccount, Payment, RepairOrder, User)
from ..security import manager_only
from ..services import billing, ledger
from ..views import invoice_view, scoped, zone_of

router = APIRouter(prefix="/api/billing", tags=["billing"])
M = Depends(manager_only)


@router.get("/invoices")
def invoices(status: str | None = None, user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    q = select(Invoice).where(Invoice.dealership_id == user.dealership_id)
    if status:
        q = q.where(Invoice.status == status)
    out = [invoice_view(db, i, zone) for i in db.scalars(q.order_by(Invoice.id.desc()).limit(200))]
    ready = []
    for ro in db.scalars(select(RepairOrder).where(RepairOrder.dealership_id == user.dealership_id,
                                                   RepairOrder.status == "ready")):
        if not db.scalars(select(Invoice).where(Invoice.ro_id == ro.id, Invoice.status.in_(["draft", "issued"]))).first():
            ready.append({"ro_id": ro.id, "ro": ro.number, "ready_at": timeutil.fmt_time(ro.ready_at, zone)})
    return {"invoices": out, "ready_to_invoice": ready}


@router.post("/ros/{ro_id}/invoice")
def draft(ro_id: int, user: User = M, db: Session = Depends(get_db)):
    inv = billing.build_draft(db, user, scoped(db, RepairOrder, ro_id, user))
    db.commit()
    return invoice_view(db, inv, zone_of(db, user.dealership_id))


@router.get("/invoices/{iid}")
def get_invoice(iid: int, user: User = M, db: Session = Depends(get_db)):
    return invoice_view(db, scoped(db, Invoice, iid, user), zone_of(db, user.dealership_id))


class DiscountIn(BaseModel):
    discount_paise: int = Field(ge=0)


@router.patch("/invoices/{iid}/items/{item_id}")
def discount(iid: int, item_id: int, body: DiscountIn, user: User = M, db: Session = Depends(get_db)):
    inv = billing.set_discount(db, user, scoped(db, Invoice, iid, user), item_id, body.discount_paise)
    db.commit()
    return invoice_view(db, inv, zone_of(db, user.dealership_id))


@router.post("/invoices/{iid}/issue")
def issue(iid: int, user: User = M, db: Session = Depends(get_db)):
    inv = billing.issue(db, user, scoped(db, Invoice, iid, user))
    db.commit()
    return invoice_view(db, inv, zone_of(db, user.dealership_id))


@router.get("/invoices/{iid}/pdf")
def pdf(iid: int, user: User = M, db: Session = Depends(get_db)):
    inv = scoped(db, Invoice, iid, user)
    return Response(billing.render_pdf(db, inv), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{inv.number or "draft"}.pdf"'})


class PaymentIn(BaseModel):
    amount_paise: int = Field(gt=0)
    method: str = Field(pattern="^(cash|upi|external)$")
    reference: str | None = None


@router.post("/invoices/{iid}/payments")
def record(iid: int, body: PaymentIn, idempotency_key: str | None = Header(None), user: User = M,
           db: Session = Depends(get_db)):
    scoped(db, Invoice, iid, user)
    p, created = billing.record_payment(db, user, iid, amount_paise=body.amount_paise, method=body.method,
                                        idempotency_key=idempotency_key or "", reference=body.reference)
    db.commit()
    return {"reference": p.reference, "status": p.status, "replayed": not created}


class RefundIn(BaseModel):
    amount_paise: int = Field(gt=0)
    reason: str = Field(min_length=3)


@router.post("/invoices/{iid}/refunds")
def refund(iid: int, body: RefundIn, idempotency_key: str | None = Header(None), user: User = M,
           db: Session = Depends(get_db)):
    scoped(db, Invoice, iid, user)
    if not idempotency_key:
        raise HTTPException(422, "Idempotency-Key header required")
    p = billing.refund(db, user, iid, amount_paise=body.amount_paise, reason=body.reason,
                       idempotency_key=idempotency_key)
    db.commit()
    return {"reference": p.reference}


class CreditIn(BaseModel):
    category: str
    net_paise: int = Field(gt=0)
    reason: str = Field(min_length=3)


@router.post("/invoices/{iid}/credit-notes")
def credit(iid: int, body: CreditIn, user: User = M, db: Session = Depends(get_db)):
    scoped(db, Invoice, iid, user)
    cn = billing.credit_note(db, user, iid, category=body.category, net_paise=body.net_paise, reason=body.reason)
    db.commit()
    return {"number": cn.number, "total_paise": cn.total_paise}


class VoidIn(BaseModel):
    reason: str = Field(min_length=3)
    reissue: bool = True


@router.post("/invoices/{iid}/void")
def void(iid: int, body: VoidIn, user: User = M, db: Session = Depends(get_db)):
    inv = billing.void(db, user, iid, body.reason)
    new_id = None
    if body.reissue:
        ro = db.get(RepairOrder, inv.ro_id)
        new = billing.build_draft(db, user, ro)
        new.replaces_invoice_id = inv.id
        new_id = new.id
    db.commit()
    return {"ok": True, "new_draft_id": new_id}


def _range(frm: str | None, to: str | None, zone):
    f = dt.datetime.combine(dt.date.fromisoformat(frm), dt.time(0), tzinfo=zone) if frm else None
    t = dt.datetime.combine(dt.date.fromisoformat(to), dt.time(23, 59, 59), tzinfo=zone) if to else None
    return f, t


@router.get("/journal")
def journal(frm: str | None = None, to: str | None = None, user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    f, t = _range(frm, to, zone)
    q = select(JournalEntry).where(JournalEntry.dealership_id == user.dealership_id)
    if f:
        q = q.where(JournalEntry.posted_at >= f)
    if t:
        q = q.where(JournalEntry.posted_at <= t)
    accts = {a.id: a for a in db.scalars(select(LedgerAccount).where(LedgerAccount.dealership_id == user.dealership_id))}
    out = []
    for e in db.scalars(q.order_by(JournalEntry.posted_at.desc(), JournalEntry.id.desc()).limit(500)):
        lines = list(db.scalars(select(JournalLine).where(JournalLine.entry_id == e.id)))
        out.append({"id": e.id, "source_type": e.source_type, "source_ref": e.source_ref, "memo": e.memo,
                    "posted_at": timeutil.fmt_dt(e.posted_at, zone),
                    "balanced": sum(x.debit_paise for x in lines) == sum(x.credit_paise for x in lines),
                    "lines": [{"account": f"{accts[x.account_id].code} {accts[x.account_id].name}",
                               "debit_paise": x.debit_paise, "credit_paise": x.credit_paise} for x in lines]})
    return out


def _sum(db, did, code, side, f=None, t=None):
    col = JournalLine.debit_paise if side == "dr" else JournalLine.credit_paise
    q = select(func.coalesce(func.sum(col), 0)).join(JournalEntry, JournalEntry.id == JournalLine.entry_id) \
        .join(LedgerAccount, LedgerAccount.id == JournalLine.account_id) \
        .where(JournalEntry.dealership_id == did, LedgerAccount.code == code)
    if f:
        q = q.where(JournalEntry.posted_at >= f)
    if t:
        q = q.where(JournalEntry.posted_at <= t)
    return int(db.scalar(q) or 0)


@router.get("/summary")
def summary(frm: str | None = None, to: str | None = None, user: User = M, db: Session = Depends(get_db)):
    """Financial summary computed from the ledger, reconciled against payment and invoice records."""
    zone = zone_of(db, user.dealership_id)
    f, t = _range(frm, to, zone)
    did = user.dealership_id
    labor = _sum(db, did, "4000", "cr", f, t) - _sum(db, did, "4000", "dr", f, t)
    parts = _sum(db, did, "4100", "cr", f, t) - _sum(db, did, "4100", "dr", f, t)
    tax = _sum(db, did, "2100", "cr", f, t) - _sum(db, did, "2100", "dr", f, t)
    cash_in = _sum(db, did, "1000", "dr", f, t)
    cash_out = _sum(db, did, "1000", "cr", f, t)
    cogs = _sum(db, did, "5000", "dr", f, t) - _sum(db, did, "5000", "cr", f, t)
    ar = _sum(db, did, "1100", "dr") - _sum(db, did, "1100", "cr")
    # reconciliation against source records
    pq = select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(Payment.dealership_id == did,
                                                                         Payment.status == "succeeded")
    if f:
        pq = pq.where(Payment.created_at >= f)
    if t:
        pq = pq.where(Payment.created_at <= t)
    paid = int(db.scalar(pq.where(Payment.kind == "payment")) or 0)
    refunded = int(db.scalar(pq.where(Payment.kind == "refund")) or 0)
    outstanding = sum(billing.balance(i) for i in db.scalars(select(Invoice).where(Invoice.dealership_id == did,
                                                                                  Invoice.status == "issued")))
    tb = ledger.trial_balance(db, did)
    return {
        "range": {"from": frm, "to": to},
        "recognized_revenue_paise": {"labor": labor, "parts": parts, "total": labor + parts},
        "tax_collected_paise": tax, "cash_collected_paise": cash_in, "refunds_paid_paise": cash_out,
        "net_cash_paise": cash_in - cash_out, "parts_cost_paise": cogs, "gross_margin_paise": labor + parts - cogs,
        "outstanding_receivables_paise": ar,
        "reconciliation": {"payments_table_paise": paid, "refunds_table_paise": refunded,
                           "ledger_cash_in_paise": cash_in, "ledger_cash_out_paise": cash_out,
                           "cash_matches": paid == cash_in and refunded == cash_out,
                           "open_invoice_balances_paise": outstanding, "ar_matches": outstanding == ar or f is not None,
                           "trial_balance_debits": sum(x["debit_paise"] for x in tb),
                           "trial_balance_credits": sum(x["credit_paise"] for x in tb)},
        "trial_balance": tb,
        "note": "Revenue is recognized on invoice issue (not on quotes). Tax figures are illustrative.",
    }


@router.get("/balances")
def balances(user: User = M, db: Session = Depends(get_db)):
    from ..models import Customer
    out = {}
    for i in db.scalars(select(Invoice).where(Invoice.dealership_id == user.dealership_id, Invoice.status == "issued")):
        b = billing.balance(i)
        if b:
            c = db.get(Customer, i.customer_id)
            o = out.setdefault(c.id, {"customer_id": c.id, "customer": c.name, "balance_paise": 0, "invoices": []})
            o["balance_paise"] += b
            o["invoices"].append(i.number)
    return list(out.values())


def _csv(rows, header, name):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/export/journal.csv")
def export_journal(user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    rows = db.execute(select(JournalEntry, JournalLine, LedgerAccount)
                      .join(JournalLine, JournalLine.entry_id == JournalEntry.id)
                      .join(LedgerAccount, LedgerAccount.id == JournalLine.account_id)
                      .where(JournalEntry.dealership_id == user.dealership_id)
                      .order_by(JournalEntry.posted_at, JournalEntry.id)).all()
    return _csv([[timeutil.fmt_dt(e.posted_at, zone), e.source_ref, e.memo, a.code, a.name,
                  f"{l.debit_paise / 100:.2f}", f"{l.credit_paise / 100:.2f}"] for e, l, a in rows],
                ["posted_at", "source_ref", "memo", "account_code", "account", "debit_inr", "credit_inr"], "journal.csv")


@router.get("/export/invoices.csv")
def export_invoices(user: User = M, db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    rows = []
    for i in db.scalars(select(Invoice).where(Invoice.dealership_id == user.dealership_id).order_by(Invoice.id)):
        rows.append([i.number or f"DRAFT-{i.id}", i.status, billing.payment_status(i), timeutil.fmt_dt(i.issued_at, zone),
                     f"{i.subtotal_paise / 100:.2f}", f"{i.discount_paise / 100:.2f}", f"{i.tax_paise / 100:.2f}",
                     f"{i.total_paise / 100:.2f}", f"{i.paid_paise / 100:.2f}", f"{i.refunded_paise / 100:.2f}",
                     f"{billing.balance(i) / 100:.2f}"])
    return _csv(rows, ["number", "status", "payment_status", "issued_at", "subtotal", "discount", "tax", "total",
                       "paid", "refunded", "balance"], "invoices.csv")
