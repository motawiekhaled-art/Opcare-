"""The residents' app on a phone (roadmap step 9.2), in a browser: Arabic first, sign in with a phone code, the villa's
page, a service request, a visitor pass with its QR, the notices, English with one tap; and the guard checks the pass
in the technician app.

Run from the repository root:  python -m pytest platform/tests/test_residents_gui.py -q
"""
import asyncio

from test_screens import browser_or_skip  # noqa: E402  (puts platform/ on sys.path)
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


def test_residents_app_on_a_phone():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            rs = s.platform.residents
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            villa = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")[0]
            st, res = await s.call("POST", "/api/residents", "t-admin", {"villa": villa, "name": "Mona Adel", "phone": "+201001112233"})
            assert st == 201, res
            await s.call("POST", "/api/resident-notices", "t-admin", {"site": "c1", "title": "Water cut on Friday", "title_ar": "انقطاع المياه الجمعة", "text": "9 to 12"})
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ar-EG")
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/resident/")
            await pg.wait_for_selector("#r-phone")
            assert await pg.evaluate("document.documentElement.dir") == "rtl"
            await pg.fill("#r-phone input[name=phone]", "+201001112233")
            await pg.click("#r-phone button[type=submit]")
            await pg.wait_for_selector("#r-code:not([hidden])")
            await pg.fill("#r-code input[name=code]", rs.last_code)
            await pg.click("#r-verify")
            await pg.wait_for_selector("#tabs:not([hidden])")
            await pg.wait_for_selector("#r-pw")
            assert "Villa A-001" in await pg.inner_text("#title")
            # a service request
            await pg.click("a[data-tab=requests]")
            await pg.wait_for_selector("#r-new-request")
            await pg.fill("#r-new-request input[name=title]", "ضوء الحديقة لا يعمل")
            await pg.click("#r-new-request button[type=submit]")
            try:
                await pg.wait_for_selector("[data-wo]", timeout=8000)
            except Exception:
                raise AssertionError((await pg.inner_text("#toast"), errors, (await pg.inner_text("#view"))[:300]))
            assert "مُرسل" in await pg.inner_text("[data-wo]")
            # a visitor pass with its QR
            await pg.click("a[data-tab=passes]")
            await pg.wait_for_selector("#r-new-pass")
            await pg.fill("#r-new-pass input[name=visitor]", "Ahmed Fathy")
            await pg.click("#r-new-pass button[type=submit]")
            await pg.wait_for_selector("[data-pass] img.qr")
            code = (await pg.inner_text("[data-pass] .code")).strip()
            assert len(code) == 14
            await pg.screenshot(path="/tmp/resident-pass.png")
            # the notices; English with one tap
            await pg.click("a[data-tab=notices]")
            await pg.wait_for_selector("[data-notice]")
            assert "انقطاع المياه الجمعة" in await pg.inner_text("[data-notice]")
            await pg.click("#lang")
            await pg.wait_for_selector("[data-notice]")
            assert "Water cut on Friday" in await pg.inner_text("[data-notice]") and await pg.evaluate("document.documentElement.dir") == "ltr"
            # the guard checks the pass in the technician app
            st, g = await s.call("POST", "/api/gate/passes/check", "t-op", {"code": code, "use": False})
            assert g["valid"] and g["visitor"] == "Ahmed Fathy"
            assert not errors, errors
            await browser.close()
    asyncio.run(run())
