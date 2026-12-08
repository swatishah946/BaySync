from __future__ import annotations

import datetime as dt
import os
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import timeutil
from ..config import get_settings
from ..db import get_db
from ..events import emit
from ..models import Attachment, Customer, Event, Notification, ServiceCatalog, User
from ..security import check_password_policy, current_user, hash_password, make_token, manager_only, verify_password
from ..views import attachment_allowed, zone_of

router = APIRouter(prefix="/api")


class LoginIn(BaseModel):
    email: str
    password: str


def user_out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "dealership_id": u.dealership_id}


_DUMMY: list[str] = []


def _dummy_hash() -> str:
    if not _DUMMY:
        _DUMMY.append(hash_password("timing-parity-only"))
    return _DUMMY[0]


def _throttle():
    import redis
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=2)


def _client_ip(request: Request) -> str:
    # trust X-Forwarded-For only from a reverse proxy you control (first hop)
    xf = request.headers.get("x-forwarded-for")
    return (xf.split(",")[0].strip() if xf else (request.client.host if request.client else "unknown"))[:64]


@router.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    email = body.email.strip().lower()[:200]
    ip = _client_ip(request)
    # In a shared demo (DEMO_MODE) many judges use the same published demo accounts: count failures per account AND
    # address, so one person's typos cannot lock everyone else out. The per-address limit still applies to everyone.
    ekey = f"tq:login:fail:e:{email}" + (f":{ip}" if s.demo_mode else "")
    keys = (ekey, f"tq:login:fail:ip:{ip}")
    limits = (s.login_max_failures, s.login_max_failures * 4)
    try:
        r = _throttle()
        counts = [int(r.get(k) or 0) for k in keys]
    except Exception:  # noqa: BLE001  throttling is best-effort if Redis is down; auth still enforced
        r, counts = None, [0, 0]
    if any(c >= lim for c, lim in zip(counts, limits)):
        raise HTTPException(429, f"Too many failed sign-in attempts. Try again in {s.login_lockout_minutes} minutes.")
    u = db.scalars(select(User).where(User.email == email)).one_or_none()
    ok = u is not None and u.active and u.role != "system" and verify_password(body.password, u.password_hash)
    if not ok:
        if u is None:
            verify_password(body.password, _dummy_hash())  # constant-ish timing for unknown emails
        if r is not None:
            for k in keys:
                r.incr(k)
                r.expire(k, s.login_lockout_minutes * 60)
        if u is not None and u.role != "system":
            emit(db, u.dealership_id, "auth.login_failed", actor=None, entity="user", entity_id=u.id,
                 payload={"email": email, "ip": ip}, roles=("manager",) if u.role != "customer" else (), planning=False)
            db.commit()
        raise HTTPException(401, "Invalid email or password")
    if r is not None:
        r.delete(keys[0])
    emit(db, u.dealership_id, "auth.login", actor=u, entity="user", entity_id=u.id, payload={"ip": ip}, roles=(),
         planning=False)
    db.commit()
    return {"token": make_token(u), "user": user_out(u)}


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


