"""Production tab in a browser (roadmap step 4.2).

In Arabic, with nothing left in English:
- the OEE page;
- the shift logbook.

In English:
- the uncoded stop at the end of the shift is given its reason from the stops table;
- a note is added to the logbook;
- the handover is signed.

Run from the repository root:  python -m pytest platform/tests/test_production_gui.py -q
"""
import asyncio
from datetime import timedelta

from test_production import Stack, scenario_setup  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_oee_page_and_logbook_in_arabic_reason_note_and_handover():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            day, stops = await scenario_setup(s)
            browser = await p.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1500, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#production")
            await pg.wait_for_selector("#pr-shifts tbody tr")
            assert await pg.inner_text("#tab-production") == "الإنتاج"
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the production page: {left}"
            await pg.screenshot(path="/tmp/production-ar.png", full_page=True)
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#production-log-line-1?date={day}&shift=Evening")
            await pg.wait_for_selector("#lb-carried [data-entry]")
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the logbook: {left}"
            await pg.screenshot(path="/tmp/logbook-ar.png", full_page=True)
            # English: the stop at 13:30 gets its reason
            await pg.goto(f"{s.base}/?token=t-op&lang=en#production")
            await pg.fill("#pr-from", str(day))
            await pg.dispatch_event("#pr-from", "change")
            row = pg.locator(f"#pr-stops tr[data-start='{stops[3][0]}']")
            await row.wait_for()
            await row.locator("select").select_option("material")
            await pg.wait_for_selector(f"#pr-stops tr[data-start='{stops[3][0]}']:not(.uncoded)")
            assert s.platform.production.codes[f"line-1|{stops[3][0]}"]["code"] == "material"
            # the morning shift's logbook: a note, then the handover
            await pg.goto(f"{s.base}/?token=t-op&lang=en#production-log-line-1?date={day}&shift=Morning")
            await pg.wait_for_selector("#lb-summary [data-fig='oee']")
            await pg.fill("#lb-text", "Label roll changed at 12:10.")
            await pg.click("#lb-add")
            await pg.wait_for_selector("#lb-entries [data-entry]:nth-child(2)")
            await pg.click("#lb-sign")
            await pg.wait_for_selector("#lb-signed")
            assert list(s.platform.production.signoffs.values())[0]["signed_by"] == "op.sara"
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
