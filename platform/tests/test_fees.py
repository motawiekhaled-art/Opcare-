"""Recurring charges, reminders and the collections report: the monthly service charge issued by itself once a
month; reminders 3 days before, on the day and 7 days after the due date (push, and SMS if the compound wants it), each
once; collections per month, by kind, by age past due, the villas that owe, and the Excel workbook.

Run from the repository root:  python -m pytest platform/tests/test_fees.py -q
"""
import asyncio
import io
import os
import pathlib
import sys
import zipfile
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

from test_industry_packs import Stack  # noqa: E402
from fake_providers import Providers  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


def test_recurring_reminders_and_collections():
    async def run():
        prov = Providers()
        os.environ["OPCARE_SECRET_GW_TOKEN"] = "gateway-key"
        try:
            async with Stack() as s:
                fees, pay = s.platform.fees, s.platform.payments
                tz = s.platform.performance.tz
                st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
                villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
                await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "Mona Adel", "phone": "+201001112233", "language": "ar"})
                pushes = []

                async def fake_push(rid, title, body, url, tag):
                    pushes.append((rid, title, body, tag))
                    return 1
                s.platform.residents._push = fake_push
                day = lambda y, m, d, h=10: int(datetime(y, m, d, h, tzinfo=tz).timestamp() * 1000)      # noqa: E731

                # a monthly service charge on the 5th, due 10 days later
                assert (await s.call("POST", "/api/residents/recurring", "t-eng", {"site": "c1", "title": "x"}))[0] == 403
                st, r = await s.call("POST", "/api/residents/recurring", "t-admin", {"site": "c1", "title": "Service charge", "amount": "1500", "day": 29})
                assert st == 400 and "day" in r["error"]["message"]
                st, r = await s.call("POST", "/api/residents/recurring", "t-admin", {"site": "c1", "title": "Service charge", "amount": "1500", "villas": ["nope"]})
                assert st == 400 and "nope" in r["error"]["message"]
                st, rc = await s.call("POST", "/api/residents/recurring", "t-admin", {"site": "c1", "title": "Service charge", "title_ar": "رسوم الخدمة",
                                                                                    "amount": "1500", "day": 5, "due_days": 10})
                assert st == 201 and rc["villas"] == "all" and rc["active"], rc
                st, gate = await s.call("POST", "/api/residents/recurring", "t-admin", {"site": "c1", "title": "Gate card", "amount": "50", "day": 1,
                                                                                      "villas": villas[:1], "active": False})
                fees.clock = pay.clock = lambda: day(2027, 3, 4)
                assert await fees.issue_due(pay.villas_of_site) == 0                 # not the 5th yet; the gate card is paused
                fees.clock = pay.clock = lambda: day(2027, 3, 6)
                assert await fees.issue_due(pay.villas_of_site) == 4
                assert await fees.issue_due(pay.villas_of_site) == 0                 # once a month
                march = await pay.charges("c1")
                assert len(march) == 4 and all(c["kind"] == "recurring" and c["title"] == "Service charge, March 2027" and c["due"] == "2027-03-16" for c in march)
                assert march[0]["title_ar"] == "رسوم الخدمة، مارس 2027"
                assert sum(1 for p in pushes if p[3].startswith("charge-")) == 1   # Mona heard of her new charge
                st, r = await s.call("PUT", f"/api/residents/recurring/{gate['recurring_id']}", "t-admin", {"active": True})
                assert r["active"]
                fees.clock = pay.clock = lambda: day(2027, 4, 5)
                assert await fees.issue_due(pay.villas_of_site) == 5                 # April: 4 service charges + 1 gate card

                # reminders: 3 days before, on the day, 7 days after; each once; SMS when asked for
                await s.call("PUT", "/api/notify/channels/sms", "t-admin", {"provider": "http", "url": prov.base + "/gateway", "token_ref": "gw-token",
                                                                           "headers": {"Authorization": "Bearer {secret}"}, "body": {"to": "{to}", "text": "{text}"}})
                st, r = await s.call("PUT", "/api/residents/fees-settings/c1", "t-admin", {"reminders": True, "sms": True})
                assert r == {"site": "c1", "reminders": True, "sms": True}
                pushes.clear()
                fees.clock = lambda: day(2027, 3, 13)                                 # March charges due on the 16th
                assert await fees.remind() == 1                                        # one resident: Mona
                assert pushes[-1][1] == "تذكير: تستحق خلال 3 أيام" and "1500.00 ج.م" in pushes[-1][2]
                sms = (await asyncio.to_thread(prov.wait, "gateway", 1, None, 20))[0]
                assert sms["to"] == "+201001112233" and "تذكير" in sms["body"]
                assert await fees.remind() == 0
                fees.clock = lambda: day(2027, 3, 24)                                 # 8 days late: straight to "overdue", the day's reminder is skipped
                assert await fees.remind() == 1 and pushes[-1][1] == "متأخرة: يرجى الدفع"
                assert await fees.remind() == 0
                mona_march = next(c for c in march if c["villa"] == villas[0])
                assert (await pay.get(mona_march["charge_id"]))["reminded"] == ["before", "due", "overdue"]

                # collections: two paid, one by Fawry; the rest owed, aged
                c2 = next(c for c in march if c["villa"] == villas[1])
                await s.call("PATCH", f"/api/residents/charges/{c2['charge_id']}", "t-admin", {"action": "paid", "note": "Cash, receipt 12"})
                c3 = await pay.get(next(c for c in march if c["villa"] == villas[2])["charge_id"])
                c3.update(state="paid", paid_via="fawry", paid_ref="970177", paid_at=day(2027, 3, 10))
                await s.store.run(s.store.save_record, "resident_charge", c3["charge_id"], c3["villa"], c3)
                fees.clock = lambda: day(2027, 5, 20)
                st, rep = await s.call("GET", "/api/residents/collections?site=c1&from=2027-03&to=2027-04", "t-admin")
                assert st == 200, rep
                assert rep["issued"] == "12050.00" and rep["paid"] == "3000.00" and rep["rate"] == 24.9, rep
                assert [m["month"] for m in rep["months"]] == ["2027-03", "2027-04"] and rep["months"][0]["rate"] == 50.0
                assert rep["months"][1]["recurring"] == "6050.00" and rep["paid_via"] == {"fawry": "1500.00", "office": "1500.00"}
                assert rep["aging"]["61-90"] == "3000.00" and rep["aging"]["31-60"] == "6000.00" and rep["aging"]["1-30"] == "50.00" and rep["outstanding_total"] == "9050.00"
                assert rep["owing"][0]["villa"] == villas[0] and rep["owing"][0]["amount"] == "3050.00" and rep["owing"][0]["charges"] == 3
                assert (await s.call("GET", "/api/residents/collections?site=c1", "t-eng"))[0] == 403
                st, h, body = await asyncio.to_thread(raw_get, f"{s.base}/api/residents/collections/xlsx?site=c1&from=2027-03&to=2027-04")
                assert st == 200 and "spreadsheetml" in {k.lower(): v for k, v in h.items()}["content-type"]
                z = zipfile.ZipFile(io.BytesIO(body))
                assert {"xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml"} <= set(z.namelist())
                try:
                    import openpyxl
                    wb = openpyxl.load_workbook(io.BytesIO(body))
                    assert wb.sheetnames == ["Summary", "Owing", "Charges"] and wb["Charges"].max_row == 10
                    assert wb["Summary"]["B4"].value == 12050.0
                except ImportError:
                    pass
        finally:
            prov.close()
            os.environ.pop("OPCARE_SECRET_GW_TOKEN", None)
    asyncio.run(run())


