"""Test-harness clock (mounted only when TQ_TEST_CLOCK=true; refused in production by config).

Automated tests and the e2e harness use this to reproduce time boundaries (expiry, no-show grace, overruns).
It is not part of the product: no UI, no menu, not available in normal installations."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import timeutil
from ..db import get_db
from ..events import emit
from ..models import TestClock, User
from ..security import manager_only
from ..views import zone_of

router = APIRouter(prefix="/api/_test", tags=["test-harness"])


class TestClockIn(BaseModel):
    set_time: str | None = None        # "HH:MM" local on the pinned date
    advance_minutes: int | None = None
    date: str | None = None            # "YYYY-MM-DD"
    running: bool | None = None
    real: bool = False                 # remove the pin: back to real time


@router.post("/clock")
def set_clock(body: TestClockIn, user: User = Depends(manager_only), db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    c = db.get(TestClock, user.dealership_id)
    if body.real:
        if c:
            db.delete(c)
        db.commit()
        return {"now": timeutil.real_now().isoformat()}
    now = timeutil.now(db, user.dealership_id)
    if c is None:
        c = TestClock(dealership_id=user.dealership_id, anchor_real=timeutil.real_now(), anchor_demo=now, speed=0)
        db.add(c)
    date = dt.date.fromisoformat(body.date) if body.date else timeutil.local_date(now, zone)
    target = now
    if body.set_time:
        h, m = [int(x) for x in body.set_time.split(":")]
        target = dt.datetime.combine(date, dt.time(h, m), tzinfo=zone).astimezone(dt.timezone.utc)
    elif body.advance_minutes:
        if not 1 <= body.advance_minutes <= 600:
            raise HTTPException(422, "Advance 1–600 minutes")
        target = now + dt.timedelta(minutes=body.advance_minutes)
    c.anchor_real, c.anchor_demo = timeutil.real_now(), target
    if body.running is not None:
        c.speed = 1 if body.running else 0
    emit(db, user.dealership_id, "clock.changed", actor=user, payload={"now": target.isoformat()},
         roles=("manager", "technician", "parts", "customer"), planning=False)
    db.commit()
    return {"now": target.isoformat(), "label": timeutil.fmt_time(target, zone)}


@router.post("/reset")
def reset(user: User = Depends(manager_only), db: Session = Depends(get_db)):
    """Test harness only: rebuild the practice workshop for today with the clock pinned at 09:40 (paused)."""
    from ..db import SessionLocal
    from ..seed import reset_all, seed
    zone = zone_of(db, user.dealership_id)
    today = timeutil.local_date(timeutil.real_now(), zone)
    db.close()
    with SessionLocal() as s2:
        reset_all(s2)
        seed(s2, date=today, shift=0, mode="live")
    return {"ok": True}
