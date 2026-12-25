"""Drafts (roadmap step 9.3) in a browser: an alarm burst is triaged, read, edited and approved; a handover is
rejected; the Arabic page. Run from the repository root:  python -m pytest platform/tests/test_aiops_gui.py -q
"""
import asyncio

import pytest

from test_tenancy import PW, Stack  # noqa: F401  (also puts platform/ on sys.path)


def test_drafts_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            al = s.platform.alarms
            al.register_external({"rule_id": "t.trip", "name": "Tripped", "priority": "high"})
            for i in range(6):
                await al.raise_external("t.trip", f"p{i}", None, True, f"Pump P-{i} tripped")
            browser = await p.chromium.launch()
            errors = []
            ctx = await browser.new_context(viewport={"width": 1440, "height": 1000})
            pg = await ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: asyncio.ensure_future(d.accept("not this shift")))
            await pg.goto(s.base + "/")
            await pg.wait_for_selector("#login-form", state="visible")
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#login", state="hidden")
            await pg.goto(s.base + "/#drafts")
            await pg.wait_for_selector("#dr-triage")
            assert "written by rules" in await pg.inner_text("#dr-model")
            await pg.click("#dr-triage")
            card = pg.locator("[data-kind=triage]")
            await card.wait_for()
            assert "Alarm burst: 6 alarms" in await card.inner_text()
            ta = card.locator("textarea")
            await ta.fill((await ta.input_value()) + "\nCalled the electrician.")
            await card.locator("[data-approve]").click()
            await pg.wait_for_selector("#dr-none")                                       # nothing left to approve
            await pg.click("[data-filter=approved]")
            await pg.wait_for_selector("[data-kind=triage].draft-approved")
            txt = await pg.inner_text("[data-kind=triage]")
            assert "6 alarms acknowledged" in txt and "admin" in txt, txt
            assert all(a["acked"] for a in al.alarms.values())
            d = (await s.platform.aiops.drafts())[0]
            assert d["text"].endswith("Called the electrician.") and d["edited_by"] == "admin"
            # a handover, rejected with a reason
            await pg.click("[data-filter=draft]")
            await pg.click("#dr-handover")
            await pg.wait_for_selector("[data-kind=handover]")
            await pg.click("[data-kind=handover] [data-reject]")
            await pg.wait_for_selector("#dr-none")
            assert [x["result"]["reason"] for x in await s.platform.aiops.drafts(state="rejected")] == ["not this shift"]
            await pg.screenshot(path="/tmp/aiops-drafts.png", full_page=True)
            # Arabic
            await pg.evaluate("localStorage.setItem('opcare-lang', 'ar')")
            await pg.reload()
            await pg.wait_for_selector("#dr-triage")
            assert "فرز موجة الإنذارات" in await pg.inner_text("#dr-triage")
            await pg.click("[data-filter=all]")
            await pg.wait_for_selector("[data-kind=triage]")
            assert "موجة إنذارات" in await pg.inner_text("[data-kind=triage] h3")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