@router.post("/auth/change-password")
def change_password(body: PasswordIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(403, "Current password is incorrect")
    check_password_policy(body.new_password)
    user.password_hash = hash_password(body.new_password)
    user.token_version = (user.token_version or 0) + 1   # signs out every other session
    emit(db, user.dealership_id, "auth.password_changed", actor=user, entity="user", entity_id=user.id, payload={},
         roles=(), planning=False)
    db.commit()
    return {"token": make_token(user), "user": user_out(user)}


@router.post("/auth/logout-all")
def logout_all(user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.token_version = (user.token_version or 0) + 1
    db.commit()
    return {"ok": True}


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    phone: str = Field(min_length=6, max_length=30)
    password: str = Field(min_length=8, max_length=100)


def _digits(phone: str | None) -> str:
    return "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]


def _matching_desk_customer(db: Session, dealership_id: int, email: str, phone: str) -> Customer | None:
    want = _digits(phone)
    if len(want) < 6:
        return None
    for c in db.scalars(select(Customer).where(Customer.dealership_id == dealership_id, Customer.user_id.is_(None),
                                                func.lower(Customer.email) == email).order_by(Customer.id)):
        if _digits(c.phone) == want:
            return c
    return None


@router.post("/auth/register")
def register(body: RegisterIn, db: Session = Depends(get_db)):
    """Public registration creates CUSTOMER accounts only (no staff self-registration)."""
    from ..models import Dealership
    d = db.scalars(select(Dealership).order_by(Dealership.id)).first()
    if d is None:
        raise HTTPException(503, "Dealership not initialised")
    email = body.email.lower()
    check_password_policy(body.password)
    if db.scalars(select(User).where(User.email == email)).first():
        raise HTTPException(409, "An account with this email already exists")
    u = User(dealership_id=d.id, email=email, role="customer", name=body.name, phone=body.phone,
             password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    # A walk-in added by the desk has a Customer record but no login. Link to it only when BOTH the email and
    # the phone number match, so knowing someone's email alone never exposes their visits or car.
    existing = _matching_desk_customer(db, d.id, email, body.phone)
    if existing is not None:
        existing.user_id = u.id
        existing.email = email
    else:
        db.add(Customer(dealership_id=d.id, user_id=u.id, name=body.name, phone=body.phone, email=email))
    emit(db, d.id, "customer.registered", actor=u, entity="user", entity_id=u.id, payload={"user_id": u.id},
         roles=("manager",), planning=False)
    db.commit()
    return {"token": make_token(u), "user": user_out(u)}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return user_out(user)


@router.get("/clock")
def clock(user: User = Depends(current_user), db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    now = timeutil.now(db, user.dealership_id)
    return {"now": now.isoformat(), "label": timeutil.fmt_time(now, zone), "date": str(timeutil.local_date(now, zone)),
            "date_label": now.astimezone(zone).strftime("%a, %d %b %Y"), "timezone": str(zone),
            "time_source": "server time"}


@router.get("/meta")
def meta(db: Session = Depends(get_db)):
    """Public, non-sensitive dealership identity for the homepage (name, address, hours, contact)."""
    from ..models import Dealership
    from ..services import calendar
    d = db.scalars(select(Dealership).order_by(Dealership.id)).first()
    if d is None:
        return {"configured": False, "name": "Service centre", "hours": [], "contact": {}}
    st = d.settings or {}
    zone = timeutil.tz(d)
    now = timeutil.now(db, d.id)
    return {"configured": True, "name": d.name, "tagline": st.get("tagline") or "Car servicing and repairs",
            "address": st.get("address"), "contact": {"phone": st.get("phone"), "email": st.get("email"),
                                                      "whatsapp": st.get("whatsapp")},
            "hours": calendar.hours_table(d), "open_now": calendar.is_open(d, now), "timezone": str(zone),
            "today": str(timeutil.local_date(now, zone)),
            "online_payment": bool(st.get("practice")),
            "services": [{"name": x.name, "minutes": x.duration_min} for x in db.scalars(
                select(ServiceCatalog).where(ServiceCatalog.dealership_id == d.id).order_by(ServiceCatalog.name).limit(24))]}


@router.get("/health")
def health(db: Session = Depends(get_db)):
    """Liveness for the API plus the background workers' last heartbeat (planner, monitor, relay, notifier)."""
    import time as _t

    import redis as _redis
    db.execute(select(1))
    workers, redis_ok = {}, True
    try:
        r = _redis.Redis.from_url(get_settings().redis_url, socket_timeout=1)
        for n in ("planner", "monitor", "relay", "notifier"):
            v = r.get(f"tq:worker:{n}")
            workers[n] = "ok" if v and _t.time() - float(v) < 60 else "not running"
    except Exception:  # noqa: BLE001
        redis_ok = False
    from .. import demo
    out = {"ok": True, "database": "ok", "redis": "ok" if redis_ok else "unreachable", "workers": workers,
           "time": timeutil.real_now().isoformat()}
    if demo.STATUS.get("enabled"):
        out["demo"] = {k: demo.STATUS.get(k) for k in ("state", "detail", "scenario", "checked_at")}
    return out


# ---------------------------------------------------------------- notifications
@router.get("/notifications")
def notifications(unread: bool = False, limit: int = 50, user: User = Depends(current_user), db: Session = Depends(get_db)):
    zone = zone_of(db, user.dealership_id)
    q = select(Notification).where(Notification.recipient_id == user.id, Notification.channel == "in_app",
                                   Notification.status == "delivered")
    if unread:
        q = q.where(Notification.read_at.is_(None))
    rows = db.scalars(q.order_by(Notification.id.desc()).limit(min(limit, 200)))
    items = [{"id": n.id, "type": n.type, "title": n.title, "body": n.body, "data": n.data,
              "read": n.read_at is not None, "requires_ack": n.requires_ack, "acked": n.ack_at is not None,
              "at": timeutil.fmt_dt(n.created_at, zone), "at_iso": n.created_at.isoformat()} for n in rows]
    from sqlalchemy import func
    unread_count = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.recipient_id == user.id, Notification.channel == "in_app", Notification.status == "delivered",
        Notification.read_at.is_(None)))
    return {"items": items, "unread": unread_count}


def _own_notification(db, user, nid) -> Notification:
    n = db.get(Notification, nid)
    if n is None or n.recipient_id != user.id:
        raise HTTPException(404, "Notification not found")
    return n


@router.post("/notifications/{nid}/read")
def read_notification(nid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = _own_notification(db, user, nid)
    n.read_at = n.read_at or timeutil.real_now()
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def read_all(user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(update(Notification).where(Notification.recipient_id == user.id, Notification.read_at.is_(None),
                                          Notification.channel == "in_app", Notification.requires_ack.is_(False))
               .values(read_at=timeutil.real_now()))
    db.commit()
    return {"ok": True}


@router.post("/notifications/{nid}/ack")
def ack_notification(nid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    n = _own_notification(db, user, nid)
    now = timeutil.real_now()
    n.read_at = n.read_at or now
    if n.ack_at is None:
        n.ack_at = now
        emit(db, user.dealership_id, "notification.acknowledged", actor=user, entity="notification", entity_id=n.id,
             payload={"notification_id": n.id, "type": n.type, "by": user.name, "data": n.data},
             roles=("manager",), users=[user.id], planning=False)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- attachments
ALLOWED = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAGIC = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"RIFF": "image/webp"}


@router.post("/attachments")
async def upload(file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.role not in ("manager", "technician", "customer"):
        raise HTTPException(403, "Not allowed")
    s = get_settings()
    data = await file.read(s.max_upload_bytes + 1)
    if len(data) > s.max_upload_bytes:
        raise HTTPException(413, f"File too large (max {s.max_upload_bytes // (1024 * 1024)} MB)")
    sniff = next((m for sig, m in MAGIC.items() if data.startswith(sig)), None)
    if sniff is None or sniff not in ALLOWED or (file.content_type and file.content_type not in ALLOWED):
        raise HTTPException(415, "Only JPEG, PNG or WEBP photos are allowed")
    os.makedirs(s.upload_dir, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ALLOWED[sniff]}"
    path = os.path.join(s.upload_dir, name)
    with open(path, "wb") as fh:
        fh.write(data)
    cust_id = None
    if user.role == "customer":
        c = db.scalars(select(Customer).where(Customer.user_id == user.id)).one_or_none()
        cust_id = c.id if c else None
    att = Attachment(dealership_id=user.dealership_id, owner_user_id=user.id, filename=(file.filename or name)[:200],
                     path=name, mime=sniff, size=len(data), customer_id=cust_id, customer_visible=user.role == "customer")
    db.add(att)
    db.commit()
    return {"id": att.id, "mime": att.mime, "size": att.size, "filename": att.filename}


@router.get("/attachments/{aid}")
def download(aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    att = db.get(Attachment, aid)
    if att is None or not attachment_allowed(db, user, att):
        raise HTTPException(404, "Attachment not found")
    path = os.path.join(get_settings().upload_dir, os.path.basename(att.path))
    if not os.path.exists(path):
        raise HTTPException(404, "File missing")
    return FileResponse(path, media_type=att.mime, headers={"Cache-Control": "private, max-age=300",
                                                           "X-Content-Type-Options": "nosniff"})


@router.get("/catalog/services")
def services(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services.ops import estimate_paise
    out = []
    for s in db.scalars(select(ServiceCatalog).where(ServiceCatalog.dealership_id == user.dealership_id)
                        .order_by(ServiceCatalog.name)):
        est = estimate_paise(db, [s])
        row = {"id": s.id, "code": s.code, "name": s.name, "minutes": s.duration_min, "skill": s.required_skill}
        if user.role in ("manager", "customer"):
            row.update(est)
        out.append(row)
    return out


# ---------------------------------------------------------------- dev outbox & demo controls
@router.get("/dev/outbox")
def dev_outbox(limit: int = 100, user: User = Depends(manager_only), db: Session = Depends(get_db)):
    """Inspectable development SMS/email outbox (mock adapters; nothing is sent externally)."""
    zone = zone_of(db, user.dealership_id)
    rows = db.execute(select(Notification, User).join(User, User.id == Notification.recipient_id)
                      .where(Notification.dealership_id == user.dealership_id, Notification.channel != "in_app")
                      .order_by(Notification.id.desc()).limit(limit)).all()
    return [{"id": n.id, "channel": n.channel, "to": u.phone if n.channel == "sms" else u.email, "recipient": u.name,
             "type": n.type, "title": n.title, "body": n.body, "status": n.status,
             "send_after": timeutil.fmt_dt(n.send_after, zone), "at": timeutil.fmt_dt(n.created_at, zone)}
            for n, u in rows]


@router.get("/events")
def events_since(cursor: int = 0, limit: int = 200, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Replay of audience-filtered events after a cursor (used for reconnect convergence)."""
    from ..realtime import visible
    rows = db.scalars(select(Event).where(Event.dealership_id == user.dealership_id, Event.seq.is_not(None),
                                          Event.seq > cursor).order_by(Event.seq).limit(min(limit, 1000)))
    out, last = [], cursor
    for e in rows:
        last = e.seq
        if visible(e.audience, user):
            out.append({"seq": e.seq, "id": str(e.id), "type": e.type, "payload": e.payload})
    return {"events": out, "cursor": last}
