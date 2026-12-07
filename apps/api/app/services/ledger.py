"""Small double-entry journal. Integer paise only. Every entry balances and has a unique source_ref;
entries are written in the same transaction as the financial event that causes them."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import JobPart, JournalEntry, JournalLine, LedgerAccount, Part

ACCOUNTS = [
    ("1000", "Cash / Bank", "asset"),
    ("1100", "Accounts receivable", "asset"),
    ("1200", "Parts inventory", "asset"),
    ("2000", "Accounts payable (suppliers)", "liability"),
    ("2100", "GST output tax payable", "liability"),
    ("3000", "Owner equity (opening balances)", "equity"),
    ("4000", "Service (labour) revenue", "revenue"),
    ("4100", "Parts revenue", "revenue"),
    ("5000", "Cost of parts sold", "expense"),
]


def round_half_up(numer: int, denom: int) -> int:
    """Integer division rounding half away from zero (explicit rounding rule for tax)."""
    if denom <= 0:
        raise ValueError("denominator must be positive")
    sign = -1 if numer < 0 else 1
    q, r = divmod(abs(numer), denom)
    if r * 2 >= denom:
        q += 1
    return sign * q


def ensure_accounts(db: Session, dealership_id: int):
    have = {a.code for a in db.scalars(select(LedgerAccount).where(LedgerAccount.dealership_id == dealership_id))}
    for code, name, typ in ACCOUNTS:
        if code not in have:
            db.add(LedgerAccount(dealership_id=dealership_id, code=code, name=name, type=typ))
    db.flush()


def _acct(db, did, code) -> int:
    a = db.scalars(select(LedgerAccount).where(LedgerAccount.dealership_id == did, LedgerAccount.code == code)).one_or_none()
    if a is None:
        ensure_accounts(db, did)
        a = db.scalars(select(LedgerAccount).where(LedgerAccount.dealership_id == did, LedgerAccount.code == code)).one()
    return a.id


def post(db: Session, did: int, *, source_type: str, source_id: int | None, source_ref: str, memo: str,
         lines: list[tuple[str, int, int]], posted_at=None) -> JournalEntry:
    """lines: (account code, debit, credit). Rejects unbalanced or empty entries."""
    lines = [(c, int(d), int(cr)) for c, d, cr in lines if d or cr]
    if not lines:
        raise HTTPException(422, "Empty journal entry")
    dr = sum(d for _, d, _ in lines)
    cr = sum(c for _, _, c in lines)
    if dr != cr:
        raise HTTPException(500, f"Unbalanced journal entry {source_ref}: {dr} != {cr}")
    existing = db.scalars(select(JournalEntry).where(JournalEntry.dealership_id == did,
                                                     JournalEntry.source_ref == source_ref)).one_or_none()
    if existing:
        return existing  # idempotent per source event
    e = JournalEntry(dealership_id=did, source_type=source_type, source_id=source_id, source_ref=source_ref, memo=memo)
    if posted_at is not None:
        e.posted_at = posted_at
    db.add(e)
    db.flush()
    for code, d, c in lines:
        db.add(JournalLine(entry_id=e.id, account_id=_acct(db, did, code), debit_paise=d, credit_paise=c))
    db.flush()
    return e


def post_cogs(db: Session, did: int, jp: JobPart, part: Part):
    cost = part.unit_cost_paise * jp.qty
    post(db, did, source_type="part_issue", source_id=jp.id, source_ref=f"ISSUE-JP{jp.id}",
         memo=f"Parts consumed: {part.name} x{jp.qty} (job part {jp.id})",
         lines=[("5000", cost, 0), ("1200", 0, cost)])


def post_inventory_receipt(db: Session, did: int, jp: JobPart, part: Part):
    cost = part.unit_cost_paise * jp.qty
    post(db, did, source_type="part_receipt", source_id=jp.id, source_ref=f"RECEIPT-JP{jp.id}-R{jp.revision}",
         memo=f"Parts received: {part.name} x{jp.qty} from {jp.supplier or 'supplier'}",
         lines=[("1200", cost, 0), ("2000", 0, cost)])


def trial_balance(db: Session, did: int) -> list[dict]:
    from sqlalchemy import func
    rows = db.execute(select(LedgerAccount.code, LedgerAccount.name, LedgerAccount.type,
                             func.coalesce(func.sum(JournalLine.debit_paise), 0),
                             func.coalesce(func.sum(JournalLine.credit_paise), 0))
                      .join(JournalLine, JournalLine.account_id == LedgerAccount.id, isouter=True)
                      .where(LedgerAccount.dealership_id == did)
                      .group_by(LedgerAccount.code, LedgerAccount.name, LedgerAccount.type)
                      .order_by(LedgerAccount.code)).all()
    return [{"code": c, "name": n, "type": t, "debit_paise": int(d), "credit_paise": int(cr),
             "balance_paise": int(d) - int(cr)} for c, n, t, d, cr in rows]
