"""Pure scheduling domain types.

All times are integer minutes from local midnight of the planning date
(dealership timezone). The DB layer converts timestamps to/from minutes.
Nothing in this package touches the database, so the planner, Guardian,
risk simulator and impact simulation all share the same model.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

Interval = tuple[int, int]


@dataclass
class TechSpec:
    id: int
    name: str
    skills: dict[str, int]                 # skill -> proficiency 1..5
    certs: set[str]
    windows: list[Interval]                # available productive windows (shift minus breaks/absences)
    shift: Interval = (540, 1080)


@dataclass
class BaySpec:
    id: int
    code: str
    caps: set[str]
    windows: list[Interval]


@dataclass
class JobSpec:
    id: int
    code: str
    ro_id: int
    name: str
    skill: str
    min_prof: int
    cert: Optional[str]
    bay_cap: str
    duration: int                          # planning duration (remaining minutes)
    priority: int = 3                      # 1 (low) .. 5 (urgent)
    status: str = "scheduled"
    authorized: bool = True
    interruptible: bool = False
    vehicle_ready: int = 0                 # earliest minute the vehicle is available
    parts_ready: Optional[int] = 0         # None = no credible part source -> cannot schedule
    dep_job_id: Optional[int] = None
    waiting: bool = False                  # customer waiting on site
    pinned_tech: Optional[int] = None      # paused non-interruptible work must stay with this tech
    parts_note: str = ""
    sourcing_cost_paise: int = 0           # incremental sourcing cost this job relies on


@dataclass(frozen=True)
class Assignment:
    job_id: int
    tech_id: int
    bay_id: int
    start: int
    end: int
    locked: bool = False

    def key(self):
        return (self.job_id, self.tech_id, self.bay_id, self.start, self.end)

    def to_dict(self):
        return asdict(self)


@dataclass
class Snapshot:
    date: str
    now: int
    day_start: int
    day_end: int
    techs: dict[int, TechSpec]
    bays: dict[int, BaySpec]
    jobs: dict[int, JobSpec]               # plannable jobs (authorized, not completed/deferred/declined)
    published: dict[int, Assignment]       # current published assignments (may be stale vs facts)
    fixed: dict[int, Assignment] = field(default_factory=dict)   # active work (immutable in planning)
    locked: dict[int, Assignment] = field(default_factory=dict)  # manager-locked future work
    completed_end: dict[int, int] = field(default_factory=dict)  # completed job -> end minute
    ro_promise: dict[int, int] = field(default_factory=dict)     # ro -> promised pickup minute
    ro_code: dict[int, str] = field(default_factory=dict)
    ro_waiting: dict[int, bool] = field(default_factory=dict)
    ro_completed_end: dict[int, int] = field(default_factory=dict)  # max end of completed jobs per RO
    deferred: dict[int, str] = field(default_factory=dict)       # explicitly deferred job -> reason (not plannable)
    # review buffer: newly (re)scheduled, not-started work is never planned to start before now + buffer, so a
    # manager has time to read a proposal before its first move becomes due. Waiting/urgent work uses a shorter one.
    review_buffer: int = 0
    urgent_review_buffer: int = 0
    # a vehicle immobilised on a lift (e.g. waiting for a part) keeps that bay occupied: bay_id -> hold details
    bay_holds: dict = field(default_factory=dict)
    staged: set = field(default_factory=set)       # jobs whose technician has staged tools/parts (costly to move)
    ro_moves: dict = field(default_factory=dict)   # ro -> times its work was already moved in published versions today

    def earliest_start(self, job: "JobSpec") -> int:
        buf = self.urgent_review_buffer if (job.waiting or job.priority >= 5) else self.review_buffer
        t = self.now + buf
        return t if buf == 0 else -(-t // 5) * 5  # round up to a 5-minute mark

    def plannable_ids(self) -> list[int]:
        return sorted(self.jobs.keys())


@dataclass
class Violation:
    rule: str
    message: str
    job_id: Optional[int] = None
    resource: Optional[str] = None

    def to_dict(self):
        return asdict(self)


def overlaps(a: Interval, b: Interval) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def inside_any(iv: Interval, windows: list[Interval]) -> bool:
    return any(w[0] <= iv[0] and iv[1] <= w[1] for w in windows)


def subtract(windows: list[Interval], cut: Interval) -> list[Interval]:
    out: list[Interval] = []
    for s, e in windows:
        if cut[1] <= s or cut[0] >= e:
            out.append((s, e))
            continue
        if s < cut[0]:
            out.append((s, cut[0]))
        if cut[1] < e:
            out.append((cut[1], e))
    return [w for w in out if w[1] > w[0]]


def fmt_min(m: int) -> str:
    """Render minutes-from-midnight with explicit AM/PM, e.g. 10:45 AM, 01:15 PM."""
    m = int(m)
    h, mm = divmod(m % (24 * 60), 60)
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12:02d}:{mm:02d} {suffix}"