def raw_get(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"Authorization": "Bearer t-admin"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, dict(r.headers), r.read()


def test_fees_panel_in_the_browser():
    from test_screens import browser_or_skip
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "Mona Adel", "phone": "+201001112233"})
            await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Gate card", "amount": "150", "villas": "all"})
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1400, "height": 1100}, accept_downloads=True)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-admin#residents")
            await pg.wait_for_selector("#rc-new")
            await pg.fill("#rc-new [name=title]", "Service charge")
            await pg.fill("#rc-new [name=amount]", "1500")
            await pg.fill("#rc-new [name=day]", "5")
            await pg.click("#rc-new button[type=submit]")
            await pg.wait_for_selector("#rc [data-recurring]")
            assert "1500.00 EGP" in await pg.inner_text("#rc [data-recurring]")
            await pg.uncheck("#fees-reminders [name=on]")
            await pg.click("#fees-reminders button[type=submit]")
            await pg.wait_for_selector("#toast:not([hidden])")
            assert (await s.platform.fees.settings("c1"))["reminders"] is False
            await pg.click("#col-show")
            await pg.wait_for_selector("#col-summary")
            assert "600.00" in await pg.inner_text("#col-summary")
            async with pg.expect_download() as d:
                await pg.click("#col-export")   # the file is in the Export menu
                await pg.click("#col-xlsx")
            path = await (await d.value).path()
            assert open(path, "rb").read(2) == b"PK"
            assert not errors, errors
            await browser.close()
    asyncio.run(run())
