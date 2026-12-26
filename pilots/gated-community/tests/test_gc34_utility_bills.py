"""GC.34 – utility bills from the meters on the twin.

The twin runs through last month and this one (hourly history), with every villa's electricity, water and gas
registers counting. The owners' association of Opcare Gardens sets its tariff (electricity in progressive bands with a
fixed fee, water and gas at a price per m³), prepares last month's bills from the meters for all 300 villas, looks at
the villas the platform asks it to check, and issues them. Each villa gets one charge with its three meters; the
resident of C-012 sees it in the app with the readings, pays at Fawry, and the association's list shows it paid.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import os
import pathlib
import sys
from datetime import date, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))

TARIFF = {"electricity": {"enabled": True, "method": "progressive", "fixed_fee": 25, "bands": "100:0.68, 250:0.95, 650:1.55, 1000:1.95, *:2.23"},
          "water": {"enabled": True, "method": "progressive", "fixed_fee": 5, "bands": "30:4.5, 60:6, *:8"},
          "gas": {"enabled": True, "method": "progressive", "fixed_fee": 0, "bands": "*:3.5"}, "due_days": 15}


def test_last_months_bills_for_300_villas():
    from pilot import Pilot
    from test_config_screens import http
    from test_payments import ENV, Gateways, post
    from daq_platform import payments as P

    today = date.today()
    first_prev = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    days = (today - first_prev).days + 3

    async def run():
        gw = Gateways()
        os.environ.update(ENV)
        try:
            async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=days, screens=False) as p:
                call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
                st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
                tok = r["token"]
                await p.platform.tenancy.tree.ready()
                site = p.platform.tenancy.tree.root_of("villa-c012")
                assert (await call("PUT", f"/api/residents/tariffs/{site}", tok, TARIFF))[0] == 200
                month = first_prev.strftime("%Y-%m")
                st, run = await call("POST", "/api/residents/bills", tok, {"site": site, "month": month})
                assert st == 201, run
                lines = run["lines"]
                assert len({ln["villa"] for ln in lines}) == 300 and len(lines) == 900
                read = [ln for ln in lines if ln.get("use") is not None]
                assert len(read) >= 880, f"{900 - len(read)} lines without readings"
                assert all(ln["use"] >= 0 for ln in read)
                e = [ln["use"] for ln in read if ln["utility"] == "electricity"]
                assert 50 < sorted(e)[len(e) // 2] < 3000, sorted(e)[len(e) // 2]      # a villa's month, in kWh
                # the lines to check: missing readings are left out with a reason, the rest issued as they are
                for ln in [x for x in lines if x["flags"] and ("no readings" in x["flags"] or "no meter" in x["flags"] or "meter went backwards" in x["flags"])]:
                    st, run = await call("PATCH", f"/api/residents/bills/{run['run_id']}/lines", tok,
                                         {"villa": ln["villa"], "utility": ln["utility"], "exclude": True, "note": "No reading: billed next month"})
                    assert st == 200
                st, run = await call("POST", f"/api/residents/bills/{run['run_id']}/issue", tok)
                assert st == 200 and len(run["charges"]) >= 290, run.get("totals")
                # C-012's resident: the bill with its three meters, paid at Fawry
                await call("POST", "/api/residents", tok, {"villa": "villa-c012", "name": "Owner C-012", "phone": "+201110000012", "language": "ar"})
                await call("PUT", f"/api/residents/payment-settings/{site}", tok,
                           {"fawry": {"enabled": True, "merchant_code": "770000017341", "secure_key_ref": "fw-key", "api_base": gw.base}})
                rs = p.platform.residents
                await call("POST", "/api/resident/login/code", None, {"phone": "+201110000012"})
                st, ses = await call("POST", "/api/resident/login/verify", None, {"phone": "+201110000012", "code": rs.last_code})
                st, mine = await call("GET", "/api/resident/charges", ses["token"])
                c = next(x for x in mine["charges"] if x.get("kind") == "utility")
                assert {b["utility"] for b in c["breakdown"]} == {"electricity", "water", "gas"} and c["title_ar"].startswith("المرافق، ")
                st, r = await call("POST", f"/api/resident/charges/{c['charge_id']}/pay", ses["token"], {"gateway": "fawry"})
                n = {"fawryRefNumber": r["reference"], "merchantRefNumber": gw.got[-1]["json"]["merchantRefNum"], "orderAmount": float(c["amount"]),
                     "paymentAmount": float(c["amount"]), "orderStatus": "PAID", "paymentMethod": "PAYATFAWRY"}
                st, r = await asyncio.to_thread(post, p.base + "/api/payments/fawry/callback", {**n, "messageSignature": P.fawry_notification_signature(n, ENV["OPCARE_SECRET_FW_KEY"])})
                assert r["result"] == "paid", r
                st, lst = await call("GET", f"/api/residents/charges?site={site}&state=paid", tok)
                assert any(x["charge_id"] == c["charge_id"] for x in lst["charges"])
        finally:
            gw.close()
            for k in ENV:
                os.environ.pop(k, None)
    asyncio.run(run())
