from __future__ import annotations

import datetime as dt

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import Customer, Technician, User

ALGO = "HS256"


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=10)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def make_token(user: User) -> str:
    s = get_settings()
    now = dt.datetime.now(dt.timezone.utc)
    payload = {"sub": str(user.id), "role": user.role, "dlr": user.dealership_id, "tv": user.token_version or 0,
               "iat": now, "exp": now + dt.timedelta(minutes=s.jwt_ttl_minutes)}
    return jwt.encode(payload, s.jwt_secret, algorithm=ALGO)


def decode_token(token: str) -> dict:
    return jwt.decode(token, get_settings().jwt_secret, algorithms=[ALGO])


def user_from_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    try:
        data = decode_token(token)
    except jwt.PyJWTError:
        return None
    user = db.get(User, int(data["sub"]))
    if user is None or not user.active or user.role == "system":
        return None
    if int(data.get("tv", 0)) != int(user.token_version or 0):
        return None  # revoked (password changed, account disabled, or signed out everywhere)
    return user


def check_password_policy(pw: str) -> None:
    from fastapi import HTTPException
    if len(pw) < 8 or len(pw) > 128 or not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
        raise HTTPException(422, "Password must be 8–128 characters and contain at least one letter and one digit")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else None
    user = user_from_token(db, token)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user


def require(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires role: {', '.join(roles)}")
        return user
    return dep


manager_only = require("manager")
tech_only = require("technician")
parts_only = require("parts")
customer_only = require("customer")
staff = require("manager", "technician", "parts")


def tech_of(db: Session, user: User) -> Technician:
    t = db.query(Technician).filter(Technician.user_id == user.id).one_or_none()
    if t is None:
        raise HTTPException(403, "No technician profile")
    return t


def customer_of(db: Session, user: User) -> Customer:
    c = db.query(Customer).filter(Customer.user_id == user.id).one_or_none()
    if c is None:
        raise HTTPException(403, "No customer profile")
    return c
