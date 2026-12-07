"""Judge acceptance flow in a real browser, on the REAL clock (no test harness):

briefing -> approve Priya's leave -> review a future slot -> offer it -> Neha accepts on a phone-sized screen ->
technician calendar + manager action list update.

Needs a fresh practice workshop:   python -m app.seed --practice      (planned-leave story on the next open day)
Usage:  python tests/e2e/leave_flow.py --web http://localhost:3000
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time

from playwright.async_api import async_playwright, expect

RESULTS: list[tuple[str, bool]] = []


def step(name, ok=True, info=""):
    RESULTS.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {info}")


async def login(ctx, web, email, pw):
    pg = await ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    await pg.goto(f"{web}/login")
    await pg.fill("input[type=email]", email)
    await pg.fill("input[type=password]", pw)
    await pg.keyboard.press("Enter")
    await pg.wait_for_url(lambda u: "/login" not in u, timeout=20000)
    pg._errs = errors  # noqa: SLF001
    return pg


async def run(web: str, chrome: str | None):
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=chrome) if chrome else await p.chromium.launch()
        mgr = await login(await b.new_context(viewport={"width": 1366, "height": 900}), web,
                          "manager@demo.tekqubit.in", "Manager@123")
        phone = dict(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        neha = await login(await b.new_context(**phone), web, "neha@demo.tekqubit.in", "Customer@123")
        priya = await login(await b.new_context(**phone), web, "priya@demo.tekqubit.in", "Tech@123")
        try:
            # 1) the briefing leads with the leave decision
            await mgr.goto(f"{web}/manager")
            await expect(mgr.get_by_text("What needs my attention?").first).to_be_visible(timeout=15000)
            await expect(mgr.get_by_text("You have 1 decision to make").first).to_be_visible(timeout=15000)
            await expect(mgr.get_by_text("requested leave").first).to_be_visible()
            step("briefing: 'You have 1 decision' with Priya's leave request, who/why/next/when")
            await expect(priya.get_by_text("Pending manager approval").first).to_be_visible(timeout=15000)
            step("technician sees her request as pending (not yet approved)")
            # 2) approve the leave (decision 1)
            await mgr.get_by_role("button", name="Review request").first.click()
            await expect(mgr.get_by_text("Customers affected").first).to_be_visible(timeout=10000)
            await expect(mgr.get_by_text("Neha Kapoor").first).to_be_visible()
            await mgr.get_by_role("button", name="Approve leave").click()
            await expect(mgr.get_by_text("Decided by").first).to_be_visible(timeout=10000)
            step("leave approved from the preview (affected customers shown before deciding)")
            await expect(priya.get_by_text("Approved").first).to_be_visible(timeout=15000)
            step("technician's status updated live to Approved")
            # 3) review a future slot and offer it (decision 3 is the customer's)
            await mgr.get_by_role("button", name="Offer Neha a new slot").click()
            await expect(mgr.get_by_role("button", name="Offer slot").first).to_be_visible(timeout=15000)
            slot_txt = await mgr.locator("div.rounded-lg", has=mgr.get_by_role("button", name="Offer slot")).first.inner_text()
            await mgr.get_by_role("button", name="Offer slot").first.click()
            await expect(mgr.get_by_text("Awaiting customer").first).to_be_visible(timeout=10000)
            step("future slot reviewed and offered", info=slot_txt.replace("\n", " ")[:80])
            # 4) Neha accepts on her phone
            t0 = time.perf_counter()
            await neha.goto(f"{web}/customer")
            await expect(neha.get_by_text("New time offered for your").first).to_be_visible(timeout=15000)
            await neha.get_by_text("New time offered for your").first.click()
            await neha.get_by_role("button", name="Accept").click()
            await expect(neha.get_by_text("Booked.").first).to_be_visible(timeout=15000)
            step("customer accepted on a phone-sized screen", info=f"{time.perf_counter() - t0:.1f}s")
            # 5) manager action list and technician calendar update
            await mgr.keyboard.press("Escape")
            await mgr.goto(f"{web}/manager")
            await expect(mgr.get_by_text("What needs my attention?").first).to_be_visible(timeout=15000)
            await expect(mgr.get_by_text("Awaiting Neha").first).not_to_be_visible(timeout=15000)
            step("manager action list no longer waits on Neha")
            import datetime as dt
            label = " ".join(slot_txt.split()[:3])                       # e.g. "Tue 08 Dec"
            yr = dt.date.today().year
            day = dt.datetime.strptime(f"{label} {yr}", "%a %d %b %Y").date()
            if day < dt.date.today():
                day = day.replace(year=yr + 1)
            await mgr.goto(f"{web}/manager/board?date={day.isoformat()}")
            await expect(mgr.get_by_text("EV diagnostics").first).to_be_visible(timeout=15000)
            step("technician calendar (workshop board) shows Neha's rebooked EV diagnostics", info=day.isoformat())
            for pg, who in ((mgr, "manager"), (neha, "customer"), (priya, "technician")):
                errs = pg._errs  # noqa: SLF001
                step(f"no client-side errors ({who})", not errs, "; ".join(errs)[:200])
        except Exception as e:  # noqa: BLE001
            step("unexpected failure", False, repr(e)[:400])
        await b.close()
    ok = sum(1 for _, x in RESULTS if x)
    print(f"\n{ok}/{len(RESULTS)} steps passed")
    return ok == len(RESULTS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--chrome")
    a = ap.parse_args()
    sys.exit(0 if asyncio.run(run(a.web.rstrip("/"), a.chrome)) else 1)
