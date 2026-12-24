"""GC.28 – the portfolio of an FM company (roadmap step 9.1) on the twin.

The twin's platform runs Opcare Gardens (300 villas) and serves as the FM company's portfolio server. Two more
compounds the FM company runs link in from their own servers: Palm Heights, healthy, and Nile Residence, falling behind
(lower uptime, slow alarm response, a critical fire alarm standing, a source down). All three show in one view;
Nile Residence is marked worst where it falls behind and its critical alarm heads the queue. When Palm Heights stops
reporting, it shows as not reporting. A person of the FM company (a tenant) sees the compounds given to it, the
developer of Opcare Gardens sees only Opcare Gardens. The month's portfolio report comes out in English and Arabic.
A new compound is set up from the pack like an existing one, with more villas.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))


def test_the_fm_companys_portfolio(monkeypatch):
    from daq_platform.portfolio import _sign
    from daq_platform.tenancy import Scope
    from daq_platform.vault import new_key
    monkeypatch.setenv("OPCARE_DATA_KEY", new_key())
    from pilot import Pilot
    from test_config_screens import http

    def report(site, name, kpis, alarms=()):
        return {"version": "1.0.0", "url": f"https://{site}.example.com", "sites": [{"site": site, "name": name, "type": "Gated compound",
                                                                                      "kpis": kpis, "alarms": list(alarms)}]}

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
            pf = p.platform.portfolio
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            # the two compounds on their own servers link in
            keys = {}
            for name in ("Palm Heights", "Nile Residence"):
                st, m = await call("POST", "/api/portfolio/members", tok, {"name": name})
                assert st == 201, m
                keys[name] = m
            now = int(time.time() * 1000)
            good = {"uptime_pct": 99.95, "alarm_response_pct": 96.0, "active_alarms": 0, "work_orders_open": 3, "energy_per_unit": 410.0, "sources_down": 0, "villas": 180}
            bad = {"uptime_pct": 97.2, "alarm_response_pct": 61.0, "active_alarms": 1, "work_orders_open": 27, "energy_per_unit": 655.0, "sources_down": 1, "villas": 240}
            fire = {"alarm_id": "fire|panel", "priority": "critical", "name": "Fire alarm", "message": "Fire alarm panel: zone 4 (clubhouse kitchen)", "activated": "2026-12-24T03:10:00Z", "acked": False}
            for name, kpis, alarms, site in (("Palm Heights", good, (), "ph"), ("Nile Residence", bad, (fire,), "nr")):
                body = json.dumps(report(site, name, kpis, alarms)).encode()
                assert (await pf.receive(keys[name]["member_id"], _sign(keys[name]["key"], body, now), body, str(now)))["ok"]
            st, v = await call("GET", "/api/portfolio", tok)
            assert st == 200
            by = {r["name"]: r for r in v["sites"]}
            assert {"Palm Heights", "Nile Residence"} <= set(by) and any(r["where"] == "local" for r in v["sites"]), [r["name"] for r in v["sites"]]
            nr = by["Nile Residence"]["key"]
            b = v["benchmarks"]
            assert b["alarm_response_pct"]["worst"] == nr and b["work_orders_open"]["worst"] == nr and b["energy_per_unit"]["worst"] == nr
            assert v["alarms"][0]["priority"] == "critical" and v["alarms"][0]["site_name"] == "Nile Residence"
            assert v["alarms"][0]["open"] == "https://nr.example.com/#alarms"
            # Palm Heights stops reporting: shown as such
            rec = await p.store.run(p.store.get_record, "portfolio_member", keys["Palm Heights"]["member_id"])
            rec["last"]["received"] -= 3_600_000
            await p.store.run(p.store.save_record, "portfolio_member", rec["member_id"], None, rec)
            st, v = await call("GET", "/api/portfolio", tok)
            assert next(r for r in v["sites"] if r["name"] == "Palm Heights")["stale"]
            # tenants: the FM company sees the compounds given to it, the developer only its own
            local = next(r for r in v["sites"] if r["where"] == "local")["site"]
            await call("PUT", "/api/tenants/delta-fm", tok, {"name": "Delta FM", "sites": [], "roots": []})
            await call("PUT", "/api/tenants/gardens-dev", tok, {"name": "Gardens developer", "sites": [local], "roots": [local]})
            for name in keys:
                st, r = await call("PUT", f"/api/portfolio/members/{keys[name]['member_id']}", tok, {"tenants": ["delta-fm"]})
                assert st == 200
            await p.platform.tenancy.tree.ready()
            ten = p.platform.tenancy.tenants
            fm = await pf.view(Scope(ten["delta-fm"], [{"asset": "*", "role": "viewer"}], p.platform.tenancy.tree))
            assert {r["name"] for r in fm["sites"]} == {"Palm Heights", "Nile Residence"}
            dev = await pf.view(Scope(ten["gardens-dev"], [{"asset": "*", "role": "viewer"}], p.platform.tenancy.tree))
            assert {r["where"] for r in dev["sites"]} == {"local"} and not any(a["site_name"] == "Nile Residence" for a in dev["alarms"])
            # the month's report, in both languages
            await pf.keep_local_days()
            month = time.strftime("%Y-%m", time.gmtime())
            for lang in ("en", "ar"):
                pdf = await pf.pdf(Scope(ten["delta-fm"], [{"asset": "*", "role": "viewer"}], p.platform.tenancy.tree), month, lang, "Delta FM portfolio")
                assert pdf[:4] == b"%PDF"
            mo = await pf.month(Scope(ten["delta-fm"], [{"asset": "*", "role": "viewer"}], p.platform.tenancy.tree), month)
            assert {r["name"] for r in mo["sites"] if r["days"]} == {"Palm Heights", "Nile Residence"}
            # a new compound like an existing one: the pack, then the rollout with more villas
            st, r = await call("POST", "/api/industry-packs/buildings/compound/apply", tok,
                               {"site_id": "pg1", "name": "Palm Gardens 1", "answers": {"neighbourhoods": 2, "villas_per_neighbourhood": 10}})
            assert st == 200, r
            st, r = await call("POST", "/api/portfolio/rollout", tok, {"from_site": "pg1", "site_id": "pg2", "name": "Palm Gardens 2", "answers": {"villas_per_neighbourhood": 15}})
            assert st == 200 and r["from"] == "pg1", r
            st, v = await call("GET", "/api/portfolio", tok)
            assert next(x for x in v["sites"] if x["site"] == "pg2")["kpis"]["villas"] == 30
    asyncio.run(run())
