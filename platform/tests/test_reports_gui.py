"""Reports page and technician app in a browser (roadmap step 2.4).

Reports: read a day's report in Arabic (nothing left in English), download its PDF, define a new report.
Technician app on a phone screen: sign in, the alarm of his rota in Arabic, a work order with a photo, closed; the
asset card found by search (the QR fallback); a meter reading typed with no signal, kept on the phone and sent when
the signal comes back. Run from the repository root:  python -m pytest platform/tests/test_reports_gui.py -q
"""
import asyncio

from test_reports import DAILY, Stack, setup  # noqa: F401  (puts platform/ on sys.path)
from test_screens import ALLOWED, COLLECT, browser_or_skip  # noqa: E402
from daq_platform.accounts import Accounts  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf"
       b"\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82")


def test_reports_page_in_arabic_downloads_and_the_editor(tmp_path):
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            d = await setup(s)
            await s.call("POST", "/api/reports", body=DAILY)
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1500, "height": 1000}, accept_downloads=True)
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng&lang=ar#reports")
            await pg.wait_for_selector("[data-report='daily'] .report-open")
            assert await pg.inner_text("#tab-reports") == "التقارير"
            await pg.click("[data-report='daily'] .report-open")
            await pg.wait_for_selector("#report-doc .report-sec")
            await pg.fill("#report-day", d["day"])
            await pg.click("#report-show")
            await pg.wait_for_selector("[data-tag='ps.meter.kwh'] .rfig-val")
            assert "طاقة المحطة" in await pg.inner_text("[data-sec='figures']")
            assert "مضخة P-1" in await pg.inner_text("[data-sec='table']") and "الإجمالي" in await pg.inner_text("[data-sec='table'] tfoot")
            left = {t for t in await pg.evaluate(COLLECT) if not ALLOWED.match(t)}
            assert left == set(), f"English left on the report page: {left}"
            await pg.screenshot(path="/tmp/report-ar.png", full_page=True)
            async with pg.expect_download() as dl:
                await pg.click("#report-export")   # the file is in the Export menu
                await pg.click("[data-file='pdf-ar']")
            path = tmp_path / "r.pdf"
            await (await dl.value).save_as(path)
            assert path.read_bytes()[:5] == b"%PDF-" and (await dl.value).suggested_filename.endswith(".pdf")
            # an engineer defines a report (in English)
            await pg.goto(f"{s.base}/?token=t-eng&lang=en#report-new")
            await pg.wait_for_selector("#report-form")
            await pg.fill("#rf-id", "tank-daily")
            await pg.fill("#rf-name", "Tank daily")
            await pg.fill("#rf-name-ar", "الخزان يوميًا")
            await pg.click("[data-add-figure='0']")
            row = pg.locator("[data-section='0'] tbody tr").first
            await row.locator("input[aria-label='Label']").fill("Lowest level")
            await row.locator("input[aria-label='Tag']").fill("ps.tank.level")
            await row.locator("select[aria-label='How']").select_option("min")
            await pg.click("#report-save")
            await pg.wait_for_selector("[data-tag='ps.tank.level']")
            st, r = await s.call("GET", "/api/reports/tank-daily", token="t-view")
            assert r["sections"][0]["items"][0] == {"label": "Lowest level", "label_ar": None, "tag": "ps.tank.level", "agg": "min", "unit": None, "decimals": None}
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())


