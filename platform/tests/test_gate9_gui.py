"""Gate 9's page in a browser: Reports → Phase 9 done, the criteria, the report downloads in English and Arabic, the
sign button waiting for every criterion. Run from the repository root:  python -m pytest platform/tests/test_gate9_gui.py -q
"""
import asyncio

import pytest

from test_tenancy import PW, Stack  # noqa: F401  (also puts platform/ on sys.path)


def test_gate9_page_in_a_browser(tmp_path):
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            errors = []
            ctx = await browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            pg = await ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(s.base + "/")
            await pg.wait_for_selector("#login-form", state="visible")
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#login", state="hidden")
            await pg.goto(s.base + "/#reports")
            await pg.click("#phase9-gate-card")
            await pg.wait_for_selector("#gate9-criteria")
            rows = await pg.locator("#gate9-criteria tr").count()
            assert rows == 6
            assert await pg.inner_text("#gate9-status") == "Not yet"
            assert await pg.is_disabled("#g9-sign-btn")
            assert "not recorded yet" in await pg.inner_text("[data-criterion=load]")
            for lang in ("en", "ar"):
                async with pg.expect_download() as dl:
                    await pg.click("#g9-export")   # the file is in the Export menu
                    await pg.click(f"#g9-pdf-{lang}")
                path = tmp_path / f"g9-{lang}.pdf"
                await (await dl.value).save_as(path)
                assert path.read_bytes()[:4] == b"%PDF"
            await pg.screenshot(path="/tmp/gate9-page.png", full_page=True)
            await pg.evaluate("localStorage.setItem('opcare-lang', 'ar')")
            await pg.reload()
            await pg.wait_for_selector("#gate9-criteria")
            assert "اكتمال المرحلة 9" in await pg.inner_text("#view-reports h1")
            assert "خدمة السكان" in await pg.inner_text("[data-criterion=residents]")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
