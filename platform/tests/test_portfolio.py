"""Portfolio and multi-site (roadmap step 9.1): local sites and linked compounds in one view, benchmarks, one alarm
queue, tenants seeing only theirs, the monthly portfolio report, and rolling out a new compound.

Run from the repository root:  python -m pytest platform/tests/test_portfolio.py -q
"""
import asyncio
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.portfolio import _sign, benchmarks  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from daq_platform.tenancy import Scope  # noqa: E402
from daq_platform.vault import new_key  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 8, "substations": 1, "perimeter_zones": 2, "light_pillars": 2}


def test_benchmarks_mark_best_and_worst_the_right_way_round():
    rows = [{"key": "a", "kpis": {"uptime_pct": 99.9, "active_alarms": 4}}, {"key": "b", "kpis": {"uptime_pct": 97.0, "active_alarms": 0}},
            {"key": "c", "kpis": {"uptime_pct": None, "active_alarms": 2}}]
    b = benchmarks(rows)
    assert b["uptime_pct"]["best"] == "a" and b["uptime_pct"]["worst"] == "b" and "c" not in b["uptime_pct"]["places"]
    assert b["active_alarms"]["best"] == "b" and b["active_alarms"]["worst"] == "a" and b["active_alarms"]["places"]["c"] == 2


