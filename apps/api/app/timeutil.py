from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from .config import get_settings
from .models import TestClock, Dealership

UTC = dt.timezone.utc


def tz(dealership: Dealership | str) -> ZoneInfo:
    return ZoneInfo(dealership if isinstance(dealership, str) else (dealership.timezone or "Asia/Kolkata"))


def to_min(t: dt.datetime | None, date: dt.date, zone: ZoneInfo) -> int | None:
    if t is None:
        return None
    local = t.astimezone(zone)
    midnight = dt.datetime.combine(date, dt.time(0), tzinfo=zone)
    return int((local - midnight).total_seconds() // 60)


def from_min(m: int, date: dt.date, zone: ZoneInfo) -> dt.datetime:
    midnight = dt.datetime.combine(date, dt.time(0), tzinfo=zone)
    return (midnight + dt.timedelta(minutes=int(m))).astimezone(UTC)


def fmt_time(t: dt.datetime | None, zone: ZoneInfo) -> str | None:
    if t is None:
        return None
    return t.astimezone(zone).strftime("%I:%M %p")


def fmt_dt(t: dt.datetime | None, zone: ZoneInfo) -> str | None:
    if t is None:
        return None
    return t.astimezone(zone).strftime("%d %b %Y, %I:%M %p")


def real_now() -> dt.datetime:
    return dt.datetime.now(UTC)


def now(db: Session | None = None, dealership_id: int | None = None) -> dt.datetime:
    """Authoritative time: the real server clock (UTC), displayed in the dealership's timezone.

    The automated test harness (TQ_TEST_CLOCK=true, never in production) may pin time per dealership via the
    test_clock table so tests can reproduce boundary cases. Normal installations never read that table."""
    if db is not None and dealership_id is not None and get_settings().test_clock:
        c = db.get(TestClock, dealership_id)
        if c is not None:
            ar, ad, sp = c.anchor_real, c.anchor_demo, int(c.speed)
            _TEST_LAST["now"] = lambda: ad + (real_now() - ar) * sp
            return _TEST_LAST["now"]()
    return real_now()


def record_now() -> dt.datetime:
    """Timestamp for persisted records (real time; under the test harness, the most recently pinned test time)."""
    if get_settings().test_clock and _TEST_LAST.get("now") is not None:
        return _TEST_LAST["now"]()
    return real_now()


_TEST_LAST: dict = {}


def fmt_date(d: dt.date) -> str:
    return d.strftime("%a, %d %b %Y")


def local_date(t: dt.datetime, zone: ZoneInfo) -> dt.date:
    return t.astimezone(zone).date()


def fmt_min_label(m: int) -> str:
    h, mm = divmod(int(m), 60)
    return dt.time(h % 24, mm).strftime("%I:%M %p").lstrip("0")
