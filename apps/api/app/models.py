"""Persisted entities. Money is stored as integer paise (BigInteger). Timestamps are UTC (timestamptz).
Schedules are immutable JSON snapshots per version (assignments list), with a single head per
dealership/date guarded by row locks + compare-and-swap at publication.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (text, JSON, BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer,
                        String, Text, UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

J = JSONB().with_variant(JSON(), "sqlite")


def utcnow():
    from .timeutil import record_now  # local import: timeutil imports models
    return record_now()


class TS:
    @staticmethod
    def col(nullable=True, default=None):
        return mapped_column(DateTime(timezone=True), nullable=nullable, default=default)


class Dealership(Base):
    __tablename__ = "dealerships"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    settings: Mapped[dict] = mapped_column(J, default=dict)
    ops_revision: Mapped[int] = mapped_column(BigInteger, default=0)


class TestClock(Base):
    """Test-harness only (TQ_TEST_CLOCK=true, refused in production). Normal installations never read it."""
    __tablename__ = "test_clock"
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), primary_key=True)
    anchor_real: Mapped[dt.datetime] = TS.col(False)
    anchor_demo: Mapped[dt.datetime] = TS.col(False)
    speed: Mapped[int] = mapped_column(Integer, default=1)


DemoClock = TestClock  # backwards-compatible name used by migration 0001


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # manager | technician | parts | customer | system
    name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # bumped on password change / disable / "sign out everywhere": invalidates all previously issued tokens
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (CheckConstraint("role in ('manager','technician','parts','customer','system')"),)


class Technician(Base):
    __tablename__ = "technicians"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    skills: Mapped[dict] = mapped_column(J, default=dict)          # skill -> proficiency 1..5
    certifications: Mapped[list] = mapped_column(J, default=list)
    shift_start: Mapped[int] = mapped_column(Integer, default=540)  # minutes from local midnight
    shift_end: Mapped[int] = mapped_column(Integer, default=1080)
    break_start: Mapped[int | None] = mapped_column(Integer)
    break_end: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # physical availability right now (separate from any leave approval): available | unavailable
    operational_status: Mapped[str] = mapped_column(String(20), default="available")
    unavailable_since: Mapped[dt.datetime | None] = TS.col()
    revision: Mapped[int] = mapped_column(Integer, default=1)


class TechnicianAvailability(Base):
    """Unavailability windows for a date (absence, break extension, leave)."""
    __tablename__ = "technician_availability"
    id: Mapped[int] = mapped_column(primary_key=True)
    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date)
    start_min: Mapped[int] = mapped_column(Integer)
    end_min: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))  # emergency_absence | break_extension | leave
    reason: Mapped[str | None] = mapped_column(Text)
    # active = this window blocks the technician's calendar (an approved leave, or an emergency stop in progress)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # leave approval is a separate decision from physical availability
    approval: Mapped[str] = mapped_column(String(20), default="not_required")  # pending|approved|declined|not_required
    request_kind: Mapped[str | None] = mapped_column(String(20))             # planned | emergency
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[dt.datetime | None] = TS.col()
    decision_reason: Mapped[str | None] = mapped_column(Text)
    stopped_at: Mapped[dt.datetime | None] = TS.col()                         # emergency: when work actually stopped
    progress: Mapped[dict] = mapped_column(J, default=dict)                   # active job progress at the stop
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Bay(Base):
    __tablename__ = "bays"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    capabilities: Mapped[list] = mapped_column(J, default=list)
    open_min: Mapped[int] = mapped_column(Integer, default=540)
    close_min: Mapped[int] = mapped_column(Integer, default=1080)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("dealership_id", "code"),)


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40))
    email: Mapped[str | None] = mapped_column(String(200))


class Vehicle(Base):
    __tablename__ = "vehicles"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    make: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(80))
    registration: Mapped[str] = mapped_column(String(40))
    vin: Mapped[str] = mapped_column(String(40))
    mileage: Mapped[int] = mapped_column(Integer, default=0)


class ServiceCatalog(Base):
    __tablename__ = "service_catalog"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    required_skill: Mapped[str] = mapped_column(String(40))
    min_proficiency: Mapped[int] = mapped_column(Integer, default=2)
    certification: Mapped[str | None] = mapped_column(String(40))
    bay_capability: Mapped[str] = mapped_column(String(40))
    duration_min: Mapped[int] = mapped_column(Integer)
    labor_paise: Mapped[int] = mapped_column(BigInteger)
    parts: Mapped[list] = mapped_column(J, default=list)  # [{"sku":..,"qty":..}]
    __table_args__ = (UniqueConstraint("dealership_id", "code"),)


class Appointment(Base):
    __tablename__ = "appointments"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    service_ids: Mapped[list] = mapped_column(J, default=list)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    slot_start: Mapped[dt.datetime] = TS.col(False)
    status: Mapped[str] = mapped_column(String(20), default="booked")
    # booked | confirmed | prechecked | arrived | no_show | cancelled | completed
    waiting: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=3)
    promised_pickup: Mapped[dt.datetime | None] = TS.col()
    concerns: Mapped[str | None] = mapped_column(Text)
    precheck_mileage: Mapped[int | None] = mapped_column(Integer)
    precheck_vin: Mapped[str | None] = mapped_column(String(40))
    contact_phone: Mapped[str | None] = mapped_column(String(40))
    late_eta: Mapped[dt.datetime | None] = TS.col()
    walk_in: Mapped[bool] = mapped_column(Boolean, default=False)
    estimate_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class RepairOrder(Base):
    __tablename__ = "repair_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    number: Mapped[str] = mapped_column(String(30))
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"), unique=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), default="open")
    # open | active | ready | invoiced | closed | cancelled
    expected_arrival: Mapped[dt.datetime | None] = TS.col()
    arrived_at: Mapped[dt.datetime | None] = TS.col()
    verified_vin: Mapped[str | None] = mapped_column(String(40))
    verified_mileage: Mapped[int | None] = mapped_column(Integer)
    verification_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|ok|mismatch|resolved
    promised_pickup: Mapped[dt.datetime | None] = TS.col()
    committed_pickup: Mapped[dt.datetime | None] = TS.col()   # last published estimate communicated
    waiting: Mapped[bool] = mapped_column(Boolean, default=False)
    concerns: Mapped[str | None] = mapped_column(Text)
    qc_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    ready_at: Mapped[dt.datetime | None] = TS.col()
    collected_at: Mapped[dt.datetime | None] = TS.col()
    collection_ack_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    close_reason: Mapped[str | None] = mapped_column(Text)
    bay_hold_id: Mapped[int | None] = mapped_column(ForeignKey("bays.id"))   # vehicle physically occupies this bay
    bay_hold_reason: Mapped[str | None] = mapped_column(Text)
    requested_deadline: Mapped[dt.datetime | None] = TS.col()               # customer's request (not a promise)
    requested_deadline_status: Mapped[str | None] = mapped_column(String(30))
    checkin_evidence: Mapped[dict] = mapped_column(J, default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    __table_args__ = (UniqueConstraint("dealership_id", "number"),)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    ro_id: Mapped[int] = mapped_column(ForeignKey("repair_orders.id"), index=True)
    service_id: Mapped[int | None] = mapped_column(ForeignKey("service_catalog.id"))
    name: Mapped[str] = mapped_column(String(200))
    required_skill: Mapped[str] = mapped_column(String(40))
    min_proficiency: Mapped[int] = mapped_column(Integer, default=2)
    certification: Mapped[str | None] = mapped_column(String(40))
    bay_capability: Mapped[str] = mapped_column(String(40))
    est_minutes: Mapped[int] = mapped_column(Integer)
    remaining_minutes: Mapped[int] = mapped_column(Integer)
    remaining_at: Mapped[dt.datetime | None] = TS.col()   # when remaining_minutes was measured (active work)
    priority: Mapped[int] = mapped_column(Integer, default=3)
    status: Mapped[str] = mapped_column(String(20), default="unscheduled")
    # pending_auth | unscheduled | scheduled | active | paused | completed | deferred | declined
    authorized: Mapped[bool] = mapped_column(Boolean, default=True)
    interruptible: Mapped[bool] = mapped_column(Boolean, default=False)
    depends_on_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    labor_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    quote_item_id: Mapped[int | None] = mapped_column(ForeignKey("quote_items.id", use_alter=True, name="fk_job_quote_item"), unique=True)
    actual_start: Mapped[dt.datetime | None] = TS.col()
    actual_end: Mapped[dt.datetime | None] = TS.col()
    defer_reason: Mapped[str | None] = mapped_column(Text)
    instructions: Mapped[str | None] = mapped_column(Text)
    last_tech_id: Mapped[int | None] = mapped_column(ForeignKey("technicians.id"))
    pause_reason: Mapped[str | None] = mapped_column(Text)
    prep_state: Mapped[str | None] = mapped_column(String(20))
    prep_at: Mapped[dt.datetime | None] = TS.col()
    revision: Mapped[int] = mapped_column(Integer, default=1)
    __table_args__ = (UniqueConstraint("dealership_id", "code"),)


class TimeEntry(Base):
    __tablename__ = "time_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"), index=True)
    started_at: Mapped[dt.datetime] = TS.col(False)
    ended_at: Mapped[dt.datetime | None] = TS.col()
    end_reason: Mapped[str | None] = mapped_column(String(40))
    __table_args__ = (Index("one_open_clock_per_tech", "technician_id", unique=True,
                            postgresql_where="ended_at IS NULL"),)


class Attachment(Base):
    __tablename__ = "attachments"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    ro_id: Mapped[int | None] = mapped_column(ForeignKey("repair_orders.id"))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    filename: Mapped[str] = mapped_column(String(200))
    path: Mapped[str] = mapped_column(String(400))
    mime: Mapped[str] = mapped_column(String(60))
    size: Mapped[int] = mapped_column(Integer)
    customer_visible: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    ro_id: Mapped[int] = mapped_column(ForeignKey("repair_orders.id"), index=True)
    technician_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(20))  # low | medium | high | safety
    est_minutes: Mapped[int] = mapped_column(Integer)
    required_skill: Mapped[str] = mapped_column(String(40))
    parts: Mapped[list] = mapped_column(J, default=list)  # [{"sku":..,"qty":..}]
    attachment_id: Mapped[int | None] = mapped_column(ForeignKey("attachments.id"))
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | quoted | dismissed
    ai_draft: Mapped[dict] = mapped_column(J, default=dict)
    customer_explanation: Mapped[str | None] = mapped_column(Text)
    client_key: Mapped[str | None] = mapped_column(String(80))      # idempotent retry from the technician's phone
    confidence: Mapped[str | None] = mapped_column(String(20))      # confirmed | needs_advisor
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Quote(Base):
    __tablename__ = "quotes"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    ro_id: Mapped[int] = mapped_column(ForeignKey("repair_orders.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | sent | decided | superseded
    tax_rate_bp: Mapped[int] = mapped_column(Integer, default=1800)
    note: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[dt.datetime | None] = TS.col()
    decided_at: Mapped[dt.datetime | None] = TS.col()
    consent_method: Mapped[str | None] = mapped_column(String(20))  # digital | verbal
    consent_reason: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class QuoteItem(Base):
    __tablename__ = "quote_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"), index=True)
    finding_id: Mapped[int | None] = mapped_column(ForeignKey("findings.id"))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(20), default="medium")
    parts_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    labor_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    parts: Mapped[list] = mapped_column(J, default=list)
    est_minutes: Mapped[int] = mapped_column(Integer, default=30)
    required_skill: Mapped[str] = mapped_column(String(40))
    min_proficiency: Mapped[int] = mapped_column(Integer, default=3)
    certification: Mapped[str | None] = mapped_column(String(40))
    bay_capability: Mapped[str] = mapped_column(String(40), default="lift")
    decision: Mapped[str] = mapped_column(String(20), default="pending")  # pending | approved | declined


class Part(Base):
    __tablename__ = "parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    sku: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    unit_cost_paise: Mapped[int] = mapped_column(BigInteger)
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (UniqueConstraint("dealership_id", "sku"),
                      CheckConstraint("on_hand >= 0", name="ck_on_hand_nonneg"),
                      CheckConstraint("reserved >= 0 AND reserved <= on_hand", name="ck_reserved_le_on_hand"))


class JobPart(Base):
    """Part requirement of a job and its readiness state."""
    __tablename__ = "job_parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="needed")
    # needed | reserved | ordered | delayed | issued | problem
    eta: Mapped[dt.datetime | None] = TS.col()
    supplier: Mapped[str | None] = mapped_column(String(200))
    sourcing_cost_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    reliability: Mapped[float | None] = mapped_column()
    note: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class SupplierOffer(Base):
    __tablename__ = "supplier_offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), index=True)
    supplier: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))  # local | sister | vendor
    qty_available: Mapped[int] = mapped_column(Integer)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    delivery_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    reliability: Mapped[float] = mapped_column(default=0.9)


class Disruption(Base):
    __tablename__ = "disruptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    family: Mapped[str] = mapped_column(String(30))
    # parts | no_show | walk_in | tech_absence | duration | extra_work | checkin_mismatch | appointment | manual
    source: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(10), default="medium")  # low|medium|high|critical
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="detected")
    # detected | analyzing | plans_ready | awaiting_decision | resolved | escalated | superseded | no_impact
    condition_key: Mapped[str] = mapped_column(String(200))
    impact: Mapped[dict] = mapped_column(J, default=dict)
    facts: Mapped[list] = mapped_column(J, default=list)
    entity: Mapped[dict] = mapped_column(J, default=dict)
    resolution: Mapped[str | None] = mapped_column(Text)
    # outcome: {"kind": "recommendation"|"keep"|"intervention"|"handled", "label", "version", "actor", "at", ...}
    outcome: Mapped[dict] = mapped_column(J, default=dict)
    owner: Mapped[str | None] = mapped_column(String(30))         # role owning the next action (manager|parts|desk)
    next_action: Mapped[str | None] = mapped_column(Text)
    resolved_version: Mapped[int | None] = mapped_column(Integer)
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    fingerprint: Mapped[str | None] = mapped_column(String(200))  # the observed fact; unchanged facts never reopen
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    updated_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    resolved_at: Mapped[dt.datetime | None] = TS.col()
    __table_args__ = (Index("uq_open_disruption_condition", "dealership_id", "condition_key", unique=True,
                            postgresql_where="status NOT IN ('resolved','superseded','no_impact','escalated')"),)


class PlanProposal(Base):
    __tablename__ = "plan_proposals"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(20))  # candidate | manual | restore | initial
    strategy: Mapped[str] = mapped_column(String(30))
    label: Mapped[str] = mapped_column(String(100))
    engine: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="ready")  # ready | draft | stale | published | rejected
    base_version: Mapped[int] = mapped_column(Integer)
    ops_revision: Mapped[int] = mapped_column(BigInteger)
    draft_revision: Mapped[int] = mapped_column(Integer, default=1)
    recommended: Mapped[bool] = mapped_column(Boolean, default=False)
    assignments: Mapped[list] = mapped_column(J, default=list)
    unassigned: Mapped[dict] = mapped_column(J, default=dict)
    duration_overrides: Mapped[dict] = mapped_column(J, default=dict)  # job_id -> minutes (manual resize)
    locks: Mapped[dict] = mapped_column(J, default=dict)               # job_id -> reason (lock in draft)
    metrics: Mapped[dict] = mapped_column(J, default=dict)
    validation: Mapped[list] = mapped_column(J, default=list)
    diff: Mapped[list] = mapped_column(J, default=list)
    explanation: Mapped[list] = mapped_column(J, default=list)
    disruption_ids: Mapped[list] = mapped_column(J, default=list)
    source_proposal_id: Mapped[int | None] = mapped_column(ForeignKey("plan_proposals.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    updated_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class ScheduleHead(Base):
    __tablename__ = "schedule_heads"
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0)
    version_id: Mapped[int | None] = mapped_column(ForeignKey("schedule_versions.id"))


class ScheduleVersion(Base):
    __tablename__ = "schedule_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date)
    version: Mapped[int] = mapped_column(Integer)
    assignments: Mapped[list] = mapped_column(J, default=list)
    unassigned: Mapped[dict] = mapped_column(J, default=dict)
    locks: Mapped[dict] = mapped_column(J, default=dict)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    diff: Mapped[list] = mapped_column(J, default=list)
    validation: Mapped[list] = mapped_column(J, default=list)
    metrics: Mapped[dict] = mapped_column(J, default=dict)
    triggering: Mapped[list] = mapped_column(J, default=list)
    proposal_id: Mapped[int | None] = mapped_column(ForeignKey("plan_proposals.id"))
    restored_from_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (UniqueConstraint("dealership_id", "date", "version"),)


class Event(Base):
    """Audit + event log. Every business fact writes one row in the same transaction (with an OutboxEntry)."""
    __tablename__ = "events"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # delivery sequence: assigned by the single outbox relay at publication time, so the order
    # clients observe (and replay by) is exactly the committed publication order.
    seq: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    type: Mapped[str] = mapped_column(String(60), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[str | None] = mapped_column(String(20))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    entity: Mapped[str | None] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(BigInteger)
    entity_revision: Mapped[int | None] = mapped_column(Integer)
    schedule_version: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(J, default=dict)
    audience: Mapped[dict] = mapped_column(J, default=dict)  # {"roles":[...], "users":[...]}
    planning: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class OutboxEntry(Base):
    __tablename__ = "outbox"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("events.id"), unique=True)
    published_at: Mapped[dt.datetime | None] = TS.col()
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_outbox_unpublished", "id", postgresql_where="published_at IS NULL"),)


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    consumer: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    processed_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    channel: Mapped[str] = mapped_column(String(10))  # in_app | sms | email
    type: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(J, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="delivered")  # queued | delivered | sent | cancelled
    send_after: Mapped[dt.datetime | None] = TS.col()
    read_at: Mapped[dt.datetime | None] = TS.col()
    ack_at: Mapped[dt.datetime | None] = TS.col()
    requires_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (UniqueConstraint("event_id", "recipient_id", "channel", "type", name="uq_notification_dedup"),)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    ro_id: Mapped[int | None] = mapped_column(ForeignKey("repair_orders.id"))
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"))
    subject: Mapped[str] = mapped_column(String(200))
    last_message_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    sender_role: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text)
    attachment_id: Mapped[int | None] = mapped_column(ForeignKey("attachments.id"))
    internal: Mapped[bool] = mapped_column(Boolean, default=False)
    client_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (UniqueConstraint("conversation_id", "sender_id", "client_id", name="uq_message_client"),)


class ConversationRead(Base):
    __tablename__ = "conversation_reads"
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    last_read_message_id: Mapped[int] = mapped_column(Integer, default=0)


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    number: Mapped[str | None] = mapped_column(String(40), unique=True)
    ro_id: Mapped[int] = mapped_column(ForeignKey("repair_orders.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | issued | void
    tax_rate_bp: Mapped[int] = mapped_column(Integer, default=1800)
    subtotal_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    discount_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    tax_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    total_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    credited_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    paid_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    refunded_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    issued_at: Mapped[dt.datetime | None] = TS.col()
    void_reason: Mapped[str | None] = mapped_column(Text)
    replaces_invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class InvoiceItem(Base):
    __tablename__ = "invoice_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    category: Mapped[str] = mapped_column(String(20))  # labor | parts
    description: Mapped[str] = mapped_column(String(300))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    discount_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    tax_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    line_total_paise: Mapped[int] = mapped_column(BigInteger)  # (qty*unit - discount) + tax
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    quote_item_id: Mapped[int | None] = mapped_column(ForeignKey("quote_items.id"))


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # payment | refund
    method: Mapped[str] = mapped_column(String(20))  # simulator | cash | upi | external
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20))  # succeeded | failed
    reference: Mapped[str] = mapped_column(String(80), unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    refund_of_payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    recorded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (CheckConstraint("amount_paise > 0", name="ck_payment_positive"),)


class CreditNote(Base):
    __tablename__ = "credit_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    number: Mapped[str] = mapped_column(String(40), unique=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    category: Mapped[str] = mapped_column(String(20))  # labor | parts
    net_paise: Mapped[int] = mapped_column(BigInteger)
    tax_paise: Mapped[int] = mapped_column(BigInteger)
    total_paise: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"))
    code: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(20))  # asset | liability | equity | revenue | expense
    __table_args__ = (UniqueConstraint("dealership_id", "code"),)


class JournalEntry(Base):
    __tablename__ = "journal_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    source_type: Mapped[str] = mapped_column(String(30))
    source_id: Mapped[int | None] = mapped_column(BigInteger)
    source_ref: Mapped[str] = mapped_column(String(80))
    memo: Mapped[str] = mapped_column(String(300))
    posted_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (UniqueConstraint("dealership_id", "source_ref", name="uq_journal_source"),)


class JournalLine(Base):
    __tablename__ = "journal_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ledger_accounts.id"))
    debit_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    credit_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    __table_args__ = (CheckConstraint("debit_paise >= 0 AND credit_paise >= 0 AND (debit_paise = 0 OR credit_paise = 0)",
                                      name="ck_line_one_side"),)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    scope: Mapped[str] = mapped_column(String(60))
    response: Mapped[dict] = mapped_column(J, default=dict)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)


class Counter(Base):
    __tablename__ = "counters"
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger, default=0)


class SlotOffer(Base):
    """A held future slot offered to a customer for a whole visit (expiring hold; consent recorded on accept)."""
    __tablename__ = "slot_offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    dealership_id: Mapped[int] = mapped_column(ForeignKey("dealerships.id"), index=True)
    ro_id: Mapped[int] = mapped_column(ForeignKey("repair_orders.id"), index=True)
    disruption_id: Mapped[int | None] = mapped_column(ForeignKey("disruptions.id"))
    date: Mapped[dt.date] = mapped_column(Date)
    # [{job_id, tech_id, bay_id, start, end}] for every remaining service of the visit
    plan: Mapped[list] = mapped_column(J, default=list)
    start_min: Mapped[int] = mapped_column(Integer)
    finish_min: Mapped[int] = mapped_column(Integer)          # whole-visit ready time
    tech_id: Mapped[int] = mapped_column(ForeignKey("technicians.id"))
    bay_id: Mapped[int] = mapped_column(ForeignKey("bays.id"))
    # held (manager preview) | offered | accepted | declined | expired | withdrawn | other_time_requested | failed
    status: Mapped[str] = mapped_column(String(30), default="offered")
    expires_at: Mapped[dt.datetime] = TS.col(False)
    note: Mapped[str | None] = mapped_column(Text)
    overnight: Mapped[dict] = mapped_column(J, default=dict)   # {on_site, arrangement, occupies_lift}
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[dt.datetime | None] = TS.col()
    channel: Mapped[str | None] = mapped_column(String(20))   # app | phone
    response_note: Mapped[str | None] = mapped_column(Text)
    committed_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = TS.col(False, utcnow)
    __table_args__ = (Index("uq_live_offer_per_ro", "ro_id", unique=True,
                            postgresql_where=text("status IN ('offered','held')")),)
