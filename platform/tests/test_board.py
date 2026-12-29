"""The owners' association board's view: budget against actual (income from paid charges, utilities bought from the
utility's bills, other expenses typed in), utility losses (bought against billed to the villas), residents' requests
against the service level, collections, and the monthly board pack in English and Arabic.

Run from the repository root:  python -m pytest platform/tests/test_board.py -q
"""
import asyncio
import io
import pathlib
import sys
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

from test_industry_packs import Stack  # noqa: E402
from test_utility_bills import SMALL, TARIFF, meters  # noqa: E402


async def setup(s):
    """Six villas billed for last month from their meters; the compound's supply meters and the utility's bills."""
    st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
    tz, villas, month = await meters(s)
    await s.call("PUT", "/api/residents/tariffs/c1", "t-admin", TARIFF)
    st, run = await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": month})
    v5 = next(x for x in run["lines"] if x["utility"] == "water" and "meter went backwards" in x["flags"])
    await s.call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", "t-admin", {"villa": v5["villa"], "utility": "water", "use": 18, "note": "Meter replaced"})
    st, run = await s.call("POST", f"/api/residents/bills/{run['run_id']}/issue", "t-admin")
    assert st == 200, run
    for m in ({"meter_id": "supply-el", "name": "11 kV supply", "utility": "electricity", "tag": "c1.supply.kwh"},
              {"meter_id": "supply-w", "name": "Water supply", "utility": "water", "tag": "c1.supply.m3"}):
        st, r = await s.call("PUT", f"/api/energy/meters/{m['meter_id']}", "t-eng", m)
        assert st == 200, r
    y, mo = map(int, month.split("-"))
    m0 = datetime(y, mo, 1).date()
    end = (m0.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    for mid, q, amt in (("supply-el", 1650.0, 2400.0), ("supply-w", 190.0, 950.0)):           # villas billed 1,405 kWh and 153 m³
        st, r = await s.call("POST", "/api/energy/bills", "t-eng", {"meter_id": mid, "from": str(m0 - timedelta(days=1)), "to": str(end), "quantity": q, "amount": amt})
        assert st in (200, 201), r
    return tz, villas, month, run


def test_board_month_and_pack():
    async def run():
        async with Stack() as s:
            tz, villas, month, billrun = await setup(s)
            pay, board = s.platform.payments, s.platform.board
            y, mo = map(int, month.split("-"))
            in_month = int(datetime(y, mo, 20, 12, tzinfo=tz).timestamp() * 1000)
            board.clock = s.platform.fees.clock = lambda: int(datetime(y, mo, 28, 12, tzinfo=tz).timestamp() * 1000)
            # settings: the supply meters must be the right utility
            st, r = await s.call("PUT", "/api/board/c1/settings", "t-admin", {"sla_hours": 48, "supply_meters": {"electricity": ["supply-w"]}})
            assert st == 400 and "not electricity meters" in r["error"]["message"]
            assert (await s.call("PUT", "/api/board/c1/settings", "t-view", {}))[0] == 403
            st, r = await s.call("PUT", "/api/board/c1/settings", "t-admin", {"sla_hours": 48, "supply_meters": {"electricity": ["supply-el"], "water": "supply-w"}})
            assert st == 200 and r["supply_meters"]["water"] == ["supply-w"]
            # budget: a yearly figure spread over the months, or 12 monthly figures
            st, r = await s.call("PUT", f"/api/board/c1/budget/{y}", "t-admin", {"lines": {"service": 120000, "utilities": [1200] * 12, "electricity": 24000,
                                                                                       "water": 12000, "maintenance": 36000, "security": [2000] * 12}})
            assert st == 200 and r["lines"]["service"][0] == 10000 and r["lines"]["water"][5] == 1000
            assert (await s.call("PUT", f"/api/board/c1/budget/{y}", "t-admin", {"lines": {"parking": 5}}))[0] == 400
            # expenses typed in; utilities refused (they come from the bills)
            st, r = await s.call("POST", "/api/board/c1/expenses", "t-admin", {"category": "electricity", "date": f"{month}-10", "amount": 5})
            assert st == 400 and "utility's bills" in r["error"]["message"]
            st, ex = await s.call("POST", "/api/board/c1/expenses", "t-admin", {"category": "maintenance", "date": f"{month}-12", "amount": "4200", "note": "Pump seal", "document": "INV-88"})
            assert st == 201
            await s.call("POST", "/api/board/c1/expenses", "t-admin", {"category": "security", "date": f"{month}-01", "amount": "2500"})
            # income: two of the utility bills paid in the month, one service charge
            for cid in billrun["charges"][:2]:
                c = await pay.get(cid)
                c.update(state="paid", paid_at=in_month, paid_via="fawry", paid_ref="x")
                await s.store.run(s.store.save_record, "resident_charge", cid, c["villa"], c)
            await s.call("POST", "/api/residents/charges", "t-admin", {"site": "c1", "title": "Service charge", "amount": "10000", "villas": [villas[0]]})
            sc = (await pay.charges(villa=villas[0]))
            sc = next(c for c in sc if c.get("kind") != "utility")
            sc.update(state="paid", paid_at=in_month, paid_via="office", paid_ref="cash", created=in_month)
            await s.store.run(s.store.save_record, "resident_charge", sc["charge_id"], sc["villa"], sc)
            # residents' requests: three in the month, two closed (one within 48 h), one still open for a week
            for i, (opened_d, closed_h) in enumerate(((3, 20), (5, 70), (21, None))):
                t0 = int(datetime(y, mo, opened_d, 9, tzinfo=tz).timestamp() * 1000)
                s.store.clock = lambda t0=t0: t0
                wid = await s.store.run(s.store.create_work_order, {"state": "requested", "asset_id": villas[i], "title": f"Request {i}", "resident": {"name": "R", "villa": villas[i]}})
                if closed_h is not None:
                    s.store.clock = lambda t0=t0, h=closed_h: t0 + h * 3_600_000
                    all_wo = await s.store.run(lambda: s.store.work_orders(limit=100))
                    w = next(x for x in all_wo if x["wo_id"] == wid)
                    await s.store.run(s.store.update_work_order, wid, {k: v for k, v in w.items() if not k.endswith("_ms")} | {"state": "done"})
            s.store.clock = lambda: int(datetime.now().timestamp() * 1000)

            st, rep = await s.call("GET", f"/api/board/c1?month={month}", "t-view")
            assert st == 200, rep
            b = {r["category"]: r for r in rep["budget"]}
            paid_util = 0
            for cid in billrun["charges"][:2]:
                paid_util += (await pay.get(cid))["amount_pt"] / 100
            assert b["utilities"]["actual"] == round(paid_util, 2) and b["service"]["actual"] == 10000
            assert b["electricity"]["actual"] == 2400 and b["water"]["actual"] == 950 and b["maintenance"]["actual"] == 4200 and b["security"]["actual"] == 2500
            assert b["maintenance"]["budget"] == 3000 and b["maintenance"]["actual"] > b["maintenance"]["budget"]      # over the month's budget
            assert b["maintenance"]["variance_ytd"] == b["maintenance"]["budget_ytd"] - 4200                     # an expense under budget is + (better)
            el = next(x for x in rep["losses"] if x["utility"] == "electricity")
            w = next(x for x in rep["losses"] if x["utility"] == "water")
            billed_el = sum(x["use"] for x in billrun["lines"] if x["utility"] == "electricity")
            assert el["bought"] == 1650 and el["billed"] == round(billed_el, 1) and el["loss_pct"] == round(100 * (1650 - billed_el) / 1650, 1)
            assert w["billed"] == 20 + 25 + 28 + 40 + 22 + 18
            rq = rep["requests"]
            assert rq["received"] == 3 and rq["done"] == 2 and rq["within_sla_pct"] == 50.0 and rq["median_hours"] == 45.0 and rq["sla_hours"] == 48
            assert rq["open_past_sla"] == 1 and rq["oldest_open"][0]["title"] == "Request 2"
            assert rep["collections"]["ytd_rate"] is not None and rep["collections"]["owing_villas"] == 4
            # the board pack, English and Arabic; anyone who can see the site can download it
            for lang in ("en", "ar"):
                st, h, pdf = await asyncio.to_thread(raw, f"{s.base}/api/board/c1/pack?month={month}&lang={lang}", "t-view")
                assert st == 200 and pdf[:4] == b"%PDF"
                try:
                    import pdfplumber
                    text = " ".join((pg.extract_text() or "").replace("\n", " ") for pg in pdfplumber.open(io.BytesIO(pdf)).pages)
                    if lang == "en":
                        assert "Board pack" in text and "Palm Gardens" in text and "Utility losses" in text and "Maintenance and repairs" in text, text[:500]
                        assert "within the 48-hour service level: 50.0%" in text
                    else:
                        assert "1,650 kWh" in text or "1,650" in text
                except ImportError:
                    pass
            # the expenses list, and deleting one
            st, r = await s.call("GET", f"/api/board/c1/expenses?month={month}", "t-view")
            assert len(r["expenses"]) == 2
            assert (await s.call("DELETE", f"/api/board/expenses/{ex['expense_id']}", "t-view"))[0] == 403
            assert (await s.call("DELETE", f"/api/board/expenses/{ex['expense_id']}", "t-admin"))[0] == 200
    asyncio.run(run())


def raw(url, token):
    import urllib.request
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, dict(r.headers), r.read()


def test_board_page_in_the_browser():
    from test_screens import browser_or_skip
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            tz, villas, month, billrun = await setup(s)
            await s.call("PUT", "/api/board/c1/settings", "t-admin", {"supply_meters": {"electricity": ["supply-el"], "water": ["supply-w"]}})
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1400, "height": 1200}, accept_downloads=True)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-admin#board")
            await pg.wait_for_selector("#board-kpis")
            await pg.fill("#board-month", month)
            await pg.dispatch_event("#board-month", "change")
            await pg.wait_for_selector("#board-losses [data-utility='electricity']")
            assert "1,650 kWh" in await pg.inner_text("#board-losses")
            # the budget, from the admin form
            await pg.fill("#board-budget-form [name=maintenance]", "36000")
            await pg.click("#board-budget-form button[type=submit]")
            await pg.wait_for_selector("#board-budget [data-cat='maintenance']")
            await pg.fill("#board-expense [name=date]", f"{month}-12")
            await pg.fill("#board-expense [name=amount]", "4200")
            await pg.click("#board-expense button[type=submit]")
            await pg.wait_for_selector("#board-expenses [data-expense]")
            assert "4,200" in await pg.inner_text("#board-budget [data-cat='maintenance']")
            async with pg.expect_download() as d:
                await pg.click("#board-export")   # the file is in the Export menu
                await pg.click("#board-pack-ar")
            assert open(await (await d.value).path(), "rb").read(4) == b"%PDF"
            # a viewer sees the board, without the admin forms
            await pg.goto(f"{s.base}/?token=t-view#board")
            await pg.wait_for_selector("#board-kpis")
            assert not await pg.locator("#board-admin").count()
            assert not errors, errors
            await browser.close()
    asyncio.run(run())
