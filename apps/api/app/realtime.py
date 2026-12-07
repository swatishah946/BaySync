"""Authenticated WebSocket gateway. PostgreSQL is authoritative; Redis Streams is transport.

* The server decides audiences (roles/users) when the event is written; clients cannot subscribe to
  arbitrary topics.
* On connect the client sends its last cursor (global delivery seq); the server replays audience-filtered
  events from the DB, then streams live events. Filtered-out events still advance the cursor via
  periodic `cursor` frames, so clients never see false gaps.
* Payloads are minimal (ids + safe summary); clients refetch authorized records via REST.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict

import redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select

from .config import get_settings
from .db import SessionLocal
from .models import Event, User
from .security import user_from_token

log = logging.getLogger("realtime")
STREAM = "tq:events"
router = APIRouter()


def visible(audience: dict, user: User) -> bool:
    audience = audience or {}
    return user.role in (audience.get("roles") or []) or user.id in (audience.get("users") or [])


class Hub:
    def __init__(self):
        self.clients: dict[int, set] = defaultdict(set)  # dealership -> {(ws, user)}
        self.last_seq = 0
        self.task: asyncio.Task | None = None

    def add(self, ws, user):
        self.clients[user.dealership_id].add((ws, user))

    def remove(self, ws, user):
        self.clients[user.dealership_id].discard((ws, user))

    async def fanout(self, msg: dict):
        self.last_seq = max(self.last_seq, int(msg["seq"]))
        dead = []
        for ws, user in list(self.clients.get(int(msg["dealership_id"]), ())):
            try:
                if visible(msg["audience"], user):
                    await ws.send_json({"kind": "event", "seq": msg["seq"], "id": msg["id"], "type": msg["type"],
                                        "payload": msg["payload"], "schedule_version": msg.get("schedule_version")})
                else:
                    await ws.send_json({"kind": "cursor", "seq": msg["seq"]})
            except Exception:  # noqa: BLE001
                dead.append((ws, user))
        for d in dead:
            self.clients[d[1].dealership_id].discard(d)

    async def run(self):
        r = aioredis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=30)
        last_id = "$"
        while True:
            try:
                res = await r.xread({STREAM: last_id}, block=5000, count=100)
                for _stream, entries in res or []:
                    for entry_id, fields in entries:
                        last_id = entry_id
                        try:
                            await self.fanout(json.loads(fields["data"]))
                        except Exception as e:  # noqa: BLE001
                            log.warning("fanout failed: %s", e)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("redis read failed (%s); retrying", e)
                await asyncio.sleep(1)


hub = Hub()


@router.websocket("/api/ws")
async def ws_endpoint(ws: WebSocket):
    """Auth is the first message: {"type": "auth", "token": "...", "cursor": N}. Tokens never travel in URLs
    (which end up in proxy/access logs). Unauthenticated sockets are closed after 5 seconds."""
    origin = ws.headers.get("origin")
    allowed = get_settings().cors_origins
    if origin and allowed and origin not in allowed:
        await ws.close(code=4403)
        return
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=5)
    except Exception:  # noqa: BLE001
        await ws.close(code=4401)
        return
    token = first.get("token") if isinstance(first, dict) and first.get("type") == "auth" else None
    try:
        cursor = int(first.get("cursor") or 0) if isinstance(first, dict) else 0
    except (TypeError, ValueError):
        cursor = 0
    with SessionLocal() as db:
        user = user_from_token(db, token)
        if user is None:
            await ws.close(code=4401)
            return
        db.expunge(user)
    hub.add(ws, user)
    try:
        with SessionLocal() as db:
            head = db.scalar(select(func.max(Event.seq)).where(Event.dealership_id == user.dealership_id)) or 0
            replay = []
            if 0 < cursor < head:
                rows = db.scalars(select(Event).where(Event.dealership_id == user.dealership_id,
                                                      Event.seq > cursor, Event.seq.is_not(None))
                                  .order_by(Event.seq).limit(500))
                replay = [e for e in rows if visible(e.audience, user)]
        await ws.send_json({"kind": "hello", "cursor": head, "replayed": len(replay),
                            "user": {"id": user.id, "role": user.role}})
        for e in replay:
            await ws.send_json({"kind": "event", "seq": e.seq, "id": str(e.id), "type": e.type, "payload": e.payload,
                                "replay": True, "schedule_version": e.schedule_version})
        await ws.send_json({"kind": "cursor", "seq": head})
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=25)
                if msg == "ping":
                    await ws.send_json({"kind": "pong", "seq": hub.last_seq})
            except asyncio.TimeoutError:
                with SessionLocal() as db:   # re-check revocation / account disable every heartbeat
                    if user_from_token(db, token) is None:
                        await ws.close(code=4401)
                        return
                await ws.send_json({"kind": "ping", "seq": hub.last_seq})
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        log.info("ws closed: %s", e)
    finally:
        hub.remove(ws, user)
