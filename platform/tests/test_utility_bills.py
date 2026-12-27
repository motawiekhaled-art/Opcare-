"""Utility bills from the villa meters: the association's tiered tariff, a monthly draft from each villa's registers
(opening = last reading before the month, closing = last reading in it), checks before issuing (a meter that went
backwards, missing readings, use far above the compound's median), corrections with a reason, and issuing as charges
the residents pay in the app, with the meters on the charge and the receipt.

Run from the repository root:  python -m pytest platform/tests/test_utility_bills.py -q
"""
import asyncio
import io
import pathlib
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform import billing as B  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 6, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}
TARIFF = {"electricity": {"enabled": True, "method": "progressive", "fixed_fee": 10, "bands": "50:0.68, 100:0.78, 200:0.95, *:1.55"},
          "water": {"enabled": True, "method": "whole", "fixed_fee": 0, "bands": [{"upto": 30, "price": 4}, {"upto": None, "price": 6}]},
          "due_days": 10}


async def meters(s):
    """Six villas' electricity and water registers over last month (villa 4 far above, villa 5's water meter went backwards)."""
    tz = s.platform.performance.tz
    villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
    # the villas' meters, named as the pack names them (<tag prefix><role>) and bound to the villas
    tag = {}
    for v in villas:
        a = await s.store.run(s.store.get_asset, v)
        pre = a["attrs"]["Tag prefix"]
        tag.update({(v, role): f"{pre}{role}" for role in ("electricity_energy", "water_volume")})
        for role in ("electricity_energy", "water_volume"):        # as a source's tags would bind (no source in this test)
            await s.store.run(s.store._x, "INSERT INTO asset_tags (asset_id, role, tag_id) VALUES (?, ?, ?)", (v, role, tag[(v, role)]))
    today = datetime.now(tz).date()
    m0 = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    month = m0.strftime("%Y-%m")
    at = lambda d, h=12: datetime(d.year, d.month, d.day, h, tzinfo=tz).astimezone(timezone.utc).isoformat()      # noqa: E731
    use = {0: (120, 20), 1: (80, 25), 2: (95, 28), 3: (110, 40), 4: (900, 22), 5: (100, 18)}       # villa index: (kWh, m³); villa 4 far above
    vals = []
    for i, v in enumerate(villas):
        kwh, m3 = use[i]
        for role, start, add in (("electricity_energy", 1000.0 * (i + 1), kwh), ("water_volume", 100.0 * (i + 1), m3)):
            t = tag[(v, role)]
            vals.append({"t": t, "ts": at(m0 - timedelta(days=2)), "rx": at(m0 - timedelta(days=2)), "v": start, "q": 192})
            vals.append({"t": t, "ts": at(m0 + timedelta(days=10)), "rx": at(m0 + timedelta(days=10)), "v": start + add / 2, "q": 192})
            end = start + add if not (i == 5 and role == "water_volume") else start - 50          # villa 5's water meter went backwards
            vals.append({"t": t, "ts": at(m0 + timedelta(days=27)), "rx": at(m0 + timedelta(days=27)), "v": end, "q": 192})
    await s.store.run(s.store.write_values, vals)
    await s.store.run(s.store.flush_rollups)

    return tz, villas, month


def test_price_bands():
    t = B.clean_tariff(TARIFF)
    pt, lines = B.price(120, t["electricity"])
    # 50×0.68 + 50×0.78 + 20×0.95 + 10 fixed = 34 + 39 + 19 + 10 = 102.00
    assert pt == 10200 and [x.get("units") for x in lines[:3]] == [50, 50, 20]
    assert B.price(25, t["water"])[0] == 10000 and B.price(40, t["water"])[0] == 24000      # whole: all at the band's price
    assert B.price(0, t["electricity"])[0] == 1000
    for bad in ({"electricity": {"enabled": True, "bands": []}}, {"electricity": {"enabled": True, "bands": "100:1, 50:2"}},
                {"water": {"enabled": True, "method": "flat", "bands": "*:1"}}, {"gas": {"enabled": True, "bands": "*:-1"}}):
        with pytest.raises(ApiError):
            B.clean_tariff(bad)
    assert B.clean_tariff({"gas": {"enabled": True, "bands": "10:2"}})["gas"]["bands"][-1] == {"upto": None, "price": 2.0}


