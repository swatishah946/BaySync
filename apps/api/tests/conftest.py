import os
import uuid

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://tek:tek@localhost:5432/tekqubit_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ["TQ_TEST_CLOCK"] = "true"
os.environ["RUN_WORKERS_IN_API"] = "false"
os.environ["PICKUP_NOTICE_COALESCE_S"] = "0"
os.environ["SOLVER_TIME_LIMIT_S"] = "0.8"
os.environ["RISK_SAMPLES"] = "200"
os.environ["UPLOAD_DIR"] = "/tmp/tq-test-uploads"

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.seed import init_schema, reset_all, seed
from app.services import planning


@pytest.fixture(scope="session")
def client():
    init_schema()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_db():
    init_schema()
    with SessionLocal() as db:
        reset_all(db)
        seed(db)
    yield


PW = {"manager": "Manager@123", "technician": "Tech@123", "parts": "Parts@123", "customer": "Customer@123"}


class Api:
    def __init__(self, client, email, role):
        self.c = client
        r = client.post("/api/auth/login", json={"email": email, "password": PW[role]})
        assert r.status_code == 200, r.text
        self.h = {"Authorization": "Bearer " + r.json()["token"]}
        self.user = r.json()["user"]

    def get(self, path, **kw):
        return self.c.get("/api" + path, headers={**self.h, **kw.pop("headers", {})}, **kw)

    def post(self, path, json=None, **kw):
        return self.c.post("/api" + path, json=json, headers={**self.h, **kw.pop("headers", {})}, **kw)

    def patch(self, path, json=None):
        return self.c.patch("/api" + path, json=json, headers=self.h)

    def ok(self, method, path, json=None, **kw):
        r = getattr(self, method)(path, json=json, **kw) if method != "get" else self.get(path, **kw)
        assert r.status_code < 300, f"{method} {path} -> {r.status_code} {r.text}"
        return r.json()


@pytest.fixture
def mgr(client):
    return Api(client, "manager@demo.tekqubit.in", "manager")


@pytest.fixture
def parts(client):
    return Api(client, "parts@demo.tekqubit.in", "parts")


@pytest.fixture
def mike(client):
    return Api(client, "mike@demo.tekqubit.in", "technician")


@pytest.fixture
def sara(client):
    return Api(client, "sara@demo.tekqubit.in", "technician")


@pytest.fixture
def tom(client):
    return Api(client, "tom@demo.tekqubit.in", "technician")


@pytest.fixture
def neha(client):
    return Api(client, "neha@demo.tekqubit.in", "customer")


@pytest.fixture
def arjun(client):
    return Api(client, "arjun@demo.tekqubit.in", "customer")


def run_planner():
    """Synchronously run what the planner worker does (no debounce)."""
    out = []
    with SessionLocal() as db:
        for did, date in planning.pending_dates(db, 0):
            out.append(planning.analyze(db, did, date))
            db.commit()
    return out


def job_id(mgr, code):
    b = mgr.ok("get", "/manager/board")
    for x in b["blocks"] + b["unassigned"] + b["completed"]:
        if x["code"] == code:
            return x["job_id"]
    raise KeyError(code)


def jp_id(parts, job_code):
    return next(r["id"] for r in parts.ok("get", "/parts/requests") if r["job"] == job_code)


def key():
    return uuid.uuid4().hex
