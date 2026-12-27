"""GC.37 – the board's month on the twin.

Last month on Opcare Gardens: the utility's bills for the 11 kV intake and the bulk water inlet (the twin makes them on
its reading day), the villas' utility bills issued from their meters, the board's yearly budget, two expenses the
association recorded, half the villas paying, and residents' requests. The board opens its month: budget against
actual, collections, utility losses (what the compound bought against what it billed the villas – the 11 kV intake
also feeds the pumps, the clubhouse and the street lighting, so the "loss" is large and the pack says what it holds),
requests against a 48-hour service level, and downloads the board pack in English and Arabic.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import io
import pathlib
import sys
import urllib.request
from datetime import date, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))

TARIFF = {"electricity": {"enabled": True, "method": "progressive", "fixed_fee": 25, "bands": "100:0.68, 250:0.95, 650:1.55, 1000:1.95, *:2.23"},
          "water": {"enabled": True, "fixed_fee": 5, "bands": "30:4.5, 60:6, *:8"}, "due_days": 15}


def test_the_boards_month():
    from pilot import Pilot
    from test_config_screens import http

    today = date.today()
    first_prev = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    month = first_prev.strftime("%Y-%m")

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=(today - first_prev).days + 35, screens=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            await p.platform.tenancy.tree.ready()
            site = p.platform.tenancy.tree.root_of("villa-c012")
            bills = [b for b in p.platform.energy.bills.values() if b["meter_id"] in ("mv-intake", "water-inlet") and b["to"].startswith(month)]
            assert {b["meter_id"] for b in bills} == {"mv-intake", "water-inlet"}, [(b["meter_id"], b["to"]) for b in p.platform.energy.bills.values()]
            assert (await call("PUT", f"/api/residents/tariffs/{site}", tok, TARIFF))[0] == 200
            st, run = await call("POST", "/api/residents/bills", tok, {"site": site, "month": month})
            for ln in [x for x in run["lines"] if set(x["flags"]) & {"no readings", "no meter", "meter went backwards"}]:
                await call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", tok, {"villa": ln["villa"], "utility": ln["utility"], "exclude": True, "note": "no reading"})
            st, run = await call("POST", f"/api/residents/bills/{run['run_id']}/issue", tok)
            assert st == 200 and len(run["charges"]) >= 290
            st, r = await call("PUT", f"/api/board/{site}/settings", tok, {"sla_hours": 48, "supply_meters": {"electricity": ["mv-intake"], "water": ["water-inlet"]}})
            assert st == 200, r
            y = first_prev.year
            assert (await call("PUT", f"/api/board/{site}/budget/{y}", tok, {"lines": {"service": 5_400_000, "utilities": 4_800_000, "electricity": 3_600_000,
                                                                                    "water": 600_000, "maintenance": 900_000, "security": 1_200_000}}))[0] == 200
            for cat, amt in (("maintenance", "38500"), ("security", "100000")):
                assert (await call("POST", f"/api/board/{site}/expenses", tok, {"category": cat, "date": f"{month}-15", "amount": amt}))[0] == 201
            # half the villas pay their bill within the month
            pay = p.platform.payments
            import datetime as dt
            in_month = int(dt.datetime(first_prev.year, first_prev.month, 25, 12, tzinfo=p.store.tz).timestamp() * 1000)
            for cid in run["charges"][::2]:
                c = await pay.get(cid)
                c.update(state="paid", paid_at=in_month, paid_via="fawry", paid_ref="twin")
                await p.store.run(p.store.save_record, "resident_charge", cid, c["villa"], c)
            st, rep = await call("GET", f"/api/board/{site}?month={month}", tok)
            assert st == 200, rep
            b = {x["category"]: x for x in rep["budget"]}
            assert b["utilities"]["actual"] > 0 and b["electricity"]["actual"] == round(sum(x["amount"] for x in bills if x["meter_id"] == "mv-intake"), 2)
            el = next(x for x in rep["losses"] if x["utility"] == "electricity")
            w = next(x for x in rep["losses"] if x["utility"] == "water")
            assert el["bought"] > el["billed"] > 0 and 10 < el["loss_pct"] < 90, el            # the intake feeds more than the villas
            assert w["bought"] > 0 and w["billed"] > 0 and -10 < w["loss_pct"] < 80, w
            assert 45 < rep["collections"]["month_rate"] <= 55 if rep["collections"]["month_rate"] is not None else True
            (HERE / "out" / "board").mkdir(parents=True, exist_ok=True)
            for lang in ("en", "ar"):
                req = urllib.request.Request(f"{p.base}/api/board/{site}/pack?month={month}&lang={lang}", headers={"Authorization": f"Bearer {tok}"})
                pdf = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=30).read())
                assert pdf[:4] == b"%PDF"
                (HERE / "out" / "board" / f"gc37-board-pack-{lang}.pdf").write_bytes(pdf)
    asyncio.run(run())
