"""Energy performance page in a browser (roadmap step 3.2).

Arabic: indicators against the base period and a baseline's savings, with nothing left in English. English: a baseline
defined in the editor (energy, a degree-day variable with the balance point found by best fit), fitted, its savings and
the engineer's workbook downloaded; an indicator defined. Run from the repository root:
python -m pytest platform/tests/test_performance_gui.py -q
"""
import asyncio
from datetime import timedelta

from test_performance import DAYS, ECM_DAY, METERS, Stack, baseline_doc, history  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_performance_page_in_arabic_and_the_baseline_editor(tmp_path):
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            d0 = await history(s)
            for m in METERS:
                await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m)
            assert (await s.call("PUT", "/api/energy/baselines/pump", body=baseline_doc(d0)))[0] == 200
            enpi = {"enpi_id": "pump-kwh-m3", "name": "Pumping energy per m³", "name_ar": "طاقة الضخ لكل م³", "unit": "kWh/m³", "decimals": 3,
                    "numerator": [{"kind": "meter", "meter": "pump"}], "denominator": [{"kind": "counter", "tag": "pump.m3"}],
                    "base": {"from": str(d0), "to": str(d0 + timedelta(days=ECM_DAY))}, "target_pct": 5}
            assert (await s.call("PUT", "/api/energy/enpis/pump-kwh-m3", body=enpi))[0] == 200
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1500, "height": 1100}, accept_downloads=True)
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#energy-performance")
            await pg.wait_for_selector("#savings-figs")
            await pg.wait_for_selector("#enpi-table [data-enpi='pump-kwh-m3']")
            assert await pg.inner_text("#model-valid") == "صالح"
            left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
            assert left == set(), f"English left on the performance page: {left}"
            await pg.screenshot(path="/tmp/performance-ar.png", full_page=True)
            # English: the savings figure, then the workbook
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#energy-performance")
            await pg.wait_for_selector("#savings-figs")
            sv = (await s.call("GET", f"/api/energy/baselines/pump/savings?from={d0 + timedelta(days=ECM_DAY)}&to={d0 + timedelta(days=DAYS)}", token="t-view"))[1]
            shown = (await pg.inner_text("#savings-total")).replace(",", "")
            assert abs(float(shown) - sv["savings"]) < 1, (shown, sv["savings"])
            async with pg.expect_download() as dl:
                await pg.click("#savings-export")   # the file is in the Export menu
                await pg.click("#workbook")
            path = tmp_path / "wb.xlsx"
            await (await dl.value).save_as(path)
            assert path.read_bytes()[:2] == b"PK" and (await dl.value).suggested_filename.endswith(".xlsx")
            # a baseline from the editor: villas on cooling degree days, balance point by best fit
            await pg.click("#baseline-new")
            await pg.wait_for_selector("#baseline-form")
            await pg.fill("#bl-baseline_id", "villas")
            await pg.fill("#bl-name", "Villas on weather")
            await pg.fill("#bl-from", str(d0))
            await pg.fill("#bl-to", str(d0 + timedelta(days=DAYS)))
            await pg.locator("#baseline-form [data-src='0'] select[aria-label='Meter']").select_option("villas")
            await pg.click("#bl-add-var")
            var = pg.locator("[data-var='0']")
            await var.locator("input[aria-label='Variable name']").fill("CDD")
            await var.locator("input[aria-label='Tag']").fill("site.temp")
            await pg.click("#baseline-save")
            await pg.wait_for_selector("#baseline-pick [data-baseline='villas']")
            b = s.platform.performance.baselines["villas"]
            assert b["model"]["cdd_base"] == 22.0 and b["variables"][0]["source"] == {"kind": "cdd", "tag": "site.temp", "base": "auto"}
            await pg.click("#baseline-pick [data-baseline='villas']")
            await pg.wait_for_selector("#savings[data-baseline='villas']")
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
