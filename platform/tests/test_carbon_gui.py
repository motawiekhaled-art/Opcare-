"""Carbon and ESG page in a browser (roadmap step 3.3).

Arabic: the totals by scope, the sources and an audit trail, with nothing left in English. English: a fuel receipt
typed in moves Scope 1 by the hand-worked amount; a new version of a factor; the GHG worksheet downloaded.
Run from the repository root:  python -m pytest platform/tests/test_carbon_gui.py -q
"""
import asyncio

from test_carbon import Stack, kg_diesel_stationary, setup  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_carbon_page_in_arabic_entry_factor_and_worksheet(tmp_path):
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            f, t = await setup(s)
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1500, "height": 1100}, accept_downloads=True)
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#energy-carbon")
            await pg.wait_for_selector("#co2-period")
            await pg.fill("#co2-from", str(f))
            await pg.fill("#co2-to", str(t))
            await pg.click("#co2-period button[type=submit]")
            await pg.wait_for_selector("#co2-sources [data-source='genset']")
            await pg.click("[data-audit='genset']")
            await pg.wait_for_selector("#audit-genset")
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the carbon page: {left}"
            await pg.screenshot(path="/tmp/carbon-ar.png", full_page=True)
            # English: a receipt for 40 L of diesel
            await pg.goto(f"{s.base}/?token=t-op&lang=en#energy-carbon")
            await pg.wait_for_selector("#co2-entry")
            await pg.fill("#co2-from", str(f))
            await pg.fill("#co2-to", str(t))
            old_form = await pg.query_selector("#co2-entry")
            await pg.click("#co2-period button[type=submit]")
            await pg.wait_for_function("(el) => !el.isConnected", arg=old_form)   # redrawn for the chosen period
            before_api = (await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}", token="t-view"))[1]["totals"]["scope1"]
            shows = "v => { const e = document.querySelector('#co2-s1'); return e && Math.abs(parseFloat(e.textContent.replace(/,/g, '')) - v) < 0.051; }"
            await pg.wait_for_function(shows, arg=before_api)          # the chosen period loaded, not the default one still on screen
            await pg.select_option("#co2-entry-source", "genset")
            await pg.fill("#co2-entry-date", str(f))
            await pg.fill("#co2-entry-qty", "40")
            await pg.fill("#co2-entry-doc", "INV-2000")
            await pg.click("#co2-entry-save")
            for _ in range(100):                                        # the receipt is saved …
                inv = (await s.call("GET", f"/api/energy/carbon/inventory?from={f}&to={t}", token="t-view"))[1]
                if inv["totals"]["scope1"] != before_api:
                    break
                await asyncio.sleep(0.1)
            assert abs(inv["totals"]["scope1"] - before_api - 40 * kg_diesel_stationary() / 1000) < 1e-6
            await pg.wait_for_function(shows, arg=inv["totals"]["scope1"])   # … and the page shows the new total
            after = float((await pg.inner_text("#co2-s1")).replace(",", ""))
            assert abs(after - round(inv["totals"]["scope1"], 1)) < 1e-9, (after, inv["totals"]["scope1"])        # the page shows it
            # an engineer adds a version of the grid factor and downloads the worksheet
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#energy-carbon")
            await pg.wait_for_selector("[data-factor='grid-eg@2025-01-01'] button")
            await pg.click("[data-factor='grid-eg@2025-01-01'] button")
            await pg.wait_for_selector("#factor-form")
            await pg.fill("#factor-valid_from", "2026-12-01")
            await pg.fill("#factor-co2e", "0.42")
            await pg.fill("#factor-source", "Test update")
            await pg.click("#factor-save")
            await pg.wait_for_selector("[data-factor='grid-eg@2026-12-01']")
            assert s.platform.carbon.factor_at("grid-eg", __import__("datetime").date(2026, 12, 2))["co2e"] == 0.42
            await pg.fill("#co2-from", str(f))
            await pg.fill("#co2-to", str(t))
            await pg.click("#co2-period button[type=submit]")
            await pg.wait_for_selector("#co2-export")
            async with pg.expect_download() as dl:
                await pg.click("#co2-export")   # the file is in the Export menu
                await pg.click("#co2-worksheet")
            path = tmp_path / "ghg.xlsx"
            await (await dl.value).save_as(path)
            assert path.read_bytes()[:2] == b"PK"
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
