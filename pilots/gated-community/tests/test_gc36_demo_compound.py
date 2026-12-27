"""GC.36 – the public demo compound (deploy/demo): what a store reviewer or a prospect does on it.

The demo is seeded as it is on the server: the reviewer signs in to the residents' app with e-mail and password, sees
last month's utility bill and this month's service charge, pays the bill on the demo payment page (which says no money
moves), and the platform marks it paid from the demo gateway's signed callback; the service charge is paid with a Fawry
reference that the demo "pays at an outlet" by itself. The daily fresh start falls at 03:30 Cairo time.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform", ROOT / "deploy" / "demo"):
    sys.path.insert(0, str(p))


def test_reviewer_on_the_demo_compound():
    from pilot import Pilot
    from test_config_screens import http
    import demo
    from demo_gateways import DemoGateways

    assert demo.seconds_to_reset(datetime(2027, 1, 5, 3, 0)) == 30 * 60
    assert demo.seconds_to_reset(datetime(2027, 1, 5, 4, 0)) == (23 * 60 + 30) * 60

    first_prev = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=(date.today() - first_prev).days + 3, screens=False) as p:
            gw = DemoGateways(p.base, "hmac-demo-secret-123", "fawry-demo-key-456", fawry_after_s=1)
            try:
                info = await demo.seed(p, gw, p.base, "reviewer@opcareservices.com", "Review-2027-ok")
                assert info["villas"] == 300
                call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
                st, ses = await call("POST", "/api/resident/login/password", None, {"email": "reviewer@opcareservices.com", "password": "Review-2027-ok"})
                assert st == 200, ses
                rt = ses["token"]
                st, mine = await call("GET", "/api/resident/charges", rt)
                kinds = {c.get("kind") or "one-off": c for c in mine["charges"]}
                assert {"utility", "one-off"} <= set(kinds) and mine["gateways"] == ["paymob", "fawry"]
                bill = kinds["utility"]
                # the bill on the demo payment page
                st, r = await call("POST", f"/api/resident/charges/{bill['charge_id']}/pay", rt, {"gateway": "paymob"})
                assert st == 200 and r["redirect"].startswith(p.base + "/demo-pay/unifiedcheckout/"), r
                checkout = r["redirect"].replace(p.base + "/demo-pay", f"http://127.0.0.1:{gw.port}")
                page = await asyncio.to_thread(lambda: urllib.request.urlopen(checkout, timeout=10).read().decode())
                assert "no money moves" in page and "لا تنتقل أي أموال" in page and f"{float(bill['amount']):,.2f} EGP" in page
                cs = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(checkout).query))["clientSecret"]

                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, *a, **k):
                        return None
                opener = urllib.request.build_opener(NoRedirect)
                req = urllib.request.Request(f"http://127.0.0.1:{gw.port}/unifiedcheckout/pay", data=urllib.parse.urlencode({"cs": cs, "result": "pay"}).encode(), method="POST")
                try:
                    await asyncio.to_thread(lambda: opener.open(req, timeout=15))
                except urllib.error.HTTPError as e:
                    assert e.code == 303 and e.headers["Location"].endswith("/resident/#charges")
                st, mine = await call("GET", "/api/resident/charges", rt)
                assert next(c for c in mine["charges"] if c["charge_id"] == bill["charge_id"])["state"] == "paid"
                # the service charge with a Fawry reference, paid "at an outlet" by the demo
                sc = kinds["one-off"]
                st, r = await call("POST", f"/api/resident/charges/{sc['charge_id']}/pay", rt, {"gateway": "fawry"})
                assert st == 200 and len(r["reference"]) == 9
                for _ in range(60):
                    st, mine = await call("GET", "/api/resident/charges", rt)
                    if next(c for c in mine["charges"] if c["charge_id"] == sc["charge_id"])["state"] == "paid":
                        break
                    await asyncio.sleep(0.2)
                else:
                    raise AssertionError("the demo Fawry payment never arrived")
                req = urllib.request.Request(f"{p.base}/api/resident/charges/{sc['charge_id']}/receipt", headers={"Authorization": f"Bearer {rt}"})
                assert (await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=20).read()))[:4] == b"%PDF"
            finally:
                gw.close()
    asyncio.run(run())