def test_technician_app_on_a_phone():
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await setup(s)
            await Accounts(s.store).create_user("t", {"username": "sara", "name": "Sara Adel", "role": "operator", "password": "Field-Work-2026", "must_change_password": False})
            await s.call("POST", "/api/notify/people", body={"person_id": "sara", "name": "Sara Adel", "name_ar": "سارة عادل", "phone": "+201000000077", "username": "sara", "language": "ar"})
            await s.call("POST", "/api/notify/rotas", body={"rota_id": "maint", "name": "Maintenance", "mode": "rotation", "members": ["sara"], "start": "2026-12-06",
                                                            "handover": "08:00", "length_days": 7})
            await s.call("POST", "/api/notify/policies", body={"policy_id": "pumps", "name": "Pumps", "match": {"rules": ["pump-trip"]},
                                                                "steps": [{"after_min": 0, "targets": [{"rota": "maint"}], "channels": ["sms"]}]})
            await s.call("POST", "/api/alarm-rules", body={"rule_id": "pump-trip", "name": "Pump tripped", "name_ar": "توقف المضخة", "target": {"template": "centrifugal-pump", "role": "fault"},
                                                           "condition": {"type": "equals", "value": True}, "priority": "high"})
            await s.platform.alarms.rebuild()
            await s.send([("ps.p1.fault", True, 192)])
            await s.call("POST", "/api/rounds", body={"round_id": "plant", "name": "Plant", "name_ar": "المعدات", "site": "ps", "points": [
                {"tag_id": "ps.manual.genset-hours", "label": "Generator hours", "label_ar": "ساعات المولد", "unit": "h", "kind": "counter"}]})
            browser = await p.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ar-EG")
            pg = await ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/app/")
            await pg.wait_for_selector("#login")
            assert await pg.evaluate("document.documentElement.dir") == "rtl" and await pg.inner_text("#login-go") == "دخول"
            await pg.fill("#u", "sara")
            await pg.fill("#p", "Field-Work-2026")
            await pg.click("#login-go")
            card = pg.locator("[data-alarm='pump-trip|ps.p1.fault']")
            await card.wait_for()
            assert "مضخة P-1: توقف المضخة" in await card.inner_text() and await pg.inner_text("#badge") == "1"
            await pg.screenshot(path="/tmp/app-alarms.png")
            # a work order from the alarm; start; a photo; close it
            await card.locator("[data-new-wo]").click()
            await pg.wait_for_selector("#wo-start")
            assert "مضخة P-1: توقف المضخة" in await pg.inner_text("main")
            await pg.click("#wo-start")
            await pg.wait_for_function("document.querySelector('#wo-state') && document.querySelector('#wo-state').textContent === 'قيد التنفيذ'")
            await pg.set_input_files("#wo-photo", files=[{"name": "pump.png", "mimeType": "image/png", "buffer": PNG}])
            await pg.wait_for_selector("#wo-photos img")
            await pg.fill("#wo-result", "تم تغيير الكونتاكتور")
            await pg.click("#wo-done")
            await pg.wait_for_function("document.querySelector('#wo-state') && document.querySelector('#wo-state').textContent === 'منتهٍ'")
            st, lst = await s.call("GET", "/api/work-orders?state=done", token="t-view")
            assert lst["work_orders"][0]["asset_id"] == "p1" and lst["work_orders"][0]["assignee"] == "sara"
            # acknowledge from the list
            await pg.click("[data-tab='alarms']")
            await pg.locator("[data-ack='pump-trip|ps.p1.fault']").click()
            await pg.wait_for_function("!document.querySelector(\"[data-ack='pump-trip|ps.p1.fault']\")")
            al, _ = await s.alarms()
            assert al["pump-trip|ps.p1.fault"]["acked_by"] == "sara"
            # the asset card, found by search (what the QR sticker opens)
            await pg.click("[data-tab='scan']")
            await pg.fill("#asset-q", "P-1")
            await pg.click("#asset-search button[type='submit']")
            await pg.locator("[data-asset='p1']").click()
            await pg.wait_for_selector("[data-asset-card='p1']")
            assert "مضخة P-1" in await pg.inner_text("[data-asset-card='p1']") and "صالة الرفع" in await pg.inner_text("[data-asset-card='p1']")
            # a reading with no signal: kept, then sent
            await pg.goto(f"{s.base}/app/#round/plant")
            await pg.wait_for_selector("[data-reading='ps.manual.genset-hours']")
            await ctx.set_offline(True)
            await pg.fill("[data-reading='ps.manual.genset-hours']", "١٥٢٠")
            await pg.click("#round-send")
            await pg.wait_for_function("window.OpcareApp.outbox().length === 1")
            assert not await pg.is_hidden("#net")
            await ctx.set_offline(False)
            await pg.evaluate("window.dispatchEvent(new Event('online'))")
            await pg.wait_for_function("window.OpcareApp.outbox().length === 0", timeout=15000)
            for _ in range(50):
                st, v = await s.call("GET", "/api/values?tags=ps.manual.genset-hours", token="t-view")
                if v:
                    break
                await asyncio.sleep(0.1)
            assert v["ps.manual.genset-hours"]["v"] == 1520
            # English on the same phone
            await pg.click("#lang")
            await pg.wait_for_function("document.documentElement.dir === 'ltr'")
            assert await pg.inner_text("[data-tab='wo'] .tl") == "Work orders"
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
