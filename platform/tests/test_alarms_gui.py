"""Alarms screen (roadmap step 2.1) in a real browser: write a rule, see the alarm arrive live with the header badge,
acknowledge, shelve with a reason, comment, read the journal and the figures; a flood of 300 alarms stays usable.
Then the same screen on the hosted demo (tools/demo/web/mock-backend.js, no server).

Run from the repository root:  python -m pytest platform/tests/test_alarms_gui.py -q
"""
import asyncio
import pathlib
import time

import pytest

from test_alarms import ROOT, Stack  # noqa: F401  (also puts platform/ on sys.path)


def test_alarms_screen_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.send([("ps.tank.level", 60.0, 192), ("gate.barrier", "closed", 192)])
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng#alarms")
            await pg.wait_for_selector("#view-alarms .empty-alarms")
            assert "Everything is normal" in await pg.inner_text("#alarm-rows")

            # a rule, written on the Rules page
            await pg.click("#alarms-view-rules")
            await pg.wait_for_selector("#rule-new")
            await pg.click("#rule-new")
            await pg.fill("#rule-id", "tank-low")
            await pg.fill("#rule-name", "Tank level low")
            await pg.select_option("#rule-kind", "tag")
            await pg.fill("#rule-tag", "ps.tank.level")
            await pg.select_option("#rule-cond", "low")
            await pg.fill("#rule-limit", "25")
            await pg.fill("#rule-deadband", "2")
            await pg.select_option("#rule-priority", "high")
            await pg.fill("#rule-message", "Tank at {value} {unit} (below {limit} %)")
            await pg.click("#rule-save")
            await pg.wait_for_selector("#toast:has-text('watches 1 tag')")
            await pg.wait_for_selector("[data-rule='tank-low']")
            # a bad one is explained, not saved
            await pg.click("#rule-new")
            await pg.fill("#rule-id", "bad")
            await pg.select_option("#rule-kind", "tag")
            await pg.fill("#rule-tag", "ps.nothing")
            await pg.click("#rule-save")
            await pg.wait_for_selector("#rule-error")

            # the alarm arrives live, with the badge, flashing until acknowledged
            await pg.click("#alarms-view-active")
            await pg.wait_for_selector("#alarm-summary .akpi")
            await s.send([("ps.tank.level", 21.5, 192)])
            row = "tr[data-alarm='tank-low|ps.tank.level']"
            await pg.wait_for_selector(row, timeout=5000)
            assert "Tank at 21.5 % (below 25 %)" in await pg.inner_text(row)
            assert "Unacknowledged" in await pg.inner_text(row)
            await pg.wait_for_selector("#alarm-badge.hot:not([hidden])", timeout=20000)
            assert await pg.inner_text("#alarm-badge") == "1"
            await pg.click(f"{row} [data-ack]")
            await pg.wait_for_selector(f"{row}.s-ack_active", timeout=5000)

            # comment, shelve with a reason, show shelved, unshelve
            await pg.click(f"{row} [data-comment]")
            await pg.fill("#comment-text", "Inlet valve stuck; maintenance called")
            await pg.click("#comment-go")
            await pg.wait_for_selector("#toast:has-text('Comment added')")
            await pg.click(f"{row} [data-shelve]")
            await pg.click("#shelve-go")                                         # no reason: refused
            assert await pg.locator("#shelve-reason:invalid").count() == 1
            await pg.fill("#shelve-reason", "Valve being replaced today")
            await pg.select_option("#shelve-minutes", "240")
            await pg.click("#shelve-go")
            await pg.wait_for_selector("#toast:has-text('Shelved for 240 min')")
            await pg.wait_for_selector(row, state="detached", timeout=5000)
            await pg.check("#alarm-shelved")
            await pg.wait_for_selector(f"{row}.shelved")
            assert "Valve being replaced today" in await pg.inner_text(row)
            await pg.click(f"{row} [data-shelve]")
            await pg.click("#unshelve-go")
            await pg.wait_for_selector("#toast:has-text('Unshelved')")

            # a flood: 300 villas lose power at once; the screen stays quick and says so
            villas = [(f"ps.v{i:03d}.supply", "bool", None) for i in range(300)]
            for t, dt, unit in villas:
                await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, ?)", (t, dt, unit))
            for i in range(300):
                st, r = await s.call("POST", "/api/alarm-rules", body={"rule_id": f"v{i:03d}", "name": f"Villa {i} power", "target": {"tag": f"ps.v{i:03d}.supply"},
                                                                       "condition": {"type": "equals", "value": False}, "priority": "low"})
                assert st == 201, r
            t0 = time.time()
            await s.send([(f"ps.v{i:03d}.supply", False, 192) for i in range(300)])
            await pg.wait_for_function("document.querySelectorAll('#alarm-rows tr.arow').length >= 301", timeout=15000)
            shown_in = time.time() - t0
            await pg.wait_for_selector("#alarm-flood", timeout=20000)
            await pg.screenshot(path=str(pathlib.Path("/tmp") / "alarms-flood.png"))
            assert await pg.locator("#alarm-rows tr.arow").first.get_attribute("data-alarm") == "tank-low|ps.tank.level"    # high before low
            await pg.fill("#alarm-search", "villa 12")
            assert await pg.locator("#alarm-rows tr.arow").count() == 11                                                  # 12, 120 … 129
            await pg.fill("#alarm-search", "")
            await pg.select_option("#alarm-priority", "low")
            await pg.click("#ack-shown")
            await pg.wait_for_selector("#toast:has-text('300 alarm(s) acknowledged')")

            # the journal and the figures
            await pg.click("#alarms-view-history")
            await pg.wait_for_selector("#alarm-history tbody tr")
            text = await pg.inner_text("#alarm-history")
            for word in ("Active", "Acknowledged", "Shelved", "Unshelved", "Comment", "maintenance called"):
                assert word in text, word
            await pg.click("#alarms-view-figures")
            await pg.wait_for_selector("#alarm-figures")
            assert "time in flood" in (await pg.inner_text("#alarm-figures")).lower()
            await pg.screenshot(path=str(pathlib.Path("/tmp") / "alarms-figures.png"))
            await browser.close()
            assert errors == [], errors
            print(f"\n  300-alarm flood on screen in {shown_in:.1f} s")
    asyncio.run(run())


def test_hosted_demo_alarms(tmp_path):
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-alarms")
            await pg.click("#alarms-view-rules")
            await pg.wait_for_selector("[data-rule='tx-winding-hot']")
            assert await pg.locator("#rule-table tbody tr").count() == 4
            await pg.click("#rule-new")
            await pg.fill("#rule-id", "incomer-voltage-high")
            await pg.select_option("#rule-kind", "tag")
            await pg.fill("#rule-tag", "ss-giza.mcc01.incomer.voltage-l1")
            await pg.select_option("#rule-cond", "high")
            await pg.fill("#rule-limit", "200")
            await pg.select_option("#rule-priority", "critical")
            await pg.click("#rule-save")
            await pg.wait_for_selector("#toast:has-text('watches 1 tag')")
            await pg.click("#alarms-view-active")
            row = "tr[data-alarm='incomer-voltage-high|ss-giza.mcc01.incomer.voltage-l1']"
            await pg.wait_for_selector(row, timeout=20000)
            await pg.wait_for_selector("#alarm-badge.hot:not([hidden])", timeout=20000)
            await pg.click(f"{row} [data-ack]")
            await pg.wait_for_selector(f"{row}.s-ack_active", timeout=5000)
            await pg.click("#alarms-view-history")
            await pg.wait_for_selector("#alarm-history tbody tr")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
