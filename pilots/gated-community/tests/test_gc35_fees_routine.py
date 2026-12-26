"""GC.35 – the monthly routine of residents' fees on the twin.

Opcare Gardens' service charge (EGP 1,500 a villa) is set to issue itself on the 1st of each month, due on the 15th.
On the 1st it goes to all 300 villas, once. Residents get their reminders 3 days before the due date; a resident who
pays is not reminded again; 7 days after, the villas still owing get the overdue reminder. On the 25th the
association's accountant downloads the collections workbook: what was issued and paid, the collection rate, what is
owed by age, and the villas that owe.

The platform's clock is moved through the month (fees.clock); everything else is the twin as it runs.
Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import io
import pathlib
import sys
import urllib.request
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))


def test_a_month_of_service_charges():
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False, screens=False) as p:
            fees, pay, tz = p.platform.fees, p.platform.payments, p.platform.performance.tz
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            await p.platform.tenancy.tree.ready()
            site = p.platform.tenancy.tree.root_of("villa-c012")
            people = {f"villa-{v}": f"+2011100{i:05d}" for i, v in enumerate(["a001", "b020", "c012", "d030"], 1)}
            lines = ["villa,name,phone,email,language"] + [f"{v},Owner {v[-4:].upper()},{ph},,ar" for v, ph in people.items()]
            assert (await call("POST", "/api/residents/import", tok, {"csv": "\n".join(lines)}))[1]["saved"] == 4
            pushes = []

            async def fake_push(rid, title, body, url, tag):         # the phones: count what reaches them
                pushes.append((rid, title, tag))
                return 1
            p.platform.residents._push = fake_push
            st, rc = await call("POST", "/api/residents/recurring", tok, {"site": site, "title": "Service charge", "title_ar": "رسوم الخدمة",
                                                                          "amount": "1500", "day": 1, "due_days": 14})
            assert st == 201
            y = datetime.now(tz).year + 1
            at = lambda d, h=10: int(datetime(y, 2, d, h, tzinfo=tz).timestamp() * 1000)      # noqa: E731
            fees.clock = pay.clock = lambda: at(1)
            await fees.tick(pay.villas_of_site)
            await fees.tick(pay.villas_of_site)
            feb = await pay.charges(site)
            assert len(feb) == 300 and all(c["due"] == f"{y}-02-15" and c["kind"] == "recurring" for c in feb)
            # half the villas paid at the office before the 12th; reminders 3 days before go only to those still owing
            paid = feb[:150]
            for c in paid:
                await call("PATCH", f"/api/residents/charges/{c['charge_id']}", tok, {"action": "paid", "note": "Office, February list"})
            owing_people = [v for v in people if v not in {c["villa"] for c in paid}]
            fees.clock = lambda: at(12)
            pushes.clear()
            assert await fees.remind() == len(owing_people)
            assert all(t.startswith("remind-") for _, _, t in pushes)
            fees.clock = lambda: at(22)
            assert await fees.remind() == len(owing_people)                  # overdue, once
            assert await fees.remind() == 0
            # the accountant's workbook on the 25th
            fees.clock = lambda: at(25)
            st, rep = await call("GET", f"/api/residents/collections?site={site}&from={y}-02&to={y}-02", tok)
            assert rep["issued"] == "450000.00" and rep["paid"] == "225000.00" and rep["rate"] == 50.0
            assert rep["aging"]["1-30"] == "225000.00" and len(rep["owing"]) == 150
            req = urllib.request.Request(f"{p.base}/api/residents/collections/xlsx?site={site}&from={y}-02&to={y}-02", headers={"Authorization": f"Bearer {tok}"})
            data = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=30).read())
            (HERE / "out" / "fees").mkdir(parents=True, exist_ok=True)
            (HERE / "out" / "fees" / "gc35-collections.xlsx").write_bytes(data)
            try:
                import openpyxl
                wb = openpyxl.load_workbook(io.BytesIO(data))
                assert wb["Charges"].max_row == 301 and wb["Owing"].max_row == 151
            except ImportError:
                assert data[:2] == b"PK"
    asyncio.run(run())
