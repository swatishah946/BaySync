from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .db import SessionLocal, get_db
from .realtime import hub, router as ws_router
from .routers import billing, common, customer, manager, messages, parts, recovery, technician
from .security import manager_only
from .models import User

log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    from . import demo
    # migrations (retried while the database wakes up) + DEMO_MODE practice data or the first-manager bootstrap.
    # A genuine failure is logged and raised: the server does not start in a half-initialised state.
    await asyncio.to_thread(demo.startup)
    hub.task = asyncio.create_task(hub.run())
    stop = None
    if s.run_workers_in_api:
        from .workers.main import start_threads
        stop = start_threads()
    yield
    hub.task.cancel()
    if stop:
        stop.set()


_prod = get_settings().env == "production"
app = FastAPI(title="BaySync Appointment & Dispatch Orchestrator", version="1.2.0", lifespan=lifespan,
              docs_url=None if _prod else "/docs", redoc_url=None, openapi_url=None if _prod else "/openapi.json")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    h.setdefault("Cross-Origin-Resource-Policy", "same-site")
    if not request.url.path.startswith("/docs"):
        h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    h.setdefault("Cache-Control", "no-store")
    if _prod or request.headers.get("x-forwarded-proto") == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return resp
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(IntegrityError)
async def integrity(_req: Request, exc: IntegrityError):
    raw = str(exc.orig) if exc.orig else ""
    log.warning("integrity error: %s", raw.split("\n")[0])
    if "ck_reserved_le_on_hand" in raw or "ck_on_hand_nonneg" in raw:
        msg = "Insufficient stock (inventory cannot go negative or be over-reserved)"
    elif "one_open_clock_per_tech" in raw:
        msg = "Technician already has an active clock"
    elif "uq_" in raw or "duplicate key" in raw:
        msg = "This change conflicts with one that was just saved. Please refresh and try again."
    else:
        msg = "The change could not be saved because of conflicting data. Please refresh and try again."
    return JSONResponse({"detail": msg}, status_code=409)


@app.exception_handler(Exception)
async def unhandled(_req: Request, exc: Exception):
    log.exception("unhandled error: %s", exc)
    return JSONResponse({"detail": "Unexpected server error. The problem has been logged."}, status_code=500)


@app.exception_handler(RequestValidationError)
async def validation(_req: Request, exc: RequestValidationError):
    errs = [f"{'.'.join(str(x) for x in e['loc'][1:])}: {e['msg']}" for e in exc.errors()]
    return JSONResponse({"detail": "; ".join(errs) or "Invalid request"}, status_code=422)


for r in (common.router, manager.router, technician.router, parts.router, customer.router, messages.router,
          billing.router, ws_router, recovery.router):
    app.include_router(r)
if get_settings().test_clock:
    from .routers import testing as _testing
    app.include_router(_testing.router)


@app.get("/api/manager/impact")
def impact(seed: int = 7, user: User = Depends(manager_only)):
    from .scheduling import simulation
    if not 1 <= seed <= 1000:
        raise HTTPException(422, "seed 1..1000")
    return simulation.compare(seed, True)