def test_monthly_bills_from_the_meters_to_charges():
    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            assert st == 200, r
            tz, villas, month = await meters(s)
            # the tariff: association admins only; a draft needs one
            st, r = await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": month})
            assert st == 409 and "tariff" in r["error"]["message"]
            assert (await s.call("PUT", "/api/residents/tariffs/c1", "t-eng", TARIFF))[0] == 403
            st, r = await s.call("PUT", "/api/residents/tariffs/c1", "t-admin", TARIFF)
            assert st == 200 and r["electricity"]["bands"][-1] == {"upto": None, "price": 1.55}, r
            st, r = await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": "2099-01"})
            assert st == 400
            st, r = await s.call("POST", "/api/residents/bills", "t-admin", {})
            assert st == 400 and "site" in r["error"]["message"]

            # the draft
            st, run = await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": month})
            assert st == 201 and run["state"] == "draft" and len(run["lines"]) == 12, run
            line = lambda i, u: next(x for x in run["lines"] if x["villa"] == villas[i] and x["utility"] == u)      # noqa: E731
            assert line(0, "electricity")["use"] == 120 and line(0, "electricity")["amount_pt"] == 10200
            assert line(0, "water")["amount_pt"] == 8000                                     # 20 m³ × 4 (whole)
            assert any("median" in f for f in line(4, "electricity")["flags"])
            assert "meter went backwards" in line(5, "water")["flags"] and line(5, "water")["amount_pt"] == 0
            assert run["totals"]["flagged"] == 2
            # issuing waits for the backwards meter; a correction needs a reason
            st, r = await s.call("POST", f"/api/residents/bills/{run['run_id']}/issue", "t-admin")
            assert st == 409 and "backwards" in r["error"]["message"]
            st, r = await s.call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", "t-admin", {"villa": villas[5], "utility": "water", "use": 18})
            assert st == 400 and "note" in r["error"]["message"]
            st, run = await s.call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", "t-admin",
                                   {"villa": villas[5], "utility": "water", "use": 18, "note": "Meter replaced on the 20th, read by hand"})
            assert st == 200 and line(5, "water")["amount_pt"] == 7200 and run["totals"]["flagged"] == 1
            # a re-draft keeps the correction
            st, run = await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": month})
            assert line(5, "water")["override"] == 18
            st, run = await s.call("POST", f"/api/residents/bills/{run['run_id']}/issue", "t-admin")
            assert st == 200 and run["state"] == "issued" and len(run["charges"]) == 6, run
            assert (await s.call("POST", "/api/residents/bills", "t-admin", {"site": "c1", "month": month}))[0] == 409
            assert (await s.call("DELETE", f"/api/residents/bills/{run['run_id']}", "t-admin"))[0] == 409

            # the resident sees the bill with the meters, pays as any charge; the receipt shows the meters
            await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "Mona Adel", "phone": "+201001112233"})
            rs = s.platform.residents
            await s.call("POST", "/api/resident/login/code", None, {"phone": "+201001112233"})
            st, ses = await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": rs.last_code})
            st, mine = await s.call("GET", "/api/resident/charges", ses["token"])
            c = mine["charges"][0]
            assert c["kind"] == "utility" and c["amount"] == "182.00" and c["title"].startswith("Utilities, ")
            assert {b["utility"]: b["use"] for b in c["breakdown"]} == {"electricity": 120, "water": 20}
            st, cc = await s.call("PATCH", f"/api/residents/charges/{c['charge_id']}", "t-admin", {"action": "paid", "note": "Cash at the office"})
            from daq_platform.payments import receipt_pdf
            pdf = receipt_pdf(await s.platform.payments.get(c["charge_id"]), "Palm Gardens", tz, "en")
            try:
                import pdfplumber
                text = pdfplumber.open(io.BytesIO(pdf)).pages[0].extract_text()
                assert "120 kWh" in text and "Water" in text and "182.00 EGP" in text, text
            except ImportError:
                pass
            # the list of runs
            st, r = await s.call("GET", "/api/residents/bills?site=c1", "t-admin")
            assert r["runs"][0]["state"] == "issued" and r["runs"][0]["month"] == month
    asyncio.run(run())


def test_bills_in_the_browser():
    from test_screens import browser_or_skip
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            tz, villas, month = await meters(s)
            await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "Mona Adel", "phone": "+201001112233"})
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1400, "height": 1100})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: asyncio.ensure_future(d.accept("18" if "use" in d.message else "Meter replaced, read by hand")))
            await pg.goto(f"{s.base}/?token=t-admin#residents")
            await pg.wait_for_selector("#bills-tariff")
            await pg.check("#bills-tariff [name=electricity_on]")
            await pg.fill("#bills-tariff [name=electricity_bands]", "50:0.68, 100:0.78, 200:0.95, *:1.55")
            await pg.fill("#bills-tariff [name=electricity_fee]", "10")
            await pg.check("#bills-tariff [name=water_on]")
            await pg.fill("#bills-tariff [name=water_bands]", "30:4, *:6")
            await pg.select_option("#bills-tariff [name=water_method]", "whole")
            await pg.click("#bills-tariff button[type=submit]")
            await pg.wait_for_selector("#toast:not([hidden])")
            await pg.fill("#bills-month", month)
            await pg.click("#bills-draft")
            await pg.wait_for_selector("#bills-run table")
            assert "2 " in await pg.inner_text("#bills-totals")                   # two lines to check
            row = f"[data-line='{villas[5]}/water']"
            assert "العداد رجع للخلف" in await pg.inner_text(row) or "backwards" in await pg.inner_text(row)
            await pg.click(f"{row} button")
            await pg.wait_for_function(f"document.querySelector(\"{row}\").innerText.includes('18')")
            await pg.click("#bills-issue")
            await pg.wait_for_selector("#bills-runs")
            runs = (await s.call("GET", "/api/residents/bills?site=c1", "t-admin"))[1]["runs"]
            assert runs[0]["state"] == "issued"
            assert not errors, errors
            await browser.close()
    asyncio.run(run())
