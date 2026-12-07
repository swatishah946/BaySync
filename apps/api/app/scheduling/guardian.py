"""Guardian: independent deterministic hard-constraint validator.

Deliberately separate from candidate generation (heuristic.py / cpsat.py):
it re-derives every rule from the snapshot facts and never trusts the
generator. Used for every candidate, every draft edit, immediately before
publication (inside the publish transaction) and before undo.
"""
from __future__ import annotations

from collections import defaultdict

from .core import Assignment, Snapshot, Violation, fmt_min, inside_any, overlaps


def validate(
    snap: Snapshot,
    assignments: dict[int, Assignment],
    unassigned: dict[int, str] | None = None,
    *,
    mode: str = "plan",
) -> list[Violation]:
    """Return a list of violations (empty == valid).

    mode="plan": candidate/draft/publish validation (future work must start >= now).
    mode="published": evaluate an existing published plan against new facts
    (used to detect at-risk work; same rules).
    """
    unassigned = unassigned or {}
    v: list[Violation] = []

    # --- no disappearing authorized work ---------------------------------
    for jid, job in snap.jobs.items():
        if jid not in assignments:
            reason = unassigned.get(jid, "").strip()
            if not reason:
                v.append(Violation("NO_DISAPPEARING_WORK",
                                   f"{job.code} is authorized but neither scheduled nor explicitly unassigned with a reason",
                                   jid))
    for jid in assignments:
        if jid in unassigned:
            v.append(Violation("DOUBLE_STATE", "Job is both assigned and unassigned", jid))

    by_tech: dict[int, list[Assignment]] = defaultdict(list)
    by_bay: dict[int, list[Assignment]] = defaultdict(list)
    by_ro: dict[int, list[Assignment]] = defaultdict(list)

    for jid, a in assignments.items():
        job = snap.jobs.get(jid)
        if job is None:
            v.append(Violation("UNKNOWN_JOB", "Assignment references a job that is not plannable "
                               "(completed, deferred, declined or unauthorized)", jid))
            continue
        tech = snap.techs.get(a.tech_id)
        bay = snap.bays.get(a.bay_id)
        label = job.code
        if tech is None:
            v.append(Violation("UNKNOWN_TECH", f"{label}: technician not found or inactive", jid, f"tech:{a.tech_id}"))
            continue
        if bay is None:
            v.append(Violation("UNKNOWN_BAY", f"{label}: bay not found or inactive", jid, f"bay:{a.bay_id}"))
            continue
        tres, bres = f"tech:{tech.name}", f"bay:{bay.code}"

        if a.end <= a.start:
            v.append(Violation("DURATION", f"{label}: duration must be positive", jid))
            continue
        # the assignment must be long enough for the work that is actually left (remaining minutes + handover);
        # work in progress is measured from its real start, so it is exempt
        if jid not in snap.fixed and a.end - a.start < job.duration:
            v.append(Violation("DURATION", f"{label}: scheduled for {a.end - a.start} min but {job.duration} min of "
                                           f"work remain", jid))
            continue
        if not job.authorized:
            v.append(Violation("APPROVAL", f"{label}: work is not authorized by the customer", jid))

        fixed = snap.fixed.get(jid)
        if fixed is not None:
            if (a.tech_id, a.bay_id) != (fixed.tech_id, fixed.bay_id) or a.start != fixed.start or a.end < fixed.end:
                v.append(Violation("ACTIVE_FIXED", f"{label}: work in progress cannot be moved or shortened", jid, tres))
        locked = snap.locked.get(jid)
        if locked is not None and a.key() != locked.key():
            v.append(Violation("LOCKED", f"{label}: job is locked by the manager; unlock it before moving", jid))
        if job.pinned_tech is not None and a.tech_id != job.pinned_tech:
            v.append(Violation("NOT_INTERRUPTIBLE",
                               f"{label}: started work is not interruptible and must stay with its original technician",
                               jid, tres))

        # skills / certification
        prof = tech.skills.get(job.skill, 0)
        if prof < job.min_prof:
            v.append(Violation("SKILL", f"{label}: {tech.name} lacks skill '{job.skill}' "
                               f"(needs level {job.min_prof}, has {prof})", jid, tres))
        if job.cert and job.cert not in tech.certs:
            v.append(Violation("CERTIFICATION", f"{label}: {tech.name} lacks certification '{job.cert}'", jid, tres))
        if job.bay_cap not in bay.caps:
            v.append(Violation("BAY_CAPABILITY", f"{label}: bay {bay.code} lacks capability '{job.bay_cap}'", jid, bres))

        is_active = fixed is not None
        span = (a.start, a.end)
        # work already in progress is a fact: it may run into a break; it still occupies the technician/bay
        if not is_active and span[1] > span[0]:
            if not inside_any(span, tech.windows):
                v.append(Violation("TECH_AVAILABILITY",
                                   f"{label}: {fmt_min(span[0])}–{fmt_min(span[1])} is outside {tech.name}'s "
                                   f"available shift/break windows", jid, tres))
            if not inside_any(span, bay.windows):
                hold = snap.bay_holds.get(bay.id)
                why = (f" (occupied by {hold['ro']}: {hold['reason']})" if hold and hold["ro_id"] != job.ro_id else "")
                v.append(Violation("BAY_AVAILABILITY",
                                   f"{label}: bay {bay.code} is not available {fmt_min(span[0])}–{fmt_min(span[1])}{why}",
                                   jid, bres))
        if not is_active:
            pa = snap.published.get(jid)
            unchanged = pa is not None and pa.key() == a.key()
            # only work this plan moves/places can be "in the past"; an unchanged published job that has not
            # started yet is a pre-existing condition (handled by the overrun / no-start monitor), not a reason
            # to expire an unrelated proposal
            if mode == "plan" and a.start < snap.now and not unchanged:
                v.append(Violation("PAST_START", f"{label}: cannot start in the past ({fmt_min(a.start)} < now "
                                   f"{fmt_min(snap.now)})", jid))
            if a.start < job.vehicle_ready:
                v.append(Violation("VEHICLE_AVAILABILITY",
                                   f"{label}: vehicle not available until {fmt_min(job.vehicle_ready)}", jid))
            if job.parts_ready is None:
                v.append(Violation("PARTS", f"{label}: required part has no confirmed source/ETA"
                                   f"{' (' + job.parts_note + ')' if job.parts_note else ''}", jid))
            elif a.start < job.parts_ready:
                v.append(Violation("PARTS", f"{label}: parts not available until {fmt_min(job.parts_ready)}", jid))
            if job.dep_job_id is not None:
                dep = job.dep_job_id
                if dep in snap.completed_end:
                    pass
                elif dep in assignments:
                    if a.start < assignments[dep].end:
                        v.append(Violation("PRECEDENCE", f"{label}: must start after "
                                           f"{snap.jobs[dep].code if dep in snap.jobs else dep} ends "
                                           f"({fmt_min(assignments[dep].end)})", jid))
                else:
                    v.append(Violation("PRECEDENCE", f"{label}: prerequisite job is not scheduled", jid))

        by_tech[a.tech_id].append(a)
        by_bay[a.bay_id].append(a)
        by_ro[job.ro_id].append(a)

    def check_overlap(groups, rule, namer):
        for key, items in groups.items():
            items = sorted(items, key=lambda x: (x.start, x.job_id))
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    x, y = items[i], items[j]
                    if y.start >= x.end:
                        break
                    if overlaps((x.start, x.end), (y.start, y.end)):
                        v.append(Violation(rule, f"{snap.jobs[x.job_id].code} and {snap.jobs[y.job_id].code} "
                                           f"overlap on {namer(key)} ({fmt_min(y.start)}–{fmt_min(min(x.end, y.end))})",
                                           y.job_id, namer(key)))

    check_overlap(by_tech, "TECH_OVERLAP", lambda k: f"tech:{snap.techs[k].name}")
    check_overlap(by_bay, "BAY_OVERLAP", lambda k: f"bay:{snap.bays[k].code}")
    check_overlap(by_ro, "VEHICLE_OVERLAP", lambda k: f"vehicle:{snap.ro_code.get(k, k)}")
    return v


def is_valid(snap: Snapshot, assignments: dict[int, Assignment], unassigned: dict[int, str] | None = None) -> bool:
    return not validate(snap, assignments, unassigned)
