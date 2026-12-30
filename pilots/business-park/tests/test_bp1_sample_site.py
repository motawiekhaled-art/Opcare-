"""BP.1 — the business-complex sample: Delta Properties' three complexes on one platform, as a real portfolio.

1. the Buildings pack made each complex (equipment, rules, plans, screens, reports, energy indicator) and every one of
   the sample's tags bound itself to its equipment's template role by name, with no hand mapping;
2. the 18 sources (BACnet BMS, Modbus power and water, REST lifts and car park, MQTT fire panel) are valid configurations
   by the platform's own schemas, and report running with their devices connected;
3. values arrive live: the main meter of each complex moves, office hours and mall hours show in the history;
4. the faults raise the pack's alarms (at once, or pending their on-delay), and the portfolio shows the three
   complexes side by side;
5. a month of maintenance: planned work orders done by the technicians, breakdowns reported and closed, three open now;
6. the energy model (main, tenants, common areas and water meters, the medium-voltage tariff, last month's bills checked),
   the carbon inventory (Scope 2 from the meters, Scope 1 from diesel receipts), a development licence for the three
   complexes, and the analytics run: forecasts for each complex and the wearing pump found.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import park as K  # noqa: E402
import pytest  # noqa: E402


def http(method, url, token=None, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None


@pytest.fixture(scope="module")
def bp():
    from park_pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(days=36, fine_days=1, live_s=1.0).start())
    call = lambda *a: loop.run_until_complete(asyncio.to_thread(http, *a))      # noqa: E731  (the platform serves on this loop)
    tok = call("POST", p.base + "/api/login", None, {"username": "admin", "password": p.admin_password})[1]["token"]
    yield p, loop, (lambda m, path, body=None: call(m, p.base + path, tok, body))
    loop.run_until_complete(p.stop())
    loop.close()


def test_three_complexes_from_the_pack_every_tag_bound(bp):
    p, loop, api = bp
    assert set(p.applied) == {"dlt", "dbp", "dml"}
    assert sum(a["made"]["equipment"] for a in p.applied.values()) == 213 and len(p.park.equip) == 216     # + a weather station each
    assert sum(a["made"]["tags_bound"] for a in p.applied.values()) == len(p.park.tags) == 1380     # every tag, by name alone
    st, assets = api("GET", "/api/assets")
    assert st == 200
    sites = {a["asset_id"]: a for a in (assets.get("assets") if isinstance(assets, dict) else assets) if a.get("kind") == "site"}
    assert {"dlt", "dbp", "dml"} <= set(sites) and sites["dml"]["name"] == "Delta Mall"
    for sid in ("dlt", "dbp", "dml"):
        st, r = api("GET", f"/api/reports/{sid}-monthly")
        assert st == 200, r


def test_sources_are_valid_and_running(bp):
    p, loop, api = bp
    from opcare_connector_sdk.runtime import SchemaValidator
    from opcare_connector_sdk.testing import find_schemas
    v = SchemaValidator(find_schemas())
    for s in p.park.source_list():
        assert v(f"protocols/{s['type']}.config.schema.json", {"spec": "1.0", "revision": 1, **s}) == [], s["source_id"]
    st, r = api("GET", "/api/sources")
    assert st == 200
    rows = r["sources"] if isinstance(r, dict) else r
    mine = {x["source_id"]: x for x in rows if x["source_id"][:4] in ("dlt-", "dbp-", "dml-")}
    assert len(mine) == 18 and {x["type"] for x in mine.values()} == {"bacnet", "modbus", "rest", "mqtt"}
    assert all((x.get("status") or {}).get("state") == "running" for x in mine.values()), {k: (x.get("status") or {}).get("state") for k, x in mine.items()}


def test_values_live_and_the_shape_of_a_day(bp):
    p, loop, api = bp
    tag = f"dml.power.main-meter.{K.role_suffix('power-meter', 'active_power')}"
    st, a = api("GET", f"/api/values?tags={tag}")
    assert st == 200, a
    first = json.dumps(a)
    loop.run_until_complete(asyncio.sleep(2.5))
    assert json.dumps(api("GET", f"/api/values?tags={tag}")[1]) != first          # the meter moves
    # the model: an office tower is busy at 11:00 on a Monday and quiet at 03:00; the mall is busy on a Thursday evening
    m = K.Park()
    from datetime import datetime
    tz = m.tz
    mon11 = datetime(2026, 12, 28, 11, tzinfo=tz).timestamp()
    mon03 = datetime(2026, 12, 28, 3, tzinfo=tz).timestamp()
    thu20 = datetime(2026, 12, 31, 20, tzinfo=tz).timestamp()
    assert m.occupancy("tower", mon11) > 0.8 > 0.1 > m.occupancy("tower", mon03)
    assert m.occupancy("mall", thu20) > 0.9 and m.occupancy("tower", datetime(2027, 1, 1, 11, tzinfo=tz).timestamp()) < 0.1   # Friday


def test_faults_raise_alarms_and_the_portfolio_compares_the_three(bp):
    p, loop, api = bp
    al = p.platform.alarms
    active = {a["asset_id"] for a in al.alarms.values() if a["active"]}
    pending = {aid.split("|", 1)[1].rsplit(".", 1)[0] for aid in al.pending}
    assert {"dlt-t2-lift-3", "dbp-chwp-2", "dbp-tank-2", "dml-tx-2", "dml-f2-esc-2"} <= active, active
    # the ones with an on-delay (fuel 60 s, CO 60 s, people counter 5 min, filter 10 min) wait their time
    assert {"dlt.power.gen-2", "dbp.car-park.b1"} <= pending | {x.replace("-", ".", 1) for x in active}, pending
    assert any(a["acked"] for a in al.alarms.values())
    st, pf = api("GET", "/api/portfolio")
    assert st == 200, pf
    names = {s.get("site_id") or s.get("site"): s for s in pf["sites"]}
    assert {"dlt", "dbp", "dml"} <= set(names), list(names)


def test_a_month_of_maintenance(bp):
    p, loop, api = bp
    s = p.maintenance_stats
    from park_pilot import FAILURES
    assert s["pm_done"] >= 20 and s["corrective_wos"] == len(FAILURES)
    st, wos = api("GET", "/api/work-orders?state=open")
    assert st == 200, wos
    rows = wos["work_orders"] if isinstance(wos, dict) else wos
    assert {"dlt-t2-lift-3", "dbp-chwp-2", "dml-f2-esc-2"} <= {w["asset_id"] for w in rows}


def test_energy_carbon_licence_and_analysis(bp):
    p, loop, api = bp
    en = p.platform.energy
    assert {f"{s}-{k}" for s in ("dlt", "dbp", "dml") for k in ("main", "tenants", "common", "water")} <= set(en.meters)
    assert len(en.bills) == 3 and all(b["amount"] for b in en.bills.values())
    st, rec = api("GET", "/api/energy/reconcile")
    assert st == 200, rec
    co2 = p.platform.carbon
    assert {"dlt-electricity", "dml-diesel"} <= set(co2.sources)
    lic = p.platform.licensing.current()[0]
    assert {s["site"] for s in lic["sites"]} == {"dlt", "dbp", "dml"}
    assert p.insights_run.get("forecasts") == 3 and p.insights_run.get("episodes_now", 0) >= 1, p.insights_run
    assert len(loop.run_until_complete(p.platform.aiops.drafts())) >= 1                # the shift handover
