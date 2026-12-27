"""The side menu: a tree of the platform's pages, grouped by job (left in English, right in Arabic).

Checks, in a browser: the menu sits on the start side in each language; the open page's group and its sub-pages show;
search filters the tree; groups and the narrow mode are remembered; a role sees only what it may open; on a phone it is
a drawer from the start side. Run from the repository root:  python -m pytest platform/tests/test_sidenav.py -q
"""
import asyncio

from test_alarms import Stack  # noqa: F401  (puts platform/ on sys.path)
from test_screens import browser_or_skip  # noqa: E402

VISIBLE_SUBS = """() => [...document.querySelectorAll('#sidenav .sn-link')].filter((a) => a.offsetParent).map((a) => a.getAttribute('href'))"""
VISIBLE_GROUPS = """() => [...document.querySelectorAll('#sidenav .sn-group')].filter((g) => g.offsetParent).map((g) => g.dataset.group)"""


def test_side_menu_tree_in_english_and_arabic():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1440, "height": 900})
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))

            # English, an admin on a sub-page: the menu is on the left, the module's sub-pages show, the sub-page is marked
            await pg.goto(f"{s.base}/?token=t-admin&lang=en#energy-bills")
            await pg.wait_for_selector("#tab-energy.active")
            await pg.wait_for_selector("#sidenav .sn-link.active[href='#energy-bills']")
            nav = await pg.locator("#sidenav").bounding_box()
            main = await pg.locator("#view-energy").bounding_box()
            assert nav["x"] < 5 and main["x"] >= nav["x"] + nav["width"] - 1, (nav, main)
            subs = await pg.evaluate(VISIBLE_SUBS)
            assert "#energy-tariffs" in subs and "#alarms-history" not in subs, subs      # only the open module's branch
            groups = await pg.evaluate(VISIBLE_GROUPS)
            assert groups == ["operate", "maintain", "energy", "analyse", "report", "configure", "business", "admin"], groups

            # the tree still navigates: a click on a module and on a sub-page
            await pg.click("#tab-alarms")
            await pg.wait_for_selector("#view-alarms:not([hidden])")
            await pg.click("#sidenav .sn-link[href='#alarms-rules']")
            await pg.wait_for_function("location.hash === '#alarms-rules'")

            # search: only matching pages and their groups stay; Enter opens the first one
            await pg.fill("#nav-search", "tariff")
            assert await pg.evaluate(VISIBLE_GROUPS) == ["energy"]
            assert await pg.evaluate(VISIBLE_SUBS) == ["#energy-tariffs"]
            await pg.fill("#nav-search", "zzz-nothing")
            assert await pg.is_visible("#nav-empty")
            await pg.fill("#nav-search", "templates")
            await pg.press("#nav-search", "Enter")
            await pg.wait_for_function("location.hash === '#templates'")
            assert await pg.input_value("#nav-search") == ""

            # a closed group and the narrow mode are remembered after a reload
            await pg.click("#sidenav .sn-group[data-group='business'] .sn-head")
            assert await pg.get_attribute("#sidenav .sn-group[data-group='business'] .sn-head", "aria-expanded") == "false"
            await pg.click("#nav-mini")
            await pg.reload()
            await pg.wait_for_selector("body.nav-mini")
            assert (await pg.locator("#sidenav").bounding_box())["width"] <= 70
            assert await pg.get_attribute("#sidenav .sn-group[data-group='business'] .sn-head", "aria-expanded") == "false"
            await pg.click("#sidenav .sn-group[data-group='operate'] .sn-head")     # an icon opens the menu on its group
            await pg.wait_for_function("!document.body.classList.contains('nav-mini')")
            assert await pg.is_visible("#tab-live")

            # Arabic: the same tree on the right, translated
            await pg.goto(f"{s.base}/?token=t-admin&lang=ar#energy")
            await pg.wait_for_selector("#tab-energy.active")
            await pg.wait_for_function("document.querySelector('#nav-search').placeholder === 'ابحث في القائمة'")
            nav = await pg.locator("#sidenav").bounding_box()
            assert abs(nav["x"] + nav["width"] - 1440) < 5, nav
            assert await pg.inner_text("#sidenav .sn-group[data-group='operate'] .sn-label") == "التشغيل"
            assert await pg.inner_text("#tab-energy") == "الطاقة"

            # an operator: no administration, no configuration branches they may not open
            op = await (await browser.new_context(viewport={"width": 1440, "height": 900})).new_page()
            await op.goto(f"{s.base}/?token=t-op&lang=en#assets")
            await op.wait_for_selector("#tab-assets.active")
            assert "admin" not in await op.evaluate(VISIBLE_GROUPS)
            assert "#packs" not in await op.evaluate(VISIBLE_SUBS) and "#templates" in await op.evaluate(VISIBLE_SUBS)

            # a phone: a drawer from the start side (left in English, right in Arabic), closed after a choice
            for lang, side in (("en", "left"), ("ar", "right")):
                ph = await (await browser.new_context(viewport={"width": 390, "height": 800})).new_page()
                await ph.goto(f"{s.base}/?token=t-admin&lang={lang}#live")
                await ph.wait_for_selector("#nav-toggle")
                box = await ph.locator("#sidenav").bounding_box()
                assert box["x"] + box["width"] <= 1 or box["x"] >= 389, (lang, box)     # off screen until opened
                await ph.click("#nav-toggle")
                await ph.wait_for_timeout(400)
                box = await ph.locator("#sidenav").bounding_box()
                assert (box["x"] < 2) if side == "left" else (abs(box["x"] + box["width"] - 390) < 2), (lang, box)
                await ph.click("#tab-alarms")
                await ph.wait_for_function("location.hash === '#alarms' && !document.body.classList.contains('nav-open')")
            assert errors == [], errors
            await browser.close()

    asyncio.run(run())
