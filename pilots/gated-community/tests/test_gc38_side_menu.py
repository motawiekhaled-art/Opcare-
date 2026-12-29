"""GC.38 — the side menu on the compound: an operator finds pages through the tree, in Arabic, on a desk and on a phone.

The menu is a tree grouped by job, on the right in Arabic (left in English). On the twin, a compound operator:
1. signs in in Arabic and sees the menu on the right, without the groups an operator may not open (Administration);
2. finds Maintenance by typing in the menu's search, opens it with Enter, then its Failure risk sub-page;
3. on a phone, opens the menu from the right, picks Alarms, and the drawer closes on the alarm list;
4. before signing in and after signing out, the sign-in screen shows no menu (desk and phone).
Screenshots: pilots/gated-community/out/menu/ (not committed).

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

PASSWORD = "Opcare-test-2026"
OUT = HERE / "out" / "menu"
GROUPS = """() => [...document.querySelectorAll('#sidenav .sn-group')].filter((g) => g.offsetParent).map((g) => g.dataset.group)"""


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(cameras=False, chargers=False, history_days=1).start())
    loop.run_until_complete(p.accounts.create_user("moderator", {"username": "operator1", "name": "Operator 1", "role": "operator",
                                                                 "password": PASSWORD, "must_change_password": False}))
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def test_operator_finds_pages_through_the_side_menu(gc):
    p, loop = gc
    pw = pytest.importorskip("playwright.async_api")
    OUT.mkdir(parents=True, exist_ok=True)

    async def no_menu(pg):
        await pg.wait_for_selector("#login-user", state="visible")
        assert not await pg.is_visible("#sidenav") and not await pg.is_visible("#nav-toggle")

    async def sign_in(pg):
        await pg.goto(p.base + "/?lang=ar")
        await no_menu(pg)
        await pg.fill("#login-user", "operator1")
        await pg.fill("#login-pass", PASSWORD)
        await pg.click("#login-btn")
        await pg.wait_for_selector("#user:has-text('Operator 1')")

    async def go():
        async with pw.async_playwright() as play:
            browser = await play.chromium.launch()
            pg = await (await browser.new_context(viewport={"width": 1600, "height": 1000})).new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))

            # 1 Arabic: the menu on the right, an operator's groups only
            await sign_in(pg)
            box = await pg.locator("#sidenav").bounding_box()
            assert abs(box["x"] + box["width"] - 1600) < 5, box
            groups = await pg.evaluate(GROUPS)
            assert "operate" in groups and "maintain" in groups and "admin" not in groups, groups
            assert await pg.inner_text("#sidenav .sn-group[data-group='operate'] .sn-label") == "التشغيل"

            # 2 search the menu, Enter, then a sub-page of the open module
            await pg.fill("#nav-search", "الصيانة")
            await pg.press("#nav-search", "Enter")
            await pg.wait_for_function("location.hash === '#maintenance'")
            await pg.wait_for_selector("#view-maintenance:not([hidden])")
            await pg.click("#sidenav .sn-link[href='#maintenance-risk']")
            await pg.wait_for_function("location.hash === '#maintenance-risk'")
            await pg.wait_for_selector("#sidenav .sn-link.active[href='#maintenance-risk']")
            await pg.screenshot(path=str(OUT / "desk-ar.png"))

            # 3 a phone: the drawer comes from the right, closes after a choice
            ph = await (await browser.new_context(viewport={"width": 390, "height": 844})).new_page()
            ph.on("pageerror", lambda e: errors.append(str(e)))
            await sign_in(ph)
            await ph.click("#nav-toggle")
            await ph.wait_for_function("document.body.classList.contains('nav-open')")
            await ph.wait_for_timeout(300)
            box = await ph.locator("#sidenav").bounding_box()
            assert abs(box["x"] + box["width"] - 390) < 2, box
            await ph.screenshot(path=str(OUT / "phone-ar.png"))
            await ph.click("#tab-alarms")
            await ph.wait_for_function("location.hash === '#alarms' && !document.body.classList.contains('nav-open')")
            await ph.wait_for_selector("#view-alarms:not([hidden])")

            # 4 signing out: the sign-in screen again, without the menu; signing back in brings it back
            await pg.click("#signout")
            await no_menu(pg)
            await pg.screenshot(path=str(OUT / "signed-out.png"))
            await pg.fill("#login-user", "operator1")
            await pg.fill("#login-pass", PASSWORD)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#sidenav", state="visible")
            assert errors == [], errors
            await browser.close()

    loop.run_until_complete(go())
