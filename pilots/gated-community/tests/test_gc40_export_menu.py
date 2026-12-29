"""GC.40 — one Export button for every report: download, print, share, copy the link; and "?" opens the manual.

Each report used to carry a row of buttons (PDF · English, PDF · عربي, Excel · English, …). Now one Export button opens
a menu. On the twin, the compound's administrator:
1. opens a report from Reports: one Export button; its menu lists PDF and Excel in English and Arabic, Print and Copy
   link (Share where the device can share files); the keyboard moves through it and Esc closes it;
2. downloads the Arabic PDF and the English Excel from it: real files (%PDF, a workbook);
3. on the board's page, the board pack in both languages comes from the same kind of menu;
4. in Arabic the menu speaks Arabic;
5. the "?" button opens the manual's chapter for the page.
Screenshots: pilots/gated-community/out/export/ (not committed).

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for _p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(_p))

import pytest  # noqa: E402

OUT = HERE / "out" / "export"
VIEW = "main:not([hidden])"
ITEMS = "(id) => [...document.querySelectorAll('#' + id + '-menu .share-item')].map((b) => b.textContent.trim())"


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    from test_config_screens import http
    p = loop.run_until_complete(Pilot(cameras=False, chargers=False, history_days=1).start())
    call = lambda *a: loop.run_until_complete(asyncio.to_thread(http, *a))   # noqa: E731  (the twin serves on this loop)
    tok = call("POST", p.base + "/api/login", None, {"username": "admin", "password": p.admin_password})[1]["token"]
    st, r = call("POST", p.base + "/api/reports", tok, {"report_id": "monthly-maintenance", "name": "Monthly maintenance report",
        "name_ar": "تقرير الصيانة الشهري", "period": "month", "send_at": "08:00",
        "sections": [{"type": "maintenance", "asset": "gc", "title": "Maintenance", "title_ar": "الصيانة"}],
        "delivery": {"people": [], "channels": ["email"], "formats": ["pdf"]}})
    assert st in (200, 201), r
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def test_reports_export_from_one_menu(gc):
    p, loop = gc
    pw = pytest.importorskip("playwright.async_api")
    OUT.mkdir(parents=True, exist_ok=True)

    async def sign_in(pg, lang):
        await pg.goto(f"{p.base}/?lang={lang}")
        await pg.wait_for_selector("#login-user:visible, #user:has-text('admin')")
        if await pg.is_visible("#login-user"):
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", p.admin_password)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#sidenav a[href='#reports']")

    async def download(pg, menu, item):
        await pg.click(f"#{menu}")
        async with pg.expect_download() as d:
            await pg.click(f"#{menu}-menu {item}")
        dl = await d.value
        return pathlib.Path(await dl.path()).read_bytes()

    async def go():
        async with pw.async_playwright() as play:
            browser = await play.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}, accept_downloads=True)
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await sign_in(pg, "en")

            # 1 a report: one Export button and its menu
            href = "#report-monthly-maintenance"
            await pg.evaluate(f"location.hash = '{href}'")
            await pg.wait_for_selector("#report-export")
            assert await pg.evaluate("document.querySelectorAll('.report-files > button').length") == 0   # no loose file buttons
            crumb = await pg.evaluate(f"""() => {{ const a = document.querySelector('{VIEW} .page-head a.small').getBoundingClientRect();
                const t = document.querySelector('{VIEW} .page-head h1').getBoundingClientRect(); return a.bottom <= t.top + 2; }}""")
            assert crumb, "the breadcrumb sits above the title, not beside it"
            await pg.click("#report-export")
            assert await pg.get_attribute("#report-export", "aria-expanded") == "true"
            items = await pg.evaluate(ITEMS, "report-export")
            assert items[:4] == ["PDF · English", "PDF · عربي", "Excel · English", "Excel · عربي"], items
            assert "Print" in items and "Copy link" in items, items
            await pg.screenshot(path=str(OUT / "report-menu.png"))
            assert await pg.evaluate("document.activeElement.textContent.trim()") == "PDF · English"
            await pg.keyboard.press("ArrowDown")
            assert await pg.evaluate("document.activeElement.textContent.trim()") == "PDF · عربي"
            await pg.keyboard.press("Escape")
            assert await pg.get_attribute("#report-export", "aria-expanded") == "false"
            assert await pg.evaluate("document.activeElement.id") == "report-export"

            # 2 real files from it
            assert (await download(pg, "report-export", "[data-file='pdf-ar']")).startswith(b"%PDF")
            assert (await download(pg, "report-export", "[data-file='xlsx-en']")).startswith(b"PK")

            # 3 the board pack from the board's own Export menu
            await pg.evaluate("location.hash = '#board'")
            await pg.wait_for_selector("#board-export")
            assert (await pg.evaluate(ITEMS, "board-export"))[:2] == ["PDF · English", "PDF · عربي"]
            for lang in ("en", "ar"):
                assert (await download(pg, "board-export", f"#board-pack-{lang}")).startswith(b"%PDF")

            # 4 in Arabic
            await sign_in(pg, "ar")
            await pg.evaluate(f"location.hash = '{href}'")
            await pg.wait_for_selector("#report-export")
            assert "تصدير" in await pg.inner_text("#report-export")
            await pg.click("#report-export")
            items = await pg.evaluate(ITEMS, "report-export")
            assert "طباعة" in items and "نسخ الرابط" in items, items
            await pg.screenshot(path=str(OUT / "report-menu-ar.png"))
            await pg.keyboard.press("Escape")

            # 5 "?" opens the manual for the page
            await pg.evaluate("location.hash = '#alarms'")
            await pg.wait_for_selector(f"{VIEW} .page-head")
            await pg.click("#help-btn")
            await pg.wait_for_selector("#doc-body h1")
            assert (await pg.evaluate("location.hash")).startswith("#docs/operator/ar/03-alarms")
            assert not errors, errors
            await browser.close()

    loop.run_until_complete(go())
