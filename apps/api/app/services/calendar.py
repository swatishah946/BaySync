"""Workshop calendar: dealership opening hours and service-date helpers (real calendar dates)."""
from __future__ import annotations

import datetime as dt

from .. import timeutil
from ..models import Dealership

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_HOURS = {d: ["09:00", "18:00"] for d in DAYS[:6]} | {"sun": None}


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def hours(d: Dealership) -> dict:
    h = (d.settings or {}).get("hours") or {}
    return {k: h.get(k, DEFAULT_HOURS[k]) for k in DAYS}


def day_hours(d: Dealership, date: dt.date) -> tuple[int, int] | None:
    """(open_min, close_min) in local minutes for the date, or None when closed."""
    closed = set((d.settings or {}).get("closed_dates") or [])
    if str(date) in closed:
        return None
    h = hours(d)[DAYS[date.weekday()]]
    return (_hm(h[0]), _hm(h[1])) if h else None


def is_open(d: Dealership, now: dt.datetime) -> bool:
    zone = timeutil.tz(d)
    date = timeutil.local_date(now, zone)
    h = day_hours(d, date)
    m = timeutil.to_min(now, date, zone)
    return bool(h and h[0] <= m < h[1])


def next_open_day(d: Dealership, date: dt.date, include_today: bool = True) -> dt.date:
    x = date if include_today else date + dt.timedelta(days=1)
    for _ in range(14):
        if day_hours(d, x):
            return x
        x += dt.timedelta(days=1)
    return x


def hours_table(d: Dealership) -> list[dict]:
    out = []
    for k in DAYS:
        h = hours(d)[k]
        label = "Closed" if not h else f"{timeutil.fmt_min_label(_hm(h[0]))} – {timeutil.fmt_min_label(_hm(h[1]))}"
        out.append({"day": k.capitalize(), "label": label, "open": bool(h)})
    return out
