"""Anomaly detection and forecasting (roadmap 6.1): the models on synthetic series, the live service on a store with
ten weeks of history (insights open and end, feedback, promotion to an alarm, tomorrow's forecast), and the API."""
import asyncio
import math
import sys
import pathlib

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from daq_platform.alarms import AlarmEngine  # noqa: E402
from daq_platform.analytics import core, runner  # noqa: E402
from daq_platform.analytics.service import AnalyticsService  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from daq_platform.store import Store, ms_to_iso  # noqa: E402

H = core.H
T0 = 1_780_000_000_000 - 1_780_000_000_000 % (24 * H)          # a UTC midnight


def daily(n, amp=5.0, mean=20.0, noise=0.2, seed=1):
    rng = np.random.default_rng(seed)
    h = np.arange(n)
    return mean + amp * np.sin(2 * math.pi * (h % 24) / 24) + rng.normal(0, noise, n)


# ------------------------------------------------------------------------------------------------ models
def test_pattern_finds_a_shift_a_stuck_reading_and_a_drift_and_stays_quiet_otherwise():
    n = 10 * core.WEEK
    times = T0 + np.arange(n, dtype=np.int64) * H
    x = daily(n)
    assert core.pattern_stat("s.a.temp", times, x) == []                       # clean: nothing
    y = x.copy()
    y[1500:1504] += 8                                                           # a shift of 4 hours
    y[1600:1615] = y[1600]                                                      # stuck for 15 hours
    eps = core.pattern_stat("s.a.temp", times, y, unit="°C")
    kinds = {(e.kind, (e.start - T0) // H) for e in eps}
    assert ("out_of_pattern", 1500) in kinds and any(1600 <= h0 <= 1610 for _, h0 in kinds), kinds
    flat = daily(n, amp=0.0, noise=0.3)                                         # no daily cycle: frozen inside the spread
    flat[1600:1615] = flat[1600]
    eps = core.pattern_stat("s.a.level", times, flat)
    assert [(e.kind, (e.start - T0) // H) for e in eps] == [("stuck", 1608)] and "stuck at" in eps[0].why, eps
    assert all("°C" in e.why for e in eps if e.kind == "out_of_pattern")
    d = x.copy()
    d[1400:] += np.linspace(0, 6, n - 1400)                                     # a slow drift
    assert any(e.kind == "drift" for e in core.pattern_stat("s.a.temp", times, d))


def test_extremes_catch_a_short_spike_the_hourly_mean_hides():
    n = 10 * core.WEEK
    times = T0 + np.arange(n, dtype=np.int64) * H
    x = daily(n)
    lo, hi = x - 0.3, x + 0.3
    hi2 = hi.copy()
    hi2[1500] += 12                                                             # a few minutes at +12 inside one hour
    assert core.pattern_stat("s.a.temp", times, x, lo=lo, hi=hi) == []
    eps = core.pattern_stat("s.a.temp", times, x, lo=lo, hi=hi2)
    assert len(eps) == 1 and (eps[0].start - T0) // H == 1500 and "highest reading" in eps[0].why


def test_on_off_signals_and_common_states_are_not_faults():
    n = 10 * core.WEEK
    times = T0 + np.arange(n, dtype=np.int64) * H
    rng = np.random.default_rng(3)
    pump = np.where(rng.random(n) < 0.4, 0.0, 30 + rng.normal(0, 0.5, n))    # runs when it runs
    assert [e for e in core.pattern_stat("s.p1.current", times, pump) if e.kind != "stuck"] == []


def test_area_grouping_and_siblings():
    e = lambda tag, h0: core.Episode("pattern", "out_of_pattern", tag, T0 + h0 * H, T0 + (h0 + 2) * H, 6.0, "why", "stat")  # noqa: E731
    out = core.group_by_area([e("s.ss1.a", 10), e("s.ss1.b", 11), e("s.ps1.c", 10)])
    area = [o for o in out if o.kind == "area_change"]
    assert len(area) == 1 and area[0].target == "s.ss1" and area[0].extra["members"] == ["s.ss1.a", "s.ss1.b"]
    assert core.siblings("s.ps1.p1.current", ["s.ps1.p1.running", "s.ps1.p2.running"]) == ["s.ps1.p1.running"]


def test_villa_leak_needs_two_nights():
    n = 21 * 24
    times = T0 + np.arange(n, dtype=np.int64) * H
    hod, _, _ = core.local_clock(times, None)
    use = np.where((hod >= 1) & (hod < 5), 0.0, 25.0)                            # l/h, nothing at night
    leak = use.copy()
    leak[10 * 24:] += 30                                                        # from day 10: 30 l/h all the time
    regs = np.vstack([np.cumsum(use) / 1000, np.cumsum(leak) / 1000])          # m3 registers
    eps = core.leaks(["villa-001", "villa-002"], times, hod, core.villa_flows(times, regs))
    assert [e.target for e in eps] == ["villa-002"] and eps[0].start >= T0 + 10 * 24 * H and "2 nights" in eps[0].why


def test_stat_forecast_follows_the_week_and_the_temperature():
    n = 10 * core.WEEK
    times = T0 + np.arange(n, dtype=np.int64) * H
    hod, how, _ = core.local_clock(times, None)
    temp = daily(n, amp=6, mean=28, noise=0.3, seed=5)
    load = 400 + 80 * np.sin(2 * math.pi * hod / 24) + 12 * (temp - 28) + np.where(how >= 120, -60, 0)
    origin = n - 24
    f = core.forecast_stat(load, temp, how, hod, origin, 24)
    err = abs(f.sum() - load[origin:].sum()) / load[origin:].sum()
    assert err < 0.03, err
    naive = core.forecast_naive(load, origin, 24)
    assert np.allclose(naive, load[origin - core.WEEK:origin - core.WEEK + 24])


def test_scoring_counts_hits_misses_and_explained_alerts():
    lab = [{"use_case": "pattern", "kind": "spike", "target": "s.a.x", "start_ms": T0, "end_ms": T0 + H}]
    hit = core.Episode("pattern", "out_of_pattern", "s.a.x", T0 + H // 2, T0 + 2 * H, 6, "", "stat")
    stray = core.Episode("pattern", "out_of_pattern", "s.b.y", T0 + 50 * H, T0 + 51 * H, 6, "", "stat")
    burst = core.Episode("pattern", "out_of_pattern", "s.water.z", T0 + 80 * H, T0 + 81 * H, 6, "", "stat")
    s = runner.score([hit, stray, burst], lab, "pattern", [(T0 + 79 * H, T0 + 90 * H, ["s.water."])])
    assert s["recall"] == 1.0 and s["precision"] == round(2 / 3, 4) and len(s["false"]) == 1


# ------------------------------------------------------------------------------------------------ live service
POINTS = {"s1.plant.temp": ("float", "°C"), "s1.plant.press": ("float", "bar"), "s1.mv.intake.p-total": ("float", "kW"),
          "s1.weather.outdoor-temp": ("float", "°C")}
SITE = {"pattern": {"include": ["s1.plant.*"]}, "energy": {"targets": ["s1.mv.intake.p-total"], "temperature": "s1.weather.outdoor-temp"}}


def history(store, hours, start, fault_from=None):
    rng = np.random.default_rng(7)
    vals = []
    for k in range(hours):
        t = start + k * H
        hod = (t // H) % 24
        temp = 20 + 5 * math.sin(2 * math.pi * hod / 24) + rng.normal(0, 0.2)
        if fault_from is not None and t >= fault_from:
            temp += 9
        out = 28 + 6 * math.sin(2 * math.pi * (hod - 4) / 24) + rng.normal(0, 0.3)
        row = {"s1.plant.temp": temp, "s1.plant.press": 5 + 0.3 * math.sin(2 * math.pi * hod / 24) + rng.normal(0, 0.02),
               "s1.mv.intake.p-total": 400 + 80 * math.sin(2 * math.pi * hod / 24) + 10 * (out - 28) + rng.normal(0, 4), "s1.weather.outdoor-temp": out}
        vals += [{"t": tag, "ts": ms_to_iso(t + 60_000), "rx": ms_to_iso(t + 61_000), "v": round(v, 4), "q": 192} for tag, v in row.items()]
    for i in range(0, len(vals), 5000):
        store.write_values(vals[i:i + 5000])
    store.flush_rollups()


def make_store():
    st = Store("sqlite://:memory:")
    st.save_source({"site": "s1", "source_id": "plc", "type": "modbus", "name": "PLC", "revision": 1, "enabled": True,
                    "connection": {"transport": "tcp", "host": "127.0.0.1", "port": 502, "devices": [{"id": "d", "unit_id": 1}]},
                    "points": [{"tag_id": t, "data_type": dt, "unit": u, "address": {"device": "d", "table": "holding_register", "address": i, "encoding": "float32"}}
                               for i, (t, (dt, u)) in enumerate(POINTS.items())]}, "test")
    return st


class FakePlatform:
    def __init__(self, store):
        self.events = []
        self.alarms = AlarmEngine(store, self.events.append)
        self.hub = type("Hub", (), {"publish": lambda _s, m: self.events.append(m)})()


def test_service_opens_promotes_ends_and_learns_from_feedback():
    asyncio.run(_service())


async def _service():
    st = make_store()
    weeks = 10
    start = T0 - weeks * core.WEEK * H
    fault = T0 - 4 * H
    history(st, weeks * core.WEEK, start, fault_from=fault)
    now = [T0 + 5 * 60_000]
    p = FakePlatform(st)
    await p.alarms.load()
    svc = AnalyticsService(st, p, clock=lambda: now[0])
    await svc.load()
    try:
        await svc.run()
        raise AssertionError("runs before it is configured")
    except ApiError as e:
        assert e.status == 409
    await svc.save_settings({"site": SITE, "promote": [{"use_case": "pattern", "kind": "out_of_pattern", "priority": "high"}]}, "admin")
    res = await svc.run()
    assert res["tags"]["pattern"] == 2 and res["forecasts"] == 1, res
    opened = [i for i in svc.list()["insights"] if i["state"] == "open"]
    assert [(i["kind"], i["target"]) for i in opened] == [("out_of_pattern", "s1.plant.temp")], opened
    ins = opened[0]
    assert "°C" in ins["why"] and ins["alarm"] == "analytics.pattern.out_of_pattern"
    alarm = p.alarms.alarms["analytics.pattern.out_of_pattern|s1.plant.temp"]
    assert alarm["active"] and alarm["priority"] == "high" and alarm["message"].startswith("Out of its usual pattern")
    # the picture: the signal around it
    ser = await svc.series(ins["id"])
    assert ser["tags"] == ["s1.plant.temp"] and len(ser["times"]) >= 72
    # tomorrow's forecast: 24 hours from local midnight, a plausible day
    fc = svc.forecasts["s1.mv.intake.p-total"]
    assert len(fc["hours"]) == 24 and fc["hours"][0]["ts_ms"] == T0 + 24 * H and 300 * 24 < fc["energy_kwh"] < 500 * 24, fc["energy_kwh"]
    # it persists: a restarted service has the same insights
    again = AnalyticsService(st, p, clock=lambda: now[0])
    await again.load()
    assert set(again.insights) == set(svc.insights) and again.forecasts
    # the fault goes away: the insight ends and the alarm clears
    history(st, 8, T0)
    now[0] = T0 + 8 * H + 5 * 60_000
    await svc.run()
    assert svc.insights[ins["id"]]["state"] == "ended"
    assert not p.alarms.alarms["analytics.pattern.out_of_pattern|s1.plant.temp"]["active"]
    # feedback: a dismissal needs a reason and makes the model less sensitive for that tag
    try:
        await svc.feedback(ins["id"], {"verdict": "dismissed"}, "op")
        raise AssertionError("a dismissal without a reason")
    except ApiError as e:
        assert e.status == 400
    await svc.feedback(ins["id"], {"verdict": "dismissed", "note": "calibration on site"}, "op")
    assert svc.settings["adjust"]["s1.plant.temp"] == 1.25 and svc.list("all")["live_precision"] == 0.0
    await svc.feedback(ins["id"], {"verdict": "confirmed", "note": "it was real after all"}, "op")
    assert svc.list("all")["live_precision"] == 1.0 and len(svc.get(ins["id"])["notes"]) == 2
    # bad settings are refused
    for bad in ({"promote": [{"use_case": "pattern", "kind": "leak", "priority": "high"}]}, {"interval_min": 1}, {"site": {"nope": {}}},
                {"models": {"pattern": "magic"}}):
        try:
            await svc.save_settings(bad, "admin")
            raise AssertionError(bad)
        except ApiError as e:
            assert e.status == 400
    # a backtest result: saved slim, and its choice of models applied
    bt = {"passed": False, "verdict": {"pattern": False, "water": True}, "targets": {"precision": 0.8}, "history": {"days": 182},
          "use_cases": {"pattern": {"chosen": "stat", "candidates": {"stat": {"precision": 0.9, "recall": 0.7, "found": 7, "events": 10, "alerts": 8, "missed": [1] * 50}}},
                        "energy": {"chosen": "naive", "candidates": {"naive": {"mape_day": 0.05}}}}}
    saved = await svc.save_backtest(bt, "admin")
    assert "missed" not in saved["use_cases"]["pattern"]["candidates"]["stat"] and svc.settings["models"]["energy"] == "naive"
    assert (await svc.backtest())["history"]["days"] == 182
    st.close()


# ------------------------------------------------------------------------------------------------ API
def test_api_roles_and_routes():
    asyncio.run(_api())


async def _api():
    from test_config_screens import Stack
    async with Stack() as s:
        c = s.call
        st, d = await c("GET", f"{s.base}/api/insights", "t-view")
        assert st == 200 and d["insights"] == [] and d["live_precision"] is None
        assert (await c("GET", f"{s.base}/api/analytics/settings", "t-view"))[0] == 403
        st, d = await c("GET", f"{s.base}/api/analytics/settings", "t-eng")
        assert st == 200 and d["models"]["pattern"] == "stat" and "ml_available" in d
        assert (await c("POST", f"{s.base}/api/analytics/run", "t-eng", {}))[0] == 409          # not configured
        assert (await c("PUT", f"{s.base}/api/analytics/settings", "t-eng", {"enabled": False}))[0] == 403
        st, d = await c("PUT", f"{s.base}/api/analytics/settings", "t-admin", {"site": {"pattern": {"include": ["ps-west.*"]}}})
        assert st == 200 and d["site"]["pattern"]["include"] == ["ps-west.*"]
        st, d = await c("POST", f"{s.base}/api/analytics/run", "t-eng", {})
        assert st == 200 and d["episodes_now"] == 0                                             # no history yet: nothing
        assert (await c("GET", f"{s.base}/api/insights/nope", "t-view"))[0] == 404
        assert (await c("POST", f"{s.base}/api/insights/nope/feedback", "t-view", {"verdict": "confirmed"}))[0] == 403
        assert (await c("GET", f"{s.base}/api/forecasts", "t-view"))[1] == {"forecasts": []}
        assert (await c("GET", f"{s.base}/api/analytics/backtest", "t-view"))[1] == {}
        assert (await c("POST", f"{s.base}/api/analytics/backtest", "t-eng", {}))[0] == 403
        assert (await c("POST", f"{s.base}/api/analytics/backtest", "t-admin", {"x": 1}))[0] == 400
        assert (await c("GET", f"{s.base}/api/insights", None))[0] == 401


# ------------------------------------------------------------------------------------------------ the tab
def test_insights_tab_gui():
    import pytest
    pytest.importorskip("playwright")
    asyncio.run(_gui())


async def _gui():
    from playwright.async_api import async_playwright
    from test_config_screens import Stack
    async with Stack() as s, async_playwright() as pw:
        svc = s.platform.analytics
        t0 = T0
        ins = {"id": "ab12cd34ef56", "use_case": "water", "kind": "leak", "name": "Water leak", "target": "villa-117", "first": ms_to_iso(t0), "first_ms": t0,
               "last": ms_to_iso(t0 + 30 * H), "last_ms": t0 + 30 * H, "state": "open", "verdict": None, "notes": [], "model": "stat", "score": 2.5,
               "why": "water ran all night on 2 nights in a row: lowest use 30 l/h at night", "members": None, "extra": None}
        svc.insights[ins["id"]] = ins
        await s.store.run(s.store.save_analytics_doc, "insight", ins["id"], ins, "test")
        svc.forecasts["ps-west.mv.p-total"] = {"target": "ps-west.mv.p-total", "model": "stat", "day": "2026-06-01", "energy_kwh": 9600.0, "peak_kw": 480.0,
                                              "peak_at": ms_to_iso(t0 + 14 * H), "previous": {"error_pct": 2.1},
                                              "hours": [{"ts": ms_to_iso(t0 + k * H), "ts_ms": t0 + k * H, "kw": 400 + 80 * math.sin(k / 4)} for k in range(24)]}
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"{s.base}/?token=t-admin#insights")
        await pg.wait_for_selector("#insights-list tr[data-id='ab12cd34ef56']")
        assert "Water leak" in await pg.inner_text("#insights-list") and "Open" in await pg.inner_text("#insights-kpis")
        await pg.click("#insights-list a")
        await pg.wait_for_selector("#insight-detail")
        assert "2 nights" in await pg.inner_text("#insight-why")
        await pg.click("#ins-dismiss")                                      # no reason: refused
        await pg.wait_for_selector("#toast:not([hidden])")
        assert "Say why" in await pg.inner_text("#toast")
        await pg.fill("#ins-note", "found a running toilet, fixed")
        await pg.click("#ins-confirm")
        await pg.wait_for_selector("#ins-notes")
        assert svc.insights["ab12cd34ef56"]["verdict"] == "confirmed" and svc.insights["ab12cd34ef56"]["notes"][0]["by"] == "khaled"
        await pg.goto(f"{s.base}/?token=t-admin#insights-forecasts")
        await pg.wait_for_selector(".ins-forecast svg path")
        assert "9600" in await pg.inner_text(".ins-forecast")
        await pg.goto(f"{s.base}/?token=t-admin#insights-settings")
        await pg.wait_for_selector("#promo-add")
        await pg.click("#promo-add")
        await pg.select_option("#promo-rows tr:last-child [name=kind]", "water|leak")
        await pg.select_option("#promo-rows tr:last-child [name=priority]", "high")
        await pg.click("#promo-save")
        await pg.wait_for_selector("#toast:not([hidden])")
        assert svc.settings["promote"] == [{"use_case": "water", "kind": "leak", "min_score": 0.0, "priority": "high"}]
        assert "analytics.water.leak" in s.platform.alarms.external
        await pg.goto(f"{s.base}/?token=t-admin#insights-backtest")
        await pg.wait_for_selector("#view-insights .panel")
        # Arabic: the tab reads right to left with its own words
        await pg.evaluate("localStorage.setItem('opcare-lang', 'ar')")
        await pg.goto(f"{s.base}/?token=t-admin#insights")
        await pg.wait_for_selector("#insights-list")
        assert "الرؤى" in await pg.inner_text("#tab-insights") and "تسرب مياه" in await pg.inner_text("#insights-list")
        await b.close()
        assert errors == [], errors
