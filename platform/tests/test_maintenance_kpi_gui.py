"""Gate 4 in a browser: the monthly maintenance scorecard in Arabic with nothing left in English, and a work order
opened from a breakdown on the Production tab, which then counts in the scorecard.

Run from the repository root:  python -m pytest platform/tests/test_maintenance_kpi_gui.py -q
"""
import asyncio
from datetime import timedelta

from test_maintenance_kpi import LINE, Stack, plant, shift  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_gate4_page_in_arabic_and_a_work_order_from_a_breakdown():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            day, stops = await shift(s)
            await plant(s)
            await s.call("PUT", "/api/production/lines/line-1", body={**LINE, "asset_id": "l1"})
            for i, code in ((0, "breakdown-mechanical"), (1, "break"), (3, "breakdown-electrical")):
                await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": stops[i][0], "code": code})
            await s.call("POST", "/api/production/lines/line-1/stops/work-order", token="t-op", body={"start_ms": stops[0][0]})
            browser = await p.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1500, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#maintenance-gate")
            await pg.wait_for_selector("#g4-checks tr[data-check='report_accepted']")
            await pg.fill("#g4-asset", "pl")
            await pg.dispatch_event("#g4-asset", "change")
            await pg.wait_for_selector("#g4-missing")
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the Gate 4 page: {left}"
            await pg.screenshot(path="/tmp/gate4-ar.png", full_page=True)
            # English: the 13:30 breakdown gets its work order from the stops table
            await pg.goto(f"{s.base}/?token=t-op&lang=en#production")
            await pg.fill("#pr-from", str(day))
            await pg.dispatch_event("#pr-from", "change")
            btn = pg.locator(f"#pr-stops tr[data-start='{stops[3][0]}'] [data-open-wo]")
            await btn.click()
            await pg.wait_for_selector(f"#pr-stops tr[data-start='{stops[3][0]}'] [data-wo]")
            assert await pg.locator(f"#pr-stops tr[data-start='{stops[1][0]}'] [data-open-wo]").count() == 0      # a break needs no work order
            await pg.goto(f"{s.base}/?token=t-op&lang=en#maintenance-gate")
            await pg.fill("#g4-asset", "pl")
            await pg.dispatch_event("#g4-asset", "change")
            await pg.wait_for_selector("#g4-checks tr[data-check='breakdown_coverage'].ok")
            assert await pg.locator("#g4-missing").count() == 0 and await pg.inner_text("[data-fig='breakdowns']") == "2"
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
