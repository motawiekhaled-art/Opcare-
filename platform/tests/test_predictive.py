"""Predictive maintenance (roadmap 6.2): the failure risk on a store with months of history of two chillers (one wears
out, fails and is repaired; the other stays healthy) and a lift whose door faults come more and more often; the
backtest scoring; the service raising a work order request the planner approves; the API; the screen."""
import asyncio
import math
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from daq_platform import predictive as PM  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from daq_platform.store import Store, ms_to_iso  # noqa: E402

H, D = PM.H, PM.D
DAYS = 150
T0 = 1_766_000_000_000 - 1_766_000_000_000 % D            # a UTC midnight
WEAR = (T0 + 90 * D, T0 + 120 * D)                         # chiller A wears over 30 days, fails, back 2 days later
LIFT = (T0 + 60 * D, T0 + 84 * D)

TAGS = {"s.ch-a.running": "bool", "s.ch-a.power": "float", "s.ch-a.load-pct": "float", "s.ch-a.chws-temp": "float",
        "s.ch-b.running": "bool", "s.ch-b.power": "float", "s.ch-b.load-pct": "float", "s.ch-b.chws-temp": "float",
        "s.lift.in-service": "bool", "s.lift.fault": "bool", "s.weather.outdoor-temp": "float"}


def build_store(tmp_db: str = "sqlite://:memory:") -> Store:
    st = Store(tmp_db)
    st.save_source({"site": "s", "source_id": "bms", "type": "modbus", "name": "BMS", "revision": 1, "enabled": True,
                    "connection": {"host": "h"}, "points": [{"tag_id": t, "data_type": dt, "address": {}} for t, dt in TAGS.items()]}, "test")
    st.save_assets([{"asset_id": "site", "parent_id": None, "kind": "site", "name": "Site"},
                    {"asset_id": "ch-a", "parent_id": "site", "kind": "equipment", "name": "Chiller A", "template": "water-chiller"},
                    {"asset_id": "ch-b", "parent_id": "site", "kind": "equipment", "name": "Chiller B", "template": "water-chiller"},
                    {"asset_id": "lift-1", "parent_id": "site", "kind": "equipment", "name": "Lift 1", "template": "lift"}], "test",
                   {"ch-a": [{"role": "running", "tag_id": "s.ch-a.running"}, {"role": "power", "tag_id": "s.ch-a.power"},
                             {"role": "load", "tag_id": "s.ch-a.load-pct"}, {"role": "chw_supply_temperature", "tag_id": "s.ch-a.chws-temp"}],
                    "ch-b": [{"role": "running", "tag_id": "s.ch-b.running"}, {"role": "power", "tag_id": "s.ch-b.power"},
                             {"role": "load", "tag_id": "s.ch-b.load-pct"}, {"role": "chw_supply_temperature", "tag_id": "s.ch-b.chws-temp"}],
                    "lift-1": [{"role": "in_service", "tag_id": "s.lift.in-service"}, {"role": "fault", "tag_id": "s.lift.fault"}]}, [])
    rng = np.random.default_rng(5)
    rows = []
    for k in range(DAYS * 24):
        t = T0 + k * H
        hod = (t // H) % 24
        day = k // 24
        out = 25 + 7 * math.sin(2 * math.pi * (day - 30) / 365) + 6 * math.sin(2 * math.pi * (hod - 9) / 24) + rng.normal(0, 0.5)
        ts = ms_to_iso(t + 60_000)
        for name in ("a", "b"):
            load = max(10.0, min(100.0, 40 + 2.5 * (out - 25) + 20 * math.sin(2 * math.pi * (hod - 6) / 24) + rng.normal(0, 3)))
            foul = 0.0
            down = False
            if name == "a" and WEAR[0] <= t < WEAR[1]:
                foul = ((t - WEAR[0]) / (WEAR[1] - WEAR[0])) ** 1.6
            if name == "a" and WEAR[1] <= t < WEAR[1] + 2 * D:
                down = True
            vals = {"running": not down, "power": 0.0 if down else load * 0.76 * (1 + 0.5 * foul) + 0.1 * out + rng.normal(0, 0.8),
                    "load-pct": 0.0 if down else load, "chws-temp": 7.0 + 0.012 * load + 1.8 * foul * load / 100 + rng.normal(0, 0.08)}
            rows += [{"t": f"s.ch-{name}.{k2}", "v": v, "q": 192, "ts": ts, "rx": ts} for k2, v in vals.items()]
        d = ((t - LIFT[0]) / (LIFT[1] - LIFT[0])) ** 1.6 if LIFT[0] <= t < LIFT[1] else 0.0
        out_of_service = LIFT[1] <= t < LIFT[1] + 3 * D
        fault = out_of_service or rng.random() < 0.015 + 0.35 * d * d
        rows += [{"t": "s.lift.fault", "v": bool(fault), "q": 192, "ts": ts, "rx": ts}, {"t": "s.lift.in-service", "v": not out_of_service, "q": 192, "ts": ts, "rx": ts},
                 {"t": "s.weather.outdoor-temp", "v": out, "q": 192, "ts": ts, "rx": ts}]
        if len(rows) > 20000:
            st.write_values(rows)
            rows = []
    st.write_values(rows)
    st.flush_rollups()
    for aid, (fail, back), what in (("ch-a", (WEAR[1], WEAR[1] + 2 * D), "high condenser pressure trip"), ("lift-1", (LIFT[1], LIFT[1] + 3 * D), "door operator failed")):
        st.clock = lambda fail=fail: fail
        wo = st.create_work_order({"title": f"Breakdown: {what}", "asset_id": aid, "priority": "high", "state": "open", "description": what, "log": []})
        st.clock = lambda back=back: back
        st.update_work_order(wo, {"title": f"Breakdown: {what}", "asset_id": aid, "priority": "high", "state": "done", "description": what, "result": "repaired", "log": []})
    del st.clock
    return st


TARGETS = {"flagged": 0.8, "lead_days": 7, "false_per_asset_quarter": 1}


def test_the_worn_chiller_and_the_lift_are_flagged_ahead_and_the_healthy_chiller_is_not():
    st = build_store()
    res = PM.backtest(st, T0, T0 + DAYS * D, TARGETS, outdoor_tag="s.weather.outdoor-temp")
    s = res["score"]
    assert s["failures"] == 2 and s["flagged"] == 2, s["failures_list"]
    assert all(f["lead_days"] >= 7 for f in s["failures_list"]), s["failures_list"]
    assert s["false_flags"] == 0, s["false_list"]
    assert res["passed"]
    h = PM.History(st, T0, T0 + DAYS * D, "s.weather.outdoor-temp")
    r = PM.assess(h)
    day = lambda ms: int(np.searchsorted(h.days, ms))      # noqa: E731
    assert r["ch-b"]["band"][day(WEAR[1] - 3 * D)] == "low"
    assert r["ch-a"]["band"][day(WEAR[1] - 3 * D)] == "high" and r["ch-a"]["band"][day(WEAR[1] + D)] == "repair"
    assert r["ch-a"]["band"][day(T0 + 145 * D)] == "low"                         # repaired: as new again
    top = r["ch-a"]["top"][day(WEAR[1] - 3 * D)]
    assert top in ("power", "chws", "together"), top
    assert r["ch-a"]["band"][day(WEAR[0] - 10 * D)] == "low"
    # the type that failed has a higher failure rate than the prior after its failure
    assert PM.failure_rate(h, "water-chiller", T0 + 140 * D, PM.CFG) > PM.failure_rate(h, "water-chiller", T0 + 100 * D, PM.CFG)
    st.close()


def test_scoring_counts_a_late_flag_as_missed_and_an_empty_one_as_false():
    days = np.array([T0 + i * D for i in range(60)])
    bands = ["low"] * 60
    for i in range(40, 45):
        bands[i] = "high"              # 5 days before a failure on day 45: too late
    for i in range(5, 9):
        bands[i] = "high"              # nothing follows: false
    eps = PM.episodes(bands, days)
    assert eps == [(5, 8), (40, 44)]


def test_service_rates_and_requests_a_work_order_once():
    asyncio.run(_service())


async def _service():
    st = build_store()
    now = [WEAR[1] - 3 * D + 6 * H]
    from daq_platform.fieldwork import FieldWork
    plat = type("P", (), {})()
    plat.field = FieldWork(st, plat, clock=lambda: now[0])
    svc = PM.PredictiveService(st, plat, clock=lambda: now[0])
    await svc.load()
    await svc.save_settings({"outdoor_tag": "s.weather.outdoor-temp"}, "admin")
    run = await svc.run()
    assert run["assets"] == 3 and run["high"] == 1 and len(run["requested"]) == 1, run
    a = svc.get("ch-a")
    assert a["band"] == "high" and a["risk"] >= 0.5 and a["health"] < 50 and a["why"] and a["request"] == run["requested"][0]
    assert any(i["id"] in ("power", "chws", "together") and (i["severity"] or 0) > 0 for i in a["indicators"])
    assert len(a["risk_trend"]) == 60 and svc.get("ch-b")["band"] == "low"
    w = await asyncio.to_thread(st.get_work_order, run["requested"][0])
    assert w["state"] == "requested" and w["assignee"] == "planner" and w["prediction"]["risk"] == a["risk"] and "Chiller A" in w["title"]
    # the next day: no second request while one waits
    now[0] += D
    assert (await svc.run())["requested"] == []
    # settings are checked
    for bad in ({"cfg": {"nope": 1}}, {"interval_h": 0}, {"cfg": {"k": "x"}}):
        try:
            await svc.save_settings(bad, "admin")
            raise AssertionError(bad)
        except ApiError as e:
            assert e.status == 400
    # it persists
    again = PM.PredictiveService(st, plat, clock=lambda: now[0])
    await again.load()
    assert again.get("ch-a")["band"] == "high"
    st.close()


def test_requested_work_orders_need_a_planner_and_stay_out_of_the_scorecard():
    asyncio.run(_requests())


async def _requests():
    import test_config_screens as TC
    from test_config_screens import Stack
    TC.TOKENS.setdefault("t-op", {"user": "op.sara", "role": "operator"})
    async with Stack() as s:
        c = s.call
        w = await s.platform.field.create({"title": "Check pump: failure risk 72 %", "priority": "high", "assignee": "planner",
                                           "prediction": {"risk": 0.72}}, "predictive")
        assert w["state"] == "requested" and w["prediction"]["risk"] == 0.72
        hand = await s.platform.field.create({"title": "a request typed by hand", "prediction": {"risk": 1}}, "op.sara")
        assert hand["state"] == "open" and "prediction" not in hand                    # only the model makes requests
        st, l = await c("GET", f"{s.base}/api/work-orders?state=requested", "t-view")
        assert st == 200 and [x["wo_id"] for x in l["work_orders"]] == [w["wo_id"]]
        assert w["wo_id"] not in [x["wo_id"] for x in (await c("GET", f"{s.base}/api/work-orders?state=open", "t-view"))[1]["work_orders"]]
        assert (await c("PATCH", f"{s.base}/api/work-orders/{w['wo_id']}", "t-op", {"state": "open"}))[0] == 403
        assert (await c("PATCH", f"{s.base}/api/work-orders/{w['wo_id']}", "t-eng", {"state": "done", "result": "x"}))[0] == 409
        st, d = await c("PATCH", f"{s.base}/api/work-orders/{w['wo_id']}", "t-eng", {"state": "open", "note": "approved"})
        assert st == 200 and d["state"] == "open" and d["prediction"]["risk"] == 0.72
        # the predictive API
        st, d = await c("GET", f"{s.base}/api/predictive", "t-view")
        assert st == 200 and d["assets"] == [] and set(d["counts"]) >= {"high", "medium", "low"}
        assert (await c("GET", f"{s.base}/api/predictive/settings", "t-view"))[0] == 403
        st, d = await c("GET", f"{s.base}/api/predictive/settings", "t-eng")
        assert st == 200 and "water-chiller" in d["profiles"] and d["defaults"]["k"] == 6.0
        assert (await c("PUT", f"{s.base}/api/predictive/settings", "t-eng", {"enabled": False}))[0] == 403
        assert (await c("PUT", f"{s.base}/api/predictive/settings", "t-admin", {"interval_h": 12}))[1]["interval_h"] == 12
        st, d = await c("POST", f"{s.base}/api/predictive/run", "t-eng")
        assert st == 200 and d["assets"] == 0                                        # the demo pump has no failure profile template
        assert (await c("GET", f"{s.base}/api/predictive/assets/nope", "t-view"))[0] == 404
        assert (await c("GET", f"{s.base}/api/predictive/backtest", "t-view"))[1] == {}
        assert (await c("POST", f"{s.base}/api/predictive/backtest", "t-eng", {}))[0] == 403
        assert (await c("POST", f"{s.base}/api/predictive/backtest", "t-admin", {"x": 1}))[0] == 400
        assert (await c("GET", f"{s.base}/api/predictive", None))[0] == 401


def test_failure_risk_screen_gui():
    import pytest
    pytest.importorskip("playwright")
    asyncio.run(_gui())


async def _gui():
    from playwright.async_api import async_playwright
    from test_config_screens import Stack
    async with Stack() as s, async_playwright() as pw:
        pm = s.platform.predictive
        pm.ratings = {"ps1-p2": {"asset_id": "ps1-p2", "name": "Booster pump P-2", "template": "centrifugal-pump", "profile": "Pump: bearing", "band": "high",
                                 "risk": 0.83, "health": 31, "failure_rate": 1.4, "failures": 2, "risk_trend": [0.05] * 50 + [0.2, 0.3, 0.5, 0.6, 0.7, 0.75, 0.8, 0.8, 0.82, 0.83],
                                 "days": [], "request": None, "rated": ms_to_iso(T0),
                                 "why": "vibration (ISO 10816 class II): daily maximum at z 7.8; at this trend it reaches the limit in about 6 days",
                                 "indicators": [{"id": "vibration", "label": "vibration (ISO 10816 class II)", "z": 7.8, "severity": 0.69, "days_to_limit": 6,
                                                 "why": "x", "trend": [1.0] * 50 + [3, 4, 5, 6, 6.5, 7, 7.3, 7.5, 7.7, 7.8]}]},
                      "ps1-p1": {"asset_id": "ps1-p1", "name": "Booster pump P-1", "template": "centrifugal-pump", "profile": "Pump: bearing", "band": "low",
                                 "risk": 0.04, "health": 100, "failure_rate": 1.4, "failures": 0, "risk_trend": [0.04] * 60, "days": [], "request": None,
                                 "rated": ms_to_iso(T0), "why": None, "indicators": []}}
        pm.last_run = {"at": ms_to_iso(T0), "assets": 2, "high": 1}
        w = await s.platform.field.create({"title": "Check Booster pump P-2: failure risk 83 %", "priority": "high", "assignee": "planner",
                                           "description": "Predicted failure risk 83 % in 30 days (Pump: bearing).", "prediction": {"risk": 0.83}}, "predictive")
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"{s.base}/?token=t-admin#maintenance")
        await pg.click("#mnt-risk-link")
        await pg.wait_for_selector("#pm-list tr[data-asset='ps1-p2'][data-band='high']")
        assert (await pg.inner_text("#pm-counts [data-band=high]")).strip() == "1"
        assert "83 %" in await pg.inner_text("#pm-list tr[data-asset='ps1-p2']")
        await pg.click(f"#pm-requests tr[data-wo='{w['wo_id']}'] button:has-text('Approve')")
        await pg.wait_for_function("!document.querySelector('#pm-requests')")
        assert (await s.platform.field.get(w["wo_id"]))["state"] == "open"
        await pg.click("#pm-list a:has-text('Booster pump P-2')")
        await pg.wait_for_selector("#pm-detail svg path")
        assert "6 days" in await pg.inner_text("#pm-indicators") and "vibration" in await pg.inner_text("#pm-why")
        await pg.evaluate("localStorage.setItem('opcare-lang', 'ar')")
        await pg.goto(f"{s.base}/?token=t-admin#maintenance-risk")
        await pg.wait_for_selector("#pm-list")
        assert "عالٍ" in await pg.inner_text("#pm-list")
        await b.close()
        assert errors == [], errors
