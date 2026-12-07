"""End-to-end browser test: four roles plus a SECOND manager session, through the normal dashboards.

Flow: parts delay -> technician blocked (no refresh) -> customer-first case + recommendation -> approval after the
shown cutoff is NOT published, updated plan reviewed and approved -> second manager session converges without
refresh (case leaves Open) -> technician queue + ack -> customer pickup notice -> chat persists -> technician
photo + AI-drafted finding -> quote -> customer asks the assistant, approves -> new decision -> overdue-arrival case
retired by an ordinary check-in, seen live in the other manager session.

Usage:  python tests/e2e/smoke.py --web http://localhost:3000 [--api http://localhost:8000] [--chrome /path/to/chrome]
Requires: pip install playwright && playwright install chromium   (or pass --chrome)
Runs against a TEST-HARNESS server (TQ_TEST_CLOCK=true): it rebuilds practice data via POST /api/_test/reset.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import urllib.request

from playwright.async_api import async_playwright, expect

RESULTS: list[tuple[str, bool, str]] = []


def step(name, ok, info=""):
    RESULTS.append((name, ok, info))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {info}")


async def login(ctx, web, email, pw):
    page = await ctx.new_page()
    await page.goto(f"{web}/login")
    await page.fill("input[type=email]", email)
    await page.fill("input[type=password]", pw)
    await page.click("button[type=submit]")
    await page.wait_for_load_state("networkidle")
    return page


async def wait_live(page):
    await expect(page.get_by_text("Live", exact=True).first).to_be_visible(timeout=15000)


_TOK = {}


def api_post(api, path, body):
    if "m" not in _TOK:
        _TOK["m"] = json.loads(urllib.request.urlopen(urllib.request.Request(f"{api}/api/auth/login", data=json.dumps(
            {"email": "manager@demo.tekqubit.in", "password": "Manager@123"}).encode(), headers={"Content-Type": "application/json"})).read())["token"]
    urllib.request.urlopen(urllib.request.Request(f"{api}/api{path}", data=json.dumps(body).encode(), method="POST",
                                                  headers={"Content-Type": "application/json", "Authorization": f"Bearer {_TOK['m']}"}))


def api_get(api, path):
    if "m" not in _TOK:
        api_post(api, "/_test/clock", {})
    return json.loads(urllib.request.urlopen(urllib.request.Request(
        f"{api}/api{path}", headers={"Authorization": f"Bearer {_TOK['m']}"})).read())


def api_reset(api):
    tok = json.loads(urllib.request.urlopen(urllib.request.Request(f"{api}/api/auth/login", data=json.dumps(
        {"email": "manager@demo.tekqubit.in", "password": "Manager@123"}).encode(), headers={"Content-Type": "application/json"})).read())["token"]
    urllib.request.urlopen(urllib.request.Request(f"{api}/api/_test/reset", method="POST", headers={"Authorization": f"Bearer {tok}"}))
    _TOK.clear()


async def main(web, api, chrome):
    api_reset(api)
    time.sleep(2)
    async with async_playwright() as p:
        kw = {"executable_path": chrome, "args": ["--no-sandbox"]} if chrome else {}
        browser = await p.chromium.launch(**kw)
        cm = await browser.new_context(viewport={"width": 1500, "height": 950})
        cm2 = await browser.new_context(viewport={"width": 1400, "height": 950})
        cp = await browser.new_context(viewport={"width": 1400, "height": 900})
        ct = await browser.new_context(viewport={"width": 420, "height": 900})
        cc = await browser.new_context(viewport={"width": 400, "height": 860})
        mgr = await login(cm, web, "manager@demo.tekqubit.in", "Manager@123")
        mgr2 = await login(cm2, web, "manager@demo.tekqubit.in", "Manager@123")
        parts = await login(cp, web, "parts@demo.tekqubit.in", "Parts@123")
        mike = await login(ct, web, "mike@demo.tekqubit.in", "Tech@123")
        neha = await login(cc, web, "neha@demo.tekqubit.in", "Customer@123")
        await mgr.goto(f"{web}/manager/board")
        await mgr2.goto(f"{web}/manager/recovery")
        for pg in (mgr, mgr2, parts, mike, neha):
            await wait_live(pg)
        step("five sessions live (two managers, parts, technician, customer)", True)

        # 1) parts counter records the delay
        row = parts.locator("tr", has_text="Hyundai Tucson")
        await row.get_by_role("button", name="Delay / ETA").click()
        await parts.locator("[role=dialog] input[type=time]").fill("10:45")
        await parts.get_by_placeholder("e.g. vendor truck delayed").fill("Vendor truck delayed")
        t0 = time.perf_counter()
        await parts.get_by_role("button", name="Record delay").click()
        j90 = mike.locator("div.rounded-2xl", has_text="J-90").first
        await expect(j90.get_by_text("delayed", exact=False).first).to_be_visible(timeout=10000)
        step("technician sees blocked brake job without refresh", True, f"{time.perf_counter() - t0:.2f}s")
        await expect(mgr.get_by_text("Neha Kapoor · Hyundai Tucson").first).to_be_visible(timeout=10000)
        step("manager sees a customer-first case on the board", True, f"{time.perf_counter() - t0:.2f}s")
        await expect(mgr.get_by_text("Recommendation ready").first).to_be_visible(timeout=30000)
        await expect(mgr2.get_by_text("Recommended").first).to_be_visible(timeout=30000)
        step("recommendation generated automatically; visible in both manager sessions", True, f"{time.perf_counter() - t0:.2f}s")

        # 2) the card leads with who is affected; approval after the cutoff is never published silently
        card = mgr.locator("main div.rounded-xl", has_text="Recommended").first
        await expect(card.get_by_text("What you are approving").first).to_be_visible(timeout=5000)
        await expect(card.get_by_text("Keep current order").first).to_be_visible(timeout=5000)
        step("card shows what is approved, who is affected and keep-current-order comparison", True)
        plans = [x for x in api_get(api, "/manager/plans") if x["status"] == "ready" and x["recommended"]]
        vu = api_get(api, f"/manager/plans/{plans[0]['id']}")["metrics"]["valid_until"]
        api_post(api, "/_test/clock", {"set_time": f"{(vu + 2) // 60:02d}:{(vu + 2) % 60:02d}"})
        await card.get_by_role("button", name="Approve & notify").click()
        dlg = mgr.locator("[role=dialog]")
        await dlg.get_by_role("button", name="Approve & notify").click()
        await expect(mgr.get_by_text("Plan updated – please review")).to_be_visible(timeout=15000)
        await expect(mgr.get_by_text("Not published.").first).to_be_visible()
        step("approval after the shown cutoff is NOT published; changes shown by customer", True)
        await dlg.get_by_role("button", name="Approve updated plan").click()
        t1 = time.perf_counter()
        await expect(mgr.get_by_text("Published as v2").first).to_be_visible(timeout=15000)
        await expect(dlg.get_by_text("Handled in schedule v2").first).to_be_visible(timeout=10000)
        step("published v2; dialog confirms which case it settled", True)
        await dlg.get_by_role("button", name="Close", exact=True).last.click()

        # 3) the other manager session converges without refresh, and after reload
        cases = mgr2.locator("main div.rounded-xl", has_text="Cases")
        await expect(cases.get_by_text("Neha Kapoor · Hyundai Tucson")).to_have_count(0, timeout=15000)
        await mgr2.reload()
        await expect(mgr2.get_by_text("Recommendations awaiting approval").first).to_be_visible(timeout=15000)
        cases = mgr2.locator("main div.rounded-xl", has_text="Cases")
        await expect(cases.get_by_text("Neha Kapoor · Hyundai Tucson")).to_have_count(0, timeout=5000)
        step("second manager session dropped the handled case live and after reload", True, f"{time.perf_counter() - t1:.2f}s")

        # 4) technician queue + acknowledgment; customer notice
        await expect(mike.get_by_text("Schedule v2")).to_be_visible(timeout=10000)
        step("technician queue updated to v2 without refresh", True, f"{time.perf_counter() - t1:.2f}s after publish")
        await mike.get_by_label("Notifications").click()
        await expect(mike.get_by_text("Your queue changed (v2)").first).to_be_visible(timeout=5000)
        await mike.get_by_role("button", name="Acknowledge").first.click()
        step("technician acknowledged queue change", True)
        await expect(neha.get_by_text("Updated pickup time for RO-1042").first).to_be_visible(timeout=90000)
        step("customer received committed pickup update", True, f"{time.perf_counter() - t1:.2f}s after publish (incl. coalescing)")

        # 5) chat both directions, persistent
        await neha.goto(f"{web}/customer/messages?ro=1")
        await neha.get_by_placeholder("Type a message…").fill("Will my Tucson be ready by 11:30?")
        await neha.get_by_role("button", name="Send").click()
        await mgr.goto(f"{web}/manager/messages")
        await expect(mgr.get_by_text("Will my Tucson be ready by 11:30?").first).to_be_visible(timeout=10000)
        await mgr.get_by_role("button", name="Neha Kapoor").first.click()
        await mgr.get_by_placeholder("Type a message…").fill("Yes – we'll message you if anything changes.")
        await mgr.get_by_role("button", name="Send").click()
        await expect(neha.locator("div.whitespace-pre-wrap", has_text="we'll message you if anything changes")).to_be_visible(timeout=10000)
        await neha.reload()
        await expect(neha.locator("div.whitespace-pre-wrap", has_text="Will my Tucson be ready by 11:30?")).to_be_visible(timeout=10000)
        step("customer/manager chat both directions, live and persistent", True)

        # 6) technician: photo + spoken/typed note -> AI-drafted finding -> confirm
        cs = await browser.new_context(viewport={"width": 420, "height": 900})
        sara = await login(cs, web, "sara@demo.tekqubit.in", "Tech@123")
        ck = await browser.new_context(viewport={"width": 400, "height": 860})
        kavya = await login(ck, web, "kavya@demo.tekqubit.in", "Customer@123")
        import struct, zlib, tempfile
        def png():
            def ch(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
            raw = (b"\x00" + b"\x63\x75\x45" * 64) * 64
            return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")
        f = tempfile.NamedTemporaryFile(suffix=".png", delete=False); f.write(png()); f.close()
        await sara.goto(f"{web}/tech")
        await sara.get_by_role("button", name="Extra work found").first.click()
        dlg = sara.locator("[role=dialog]")
        await dlg.locator("input[type=file]").set_input_files(f.name)
        await expect(sara.get_by_text("Photo attached to").first).to_be_visible(timeout=10000)
        await dlg.locator("textarea").fill("Drive belt cracked. Replacement recommended. About 30 minutes of extra labor.")
        await dlg.get_by_role("button", name="Draft finding").click()
        await expect(dlg.get_by_text("What the customer will read").first).to_be_visible(timeout=10000)
        await expect(dlg.locator("select").first).to_have_value("BELT-DRV")
        await expect(dlg.locator("input[type=number]").first).to_have_value("30")
        await dlg.get_by_role("button", name="Confirm & send to advisor").dblclick()
        await expect(sara.get_by_text("Finding sent to the advisor").first).to_be_visible(timeout=10000)
        ro44 = next(r["ro_id"] for r in api_get(api, "/manager/appointments") if r.get("ro") == "RO-1044")
        assert len(api_get(api, f"/manager/ros/{ro44}")["findings"]) == 1, "double tap must create one finding"
        step("technician photo + note -> drafted finding (belt, 30 min labour) -> confirmed once", True)
        await mgr.goto(f"{web}/manager/appointments?ro={ro44}")
        await mgr.get_by_role("button", name="Prepare quote (1)").click()
        await mgr.get_by_role("button", name="Send to customer").click()
        await expect(mgr.get_by_text("Quote sent to customer").first).to_be_visible(timeout=10000)
        step("advisor priced and sent the itemised quote", True)

        # 7) customer asks the assistant, then explicitly approves
        await kavya.goto(f"{web}/customer")
        await kavya.get_by_role("button", name="What is this extra charge for?").click()
        await expect(kavya.get_by_text("Itemised:").first).to_be_visible(timeout=10000)
        await expect(kavya.get_by_role("button", name="Review quote").first).to_be_visible()
        step("assistant explained the charge from the customer's own quote and offered Review quote", True)
        await kavya.goto(f"{web}/customer/approvals")
        await expect(kavya.locator("img[alt='Inspection evidence']").first).to_be_visible(timeout=15000)
        await expect(kavya.get_by_text("provisional").first).to_be_visible()
        await kavya.locator("main").get_by_role("button", name="Approve").first.click()
        await kavya.get_by_role("button", name="Confirm my decision").click()
        await kavya.locator("[role=dialog]").get_by_role("button", name="Confirm").dblclick()
        await expect(kavya.get_by_text("Past decisions")).to_be_visible(timeout=10000)
        step("customer saw photo, explanation, provisional pickup impact; approved once", True)
        await expect(mgr2.get_by_text("Kavya Rao · Honda City").first).to_be_visible(timeout=30000)
        step("approved extra work reached the managers as a new case", True)

        # 8) overdue arrival retired by an ordinary check-in, seen live in the other session
        api_post(api, "/_test/clock", {"set_time": "11:20"})
        await expect(mgr2.get_by_text("Kabir Menon · Hyundai Verna").first).to_be_visible(timeout=30000)
        step("overdue-arrival case appears with the customer and owner", True)
        ro55 = next(r["ro_id"] for r in api_get(api, "/manager/appointments") if r.get("ro") == "RO-1055")
        await mgr.goto(f"{web}/manager/appointments?ro={ro55}")
        await mgr.get_by_placeholder("record: MALC381CLNM105512").fill("MALC381CLNM105512")
        await mgr.get_by_placeholder("last: 36700").fill("36800")
        t2 = time.perf_counter()
        await mgr.get_by_role("button", name="Verify & mark arrived").dblclick()
        cases = mgr2.locator("main div.rounded-xl", has_text="Cases")
        await expect(cases.get_by_text("Customer not arrived")).to_have_count(0, timeout=15000)
        step("check-in retired the overdue-arrival case in the other session without refresh", True, f"{time.perf_counter() - t2:.2f}s")
        await browser.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="http://localhost:3000")
    ap.add_argument("--api", default="http://localhost:8000", help="used to reset the demo before running; '' to skip")
    ap.add_argument("--chrome", default=None)
    a = ap.parse_args()
    try:
        asyncio.run(main(a.web, a.api, a.chrome))
    except Exception as e:  # noqa: BLE001
        step("unexpected failure", False, repr(e)[:400])
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} steps passed")
    raise SystemExit(1 if failed else 0)
