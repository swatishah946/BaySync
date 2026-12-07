"""Measure (1) fact-commit -> WebSocket delivery latency and (2) planner timings on the demo workload.

Usage: python scripts/bench.py --api http://localhost:8000 [--n 50]
Requires the API + worker running (relay must be active). Prints p50/p95/max. Run against a freshly reset demo.
"""
import argparse
import asyncio
import json
import statistics
import sys
import time
import urllib.request
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "apps", "api"))


def call(api, path, body=None, tok=None, method=None):
    req = urllib.request.Request(api + "/api" + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + tok} if tok else {})},
                                 method=method or ("POST" if body is not None else "GET"))
    return json.loads(urllib.request.urlopen(req).read() or "null")


async def ws_latency(api, n):
    import websockets
    tok = call(api, "/auth/login", {"email": "manager@demo.tekqubit.in", "password": "Manager@123"})["token"]
    board = call(api, "/manager/board", tok=tok)
    job = next(b for b in board["blocks"] if b["status"] == "scheduled")["job_id"]
    lat = []
    async with websockets.connect(api.replace("http", "ws") + f"/api/ws?token={tok}") as ws:
        await ws.recv()
        for i in range(n):
            t0 = time.perf_counter()
            req = urllib.request.Request(api + f"/api/manager/jobs/{job}", data=json.dumps({"priority": 1 + i % 5}).encode(),
                                         headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok}, method="PATCH")
            urllib.request.urlopen(req).read()
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if m.get("kind") == "event" and m.get("type") == "job.updated" and m["payload"].get("priority") == 1 + i % 5:
                    lat.append((time.perf_counter() - t0) * 1000)
                    break
    return lat


def planner_timings(n):
    from app.scheduling import planner, scenario, dispatch
    h, c, total, disp = [], [], [], []
    for _ in range(n):
        snap, ids = scenario.build(parts_eta={"J-90": 645})
        t = time.perf_counter()
        cands = planner.generate_candidates(snap, time_limit=1.5, risk_samples=500)
        total.append((time.perf_counter() - t) * 1000)
        for x in cands:
            h.append(x.solve_ms["heuristic_ms"])
            c.append(x.solve_ms.get("cpsat_ms", 0))
        t = time.perf_counter()
        dispatch.recommend(snap, ids["jobs"]["J-105"])
        disp.append((time.perf_counter() - t) * 1000)
    return h, c, total, disp


def stats(name, xs):
    xs = sorted(xs)
    p95 = xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]
    print(f"{name}: n={len(xs)} p50={statistics.median(xs):.1f} ms p95={p95:.1f} ms max={xs[-1]:.1f} ms")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--n", type=int, default=50)
    a = ap.parse_args()
    stats("commit->websocket (manager, job.updated)", asyncio.run(ws_latency(a.api, a.n)))
    h, c, total, disp = planner_timings(5)
    stats("heuristic per strategy", h)
    stats("cp-sat per strategy (1.5 s cap)", c)
    stats("full candidate generation (3 strategies + Guardian + 500-sample Monte Carlo)", total)
    stats("dispatch recommendation", disp)
