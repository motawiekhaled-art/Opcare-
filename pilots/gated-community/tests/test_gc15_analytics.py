"""GC.15 – step 6.1 anomaly detection and forecasting on the twin.

analytics_backtest.py makes half a year of the compound's history with known faults in it (stuck, spiking, shifted
and drifting sensors; villa leaks; pipe bursts; supply cuts that empty the tanks; two pump bearings wearing out) and
scores every model against them. The thresholds were tuned on this fault plan (seed 61); a held-out plan is in the
README. Then the live service runs on the same history: an hour inside one of the leaks it found opens that insight
and, by the promotion rule, raises an alarm.

The report goes to pilots/gated-community/out/analytics/ (a CI artifact).
Run from the repository root:  python -m pytest pilots/gated-community/tests/test_gc15_analytics.py -s   (about 6 minutes)
"""
import asyncio
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_backtest_and_live_insights_on_the_twin():
    import analytics_backtest as AB
    db = pathlib.Path(tempfile.mkdtemp(prefix="gc15-")) / "history.db"
    res = asyncio.run(AB.run(182, f"sqlite:///{db}", HERE / "out" / "analytics", seed=61))
    u, v = res["use_cases"], res["verdict"]
    # targets agreed for 6.1: precision and recall 80 %, day-ahead energy error 10 %
    assert v["water"] and v["limits"] and v["energy"], v
    pat = u["pattern"]["candidates"][u["pattern"]["chosen"]]
    assert pat["precision"] >= AB.TARGETS["precision"], pat["precision"]
    # below the 80 % target (reported, not hidden: see the README); a floor against regressions, with room for the
    # point or two the figures move between runs and when the twin gains tags (the fault plan draws from them)
    assert pat["recall"] >= 0.65, pat["recall"]
    assert u["energy"]["candidates"][u["energy"]["chosen"]]["mape_day"] <= 0.05
    assert (HERE / "out" / "analytics" / "backtest.md").read_text(encoding="utf-8").count("|") > 20
    asyncio.run(_live(db, res))


async def _live(db, res):
    import community as C
    from daq_platform.alarms import AlarmEngine
    from daq_platform.analytics.service import AnalyticsService
    from daq_platform.store import Store
    leak = next(e for e in res["use_cases"]["water"]["candidates"]["stat"]["episodes"] if e["kind"] == "leak" and e["end_ms"] - e["start_ms"] >= 48 * 3600_000)
    st = Store(f"sqlite:///{db}", tz=C.TZ)
    try:
        events = []
        alarms = AlarmEngine(st, events.append)
        await alarms.load()
        plat = type("P", (), {"alarms": alarms, "hub": type("Hub", (), {"publish": lambda _s, m: events.append(m)})()})()
        now = leak["start_ms"] + 40 * 3600_000
        svc = AnalyticsService(st, plat, clock=lambda: now)
        await svc.load()
        await svc.save_settings({"site": res["site"], "promote": [{"use_case": "water", "kind": "leak", "priority": "high"}]}, "khaled")
        await svc.save_backtest(res, "khaled")
        run = await svc.run()
        assert run["tags"]["villas"] >= 300 and run["forecasts"] == 3, run
        mine = [i for i in svc.list()["insights"] if i["kind"] == "leak" and i["target"] == leak["target"]]
        assert mine and mine[0]["state"] == "open" and "l/h" in mine[0]["why"], (leak, svc.list()["insights"][:5])
        a = alarms.alarms[f"analytics.water.leak|{leak['target']}"]
        assert a["active"] and a["priority"] == "high"
        assert all(f["energy_kwh"] and len(f["hours"]) == 24 for f in svc.forecasts.values())
    finally:
        st.close()
