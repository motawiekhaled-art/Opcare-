"""Energy page in a browser (roadmap step 3.1).

Arabic: the month table, the bills with their check, the meters and the tariffs, with nothing left in English. English:
a bill typed in from the paper bill and checked, a preset copied into a site tariff and tried, a virtual meter made of
two lines. Run from the repository root:  python -m pytest platform/tests/test_energy_gui.py -q
"""
import asyncio
from datetime import timedelta

from test_energy import METERS, NET, PRESETS, Stack, history  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402


def test_energy_page_in_arabic_bills_tariffs_and_meters():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            d0 = await history(s)
            for t in PRESETS[:2] + PRESETS[4:5] + [NET]:
                await s.call("PUT", f"/api/energy/tariffs/{t['tariff_id']}", body=t)
            for m in METERS:
                assert (await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", body=m))[0] == 200
            f, t = d0 + timedelta(days=1), d0 + timedelta(days=6)
            assert (await s.call("POST", "/api/energy/bills", token="t-op", body={"meter_id": "inlet", "from": str(f), "to": str(t), "quantity": 600 * 1.004}))[0] == 201
            browser = await p.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1500, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            # Arabic: every page of the tab
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#energy")
            await pg.wait_for_selector("#energy-months [data-meter='main']")
            assert await pg.inner_text("#tab-energy") == "الطاقة"
            await pg.click("[data-util='water']")
            await pg.wait_for_selector("#energy-months [data-meter='nrw']")
            await pg.wait_for_selector("#energy-chart")
            for hash_, sel in (("#energy", "#energy-months"), ("#energy-bills", "#bill-table [data-bill]"), ("#energy-meters", "#meter-table"), ("#energy-tariffs", "#preset-list")):
                await pg.goto(f"{s.base}/?token=t-eng&lang=ar{hash_}")
                await pg.wait_for_selector(sel)
                left = {x for x in await pg.evaluate(COLLECT) if not ALLOWED.match(x)}
                assert left == set(), f"English left on {hash_}: {left}"
                await pg.screenshot(path=f"/tmp/energy-ar-{hash_[1:]}.png", full_page=True)
            # English: type in a bill for the main meter (with export), 1 % above the meter: it agrees
            await pg.goto(f"{s.base}/?token=t-op&lang=en#energy-bills")
            await pg.wait_for_selector("#bill-form")
            assert await pg.inner_text("[data-bill] [data-status]") == "Within tolerance"
            await pg.select_option("#bill-meter", "main")
            await pg.wait_for_selector("#bill-export")
            await pg.fill("#bill-from", str(f))
            await pg.fill("#bill-to", str(t))
            await pg.fill("#bill-quantity", str(1200 * 1.01))
            await pg.fill("#bill-export", "40")
            await pg.click("#bill-save")
            await pg.wait_for_selector(f"[data-bill='main.{f}']")
            row = pg.locator(f"[data-bill='main.{f}']")
            assert await row.locator("[data-status]").get_attribute("data-status") == "pass"
            assert "1,200" in await row.inner_text()
            assert await pg.inner_text("#energy-status") == "All within tolerance"
            # a preset copied into a site tariff, a block added, tried
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#energy-tariffs")
            await pg.wait_for_selector("[data-tariff='eg-gas-res'] button")
            await pg.click("#preset-list [data-tariff='eg-gas-res'] button")
            await pg.wait_for_selector("#tariff-form")
            await pg.fill("#tariff-name", "Town Gas, our bill")
            await pg.fill("#try-q", "45")
            await pg.click("#tariff-try button[type=submit]")
            await pg.wait_for_selector("#tariff-try-out .cost-lines")
            assert "146.25" in await pg.inner_text("#tariff-try-out")              # 45 m³, all at 3.25
            await pg.click("#tariff-save")
            await pg.wait_for_selector("#tariff-list [data-tariff='eg-gas-res-site']")
            # a virtual meter made of two lines
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#energy-meter-")
            try:
                await pg.wait_for_selector("#meter-form", timeout=5000)
            except Exception:
                await pg.screenshot(path="/tmp/energy-meter-fail.png")
                raise AssertionError(f"{errors} {await pg.inner_text('#toast')} {pg.url}")
            await pg.fill("#meter-meter_id", "inlet-check")
            await pg.fill("#meter-name", "Inlet less villas")
            await pg.select_option("#meter-utility", "water")
            await pg.select_option("#meter-kind", "virtual")
            await pg.wait_for_selector("#meter-terms")
            await pg.locator("#meter-terms select").first.select_option("inlet")
            await pg.click("#meter-terms button:has-text('Add a line')")
            await pg.locator("#meter-terms input[aria-label='Tag pattern']").last.fill("w.v*")
            await pg.locator("#meter-terms input[aria-label='Factor']").last.fill("-1")
            await pg.click("#meter-save")
            await pg.wait_for_selector("#meter-table [data-meter='inlet-check']")
            assert s.platform.energy.meters["inlet-check"]["terms"] == [{"meter": "inlet", "factor": 1.0}, {"tags": "w.v*", "factor": -1.0}]
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())


def test_hosted_demo_energy(tmp_path):
    """The hosted demo (no server): the Energy tab with illustrative months, and the presets."""
    import importlib.util
    from test_alarms import ROOT
    pw = browser_or_skip()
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
            await pg.click("#tab-energy")
            await pg.wait_for_selector("#energy-months [data-meter='losses']")
            await pg.wait_for_selector("#energy-chart")
            await pg.click("a.chip-tab[href='#energy-tariffs']")
            await pg.wait_for_selector("#preset-list [data-tariff='eg-res-2026-08']")
            assert await pg.locator("#preset-list [data-tariff]").count() >= 6
            await pg.click("a.chip-tab[href='#energy-performance']")
            await pg.wait_for_selector("#perf-period")
            await pg.click("a.chip-tab[href='#energy-carbon']")
            await pg.wait_for_selector("#co2-period")
            await pg.click("#tab-maintenance")
            await pg.wait_for_selector("#mnt-counts")
            assert errors == [], errors
            await browser.close()
    asyncio.run(run())
