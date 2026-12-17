"""Maintenance tab in a browser (roadmap step 4.1): the due list in Arabic with nothing left in English; in English a
service recorded as done from the due list, and a plan defined in the editor.
Run from the repository root:  python -m pytest platform/tests/test_maintenance_gui.py -q
"""
import asyncio

from test_maintenance import Stack, scenario_setup  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_due_list_in_arabic_done_today_and_the_plan_editor():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await scenario_setup(s)
            await s.call("POST", "/api/maintenance/check")
            browser = await p.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1500, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#maintenance")
            await pg.wait_for_selector("#mnt-due [data-plan='bearing-watch'][data-asset='p1']")
            assert await pg.inner_text("#tab-maintenance") == "الصيانة"
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the maintenance page: {left}"
            await pg.screenshot(path="/tmp/maintenance-ar.png", full_page=True)
            # English: the calendar inspection recorded as done today
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#maintenance")
            row = pg.locator("#mnt-due [data-plan='monthly-inspection'][data-asset='p2']")
            await row.wait_for()
            assert await row.locator("[data-status]").get_attribute("data-status") == "overdue"
            await row.locator("button").click()
            await pg.wait_for_selector("#mnt-due [data-plan='monthly-inspection']", state="detached")
            assert s.platform.maintenance.state["monthly-inspection|p2"]["done_by"] == "eng"
            # a plan from the editor
            await pg.click("#mnt-new")
            await pg.wait_for_selector("#mnt-form")
            await pg.fill("#mnt-id", "pump-grease")
            await pg.fill("#mnt-name", "Grease the bearings")
            await pg.fill("#mnt-template", "centrifugal-pump")
            await pg.fill("#mnt-task", "Grease the pump bearings")
            await pg.click("#mnt-save")
            await pg.wait_for_selector("#mnt-plans [data-plan='pump-grease']")
            assert s.platform.maintenance.plans["pump-grease"]["triggers"] == [{"kind": "run_hours", "role": "running", "every": 2000.0}]
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