def test_one_view_over_local_and_linked_compounds(monkeypatch):
    monkeypatch.setenv("OPCARE_DATA_KEY", new_key())

    async def run():
        async with Stack() as s:
            pf = s.platform.portfolio
            for site, name in (("c1", "Palm Gardens"), ("c2", "Nile Villas")):
                st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": site, "name": name, "answers": SMALL})
                assert st == 200, r
            # a high alarm on c2's equipment: in the queue, under c2
            eq = next(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a["asset_id"].startswith("c2-") and a.get("template"))
            s.platform.alarms.register_external({"rule_id": "test.pump", "name": "Pump tripped", "priority": "high"})
            await s.platform.alarms.raise_external("test.pump", "p1", eq, True, "Booster pump P-1 tripped")
            st, v = await s.call("GET", "/api/portfolio", "t-view")
            assert st == 200 and {r["site"] for r in v["sites"]} == {"c1", "c2"} and all(r["where"] == "local" for r in v["sites"])
            c2 = next(r for r in v["sites"] if r["site"] == "c2")
            assert c2["kpis"]["villas"] == 8 and c2["kpis"]["active_alarms"] == 1 and "work_orders_open" in c2["kpis"]
            assert [a["site_key"] for a in v["alarms"]] == ["c2"] and v["alarms"][0]["message"] == "Booster pump P-1 tripped"
            assert v["benchmarks"]["active_alarms"]["worst"] == "c2" and v["benchmarks"]["active_alarms"]["best"] == "c1"
            # a compound on its own server links out (here: the same platform plays both sides)
            assert (await s.call("POST", "/api/portfolio/members", "t-eng", {"name": "x"}))[0] == 403
            st, m = await s.call("POST", "/api/portfolio/members", "t-admin", {"name": "Sahel Resort (on-premise)"})
            assert st == 201 and len(m["key"]) > 30
            rec = await s.store.run(s.store.get_record, "portfolio_member", m["member_id"])
            assert rec["key"].startswith("v1:") and m["key"] not in json.dumps(rec)
            st, ln = await s.call("PUT", "/api/portfolio/links", "t-admin", {"url": s.base, "key_id": m["member_id"], "key": m["key"], "name": "FM portfolio"})
            assert st == 200 and ln["key_set"] and "key" not in ln
            assert (await s.call("PUT", "/api/portfolio/links", "t-admin", {"url": "ftp://x", "key_id": "a", "key": "b"}))[0] == 400
            st, r = await s.call("POST", "/api/portfolio/links/send", "t-admin")
            assert st == 200 and r["links"][0]["last_ok"], r
            st, v = await s.call("GET", "/api/portfolio", "t-view")
            remote = [r for r in v["sites"] if r["where"] == "remote"]
            assert {r["site"] for r in remote} == {"c1", "c2"} and all(r["member"] == "Sahel Resort (on-premise)" and not r["stale"] for r in remote)
            assert len(v["alarms"]) == 2 and {a["where"] for a in v["alarms"]} == {"local", "remote"}
            st, ms = await s.call("GET", "/api/portfolio/members", "t-admin")
            assert ms["members"][0]["sites"] == ["c1", "c2"] or set(ms["members"][0]["sites"]) == {"c1", "c2"}
            # signed and not replayable
            body = json.dumps({"sites": []}).encode()
            now = int(time.time() * 1000)
            with pytest.raises(ApiError) as e:
                await pf.receive(m["member_id"], "00", body, str(now))
            assert e.value.status == 401
            assert (await pf.receive(m["member_id"], _sign(m["key"], body, now), body, str(now)))["ok"]
            with pytest.raises(ApiError):
                await pf.receive(m["member_id"], _sign(m["key"], body, now), body, str(now))      # the same again
            with pytest.raises(ApiError):
                await pf.receive(m["member_id"], _sign(m["key"], body, now - 3_600_000), body, str(now - 3_600_000))  # an hour old
            req = urllib.request.Request(s.base + "/api/portfolio/report", data=b"x" * (600 * 1024), method="POST",
                                         headers={"X-Opcare-Member": m["member_id"], "Content-Type": "application/json"})
            try:                                        # refused: a 413, or the server closes before the client finished sending
                await asyncio.to_thread(urllib.request.urlopen, req)
                raise AssertionError("a 600 KB report was accepted")
            except urllib.error.HTTPError as he:
                assert he.code == 413
            except (ConnectionResetError, BrokenPipeError, urllib.error.URLError) as e:
                assert not isinstance(e, urllib.error.URLError) or isinstance(e.reason, (ConnectionResetError, BrokenPipeError)), e
            await asyncio.sleep(0.01)
            st, r = await s.call("POST", "/api/portfolio/links/send", "t-admin")  # a real report again (the checks above sent an empty one)
            assert r["links"][0]["last_ok"], r
            # tenants: an FM company sees its local site and the member given to it, nothing else
            await s.call("PUT", "/api/tenants/fm1", "t-admin", {"name": "Delta FM", "sites": ["c1"], "roots": ["c1"]})
            await s.call("PUT", "/api/tenants/dev2", "t-admin", {"name": "Other developer", "sites": ["c2"], "roots": ["c2"]})
            st, r = await s.call("PUT", f"/api/portfolio/members/{m['member_id']}", "t-admin", {"tenants": ["fm1"]})
            assert st == 200 and r["tenants"] == ["fm1"]
            await s.platform.tenancy.tree.ready()
            fm = Scope(s.platform.tenancy.tenants["fm1"], [{"asset": "*", "role": "viewer"}], s.platform.tenancy.tree)
            dev = Scope(s.platform.tenancy.tenants["dev2"], [{"asset": "*", "role": "viewer"}], s.platform.tenancy.tree)
            vf = await pf.view(fm)
            assert {(r["where"], r["site"]) for r in vf["sites"]} == {("local", "c1"), ("remote", "c1"), ("remote", "c2")}
            vd = await pf.view(dev)
            assert {(r["where"], r["site"]) for r in vd["sites"]} == {("local", "c2")}
            assert all(a["site_key"] == "c2" for a in vd["alarms"])
            # the month: daily snapshots, the report in English and Arabic
            await pf.keep_local_days()
            this_month = time.strftime("%Y-%m", time.gmtime())
            st, mo = await s.call("GET", f"/api/portfolio/month?month={this_month}", "t-view")
            assert st == 200 and {r["key"] for r in mo["sites"] if r["days"]} >= {"c1", "c2"}
            for lang in ("en", "ar"):
                req = urllib.request.Request(s.base + f"/api/portfolio/month?month={this_month}&format=pdf&lang={lang}", headers={"Authorization": "Bearer t-view"})
                data = await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())
                assert data[:4] == b"%PDF" and len(data) > 2000
            assert (await s.call("GET", "/api/portfolio/month?month=2026-13", "t-view"))[0] == 400
            st, r = await s.call("PUT", "/api/portfolio/reports", "t-admin", {"reports": [{"name": "Delta FM monthly", "tenant": "fm1", "people": ["nobody"]}]})
            assert st == 400                                                    # unknown person
            st, r = await s.call("PUT", "/api/portfolio/reports", "t-admin", {"reports": [{"name": "Delta FM monthly", "tenant": "fm1", "people": []}]})
            assert st == 200 and r["reports"][0]["tenant"] == "fm1"
            # a new compound like c1, with more villas
            st, t = await s.call("GET", "/api/portfolio/rollout/c1", "t-eng")
            assert st == 200 and t["type"] == "compound" and t["answers"]["villas_per_neighbourhood"] == 8
            st, pv = await s.call("POST", "/api/portfolio/rollout?preview=1", "t-eng", {"from_site": "c1", "site_id": "c3", "name": "Palm Gardens 2",
                                                                                  "answers": {"villas_per_neighbourhood": 12}})
            assert st == 200, pv
            assert not [a for a in await s.store.run(s.store.list_assets) if a["asset_id"].startswith("c3")]   # preview writes nothing
            st, r = await s.call("POST", "/api/portfolio/rollout", "t-eng", {"template": t, "site_id": "c3", "name": "Palm Gardens 2",
                                                                          "answers": {"villas_per_neighbourhood": 12}})
            assert st == 200 and r["from"] == "c1", r
            st, v = await s.call("GET", "/api/portfolio", "t-view")
            assert next(x for x in v["sites"] if x["site"] == "c3" and x["where"] == "local")["kpis"]["villas"] == 12
            assert (await s.call("POST", "/api/portfolio/rollout", "t-view", {"from_site": "c1"}))[0] == 403
            audit = [a["action"] for a in await s.store.run(s.store.audit_log, 100)]
            assert {"portfolio.member-add", "portfolio.link", "portfolio.rollout", "portfolio.member"} <= set(audit)
    asyncio.run(run())
