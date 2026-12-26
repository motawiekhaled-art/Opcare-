"""Admin → Logbook areas: the shift logbook's areas and their shifts from a screen (before, only the production settings
API). Run from the repository root:  python -m pytest platform/tests/test_logbook_areas_gui.py -q
"""
import asyncio

import pytest

from test_tenancy import PW, Stack  # noqa: F401  (also puts platform/ on sys.path)


def test_logbook_areas_api_roles():
    async def run():
        from test_industry_packs import Stack as TokStack
        async with TokStack() as s:
            assert (await s.call("GET", "/api/production/settings", "t-op"))[0] == 403
            st, r = await s.call("GET", "/api/production/settings", "t-eng")
            assert st == 200 and r["areas"] == []
            st, r = await s.call("PUT", "/api/production/settings", "t-eng", {"areas": [{"area_id": "ops", "name": "Control room", "shifts": [
                {"name": "Day", "from": "07:00", "to": "19:00"}, {"name": "Night", "from": "19:00", "to": "07:00", "days": [5, 6, 0, 1, 2, 3, 4]}]}]})
            assert st == 200
            st, r = await s.call("GET", "/api/production/settings", "t-eng")
            assert [x["name"] for x in r["areas"][0]["shifts"]] == ["Day", "Night"]
            assert (await s.call("PUT", "/api/production/settings", "t-eng", {"areas": [{"area_id": "ops", "name": "Control room", "shifts": [
                {"name": "Day", "from": "07:00", "to": "07:00"}]}]}))[0] == 400
    asyncio.run(run())


def test_logbook_areas_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            errors = []
            pg = await (await browser.new_context(viewport={"width": 1440, "height": 1000})).new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: errors.append(f"dialog: {d.message}"))
            await pg.goto(s.base + "/")
            await pg.wait_for_selector("#login-form", state="visible")
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#login", state="hidden")
            await pg.goto(s.base + "/#admin")
            await pg.click("#admin-logbook-areas")
            await pg.wait_for_selector("#la-none")
            # the control room: three 8-hour shifts from the pattern
            await pg.click("#la-add")
            area = pg.locator("[data-area]").nth(0)
            await area.locator(".la-name").fill("Utilities control room")
            await area.locator(".la-name-ar").fill("غرفة تحكم المرافق")
            await area.locator("select[aria-label='Shift pattern']").select_option("3x8")
            assert await area.locator("tbody tr").count() == 3
            # the workshop: one day shift, Saturday to Wednesday, then Thursday added
            await pg.click("#la-add")
            ws = pg.locator("[data-area]").nth(1)
            await ws.locator(".la-name").fill("Maintenance workshop")
            await ws.locator("select[aria-label='Shift pattern']").select_option("office")
            await ws.locator("tbody tr").nth(0).locator("label:has-text('Thu') input").check()
            await pg.click("#la-save")
            # the page re-renders from the server after a save: the saved area's id is then read-only
            await pg.wait_for_function("(() => { const e = document.querySelector('[data-area=\"utilities-control-room\"] .la-id'); return e && e.disabled; })()")
            for _ in range(100):                                  # the save has reached the server
                if len(s.platform.production.settings["areas"]) == 2:
                    break
                await asyncio.sleep(0.1)
            areas = s.platform.production.settings["areas"]
            assert [a["area_id"] for a in areas] == ["utilities-control-room", "maintenance-workshop"]
            assert [x["from"] for x in areas[0]["shifts"]] == ["08:00", "16:00", "00:00"] and areas[0]["name_ar"] == "غرفة تحكم المرافق"
            assert areas[1]["shifts"][0]["days"] == [0, 1, 2, 3, 5, 6]                     # Saturday to Thursday
            # the logbook follows: the current shift of the control room
            v = await s.platform.production.shift_view("utilities-control-room")
            assert v["shift"]["name"] in ("Morning", "Evening", "Night")
            # an invalid shift is refused with the platform's message, nothing changes
            ctrl = pg.locator("[data-area='utilities-control-room']")
            # set the time and fire the input event as a person's typing does (fill() on a time input varies by browser build)
            await ctrl.locator("tbody tr").nth(0).locator("input[type=time]").nth(1).evaluate(
                "(e) => { e.value = '08:00'; e.dispatchEvent(new Event('input', {bubbles: true})); }")
            await pg.evaluate("document.getElementById('toast').hidden = true")
            await pg.click("#la-save")
            await pg.wait_for_function("!document.getElementById('toast').hidden && document.getElementById('toast').dataset.kind === 'error'")
            assert "from and to must differ" in await pg.inner_text("#toast")
            assert s.platform.production.settings["areas"][0]["shifts"][0]["to"] == "16:00"
            # removing an area takes two presses, no browser dialog
            await pg.reload()
            await pg.wait_for_selector("[data-area='maintenance-workshop']")
            rm = pg.locator("[data-area='maintenance-workshop'] button:has-text('Remove the area')")
            await rm.click()
            assert await pg.locator("[data-area='maintenance-workshop']").count() == 1
            await rm.click()
            await pg.click("#la-save")
            for _ in range(100):                                  # the save has reached the server
                if [a["area_id"] for a in s.platform.production.settings["areas"]] == ["utilities-control-room"]:
                    break
                await asyncio.sleep(0.1)
            assert [a["area_id"] for a in s.platform.production.settings["areas"]] == ["utilities-control-room"]
            await pg.screenshot(path="/tmp/logbook-areas.png", full_page=True)
            # Arabic
            await pg.evaluate("localStorage.setItem('opcare-lang', 'ar')")
            await pg.reload()
            await pg.wait_for_selector("[data-area]")
            assert "مناطق السجل" in await pg.inner_text("#view-admin h1")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
