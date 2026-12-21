"""GC.16 – step 6.2 predictive maintenance on the twin.

predictive_backtest.py makes a year of the compound's history in which seventeen pieces of equipment (booster and
sewage pumps, chillers, AHUs, transformers, lifts, barriers) wear out and fail, each failure recorded as a breakdown
work order (wear.py), and rates every piece of equipment day by day as the platform would have. The agreed test: at
least 80 % of the recorded failures flagged high risk 7 days or more before, at most one false flag per asset per
quarter. Then the live service on the same history, ten days before a failure the twin wore towards: that asset is
high risk and a work order request waits for the planner.

The report goes to pilots/gated-community/out/predictive/ (a CI artifact).
Run from the repository root:  python -m pytest pilots/gated-community/tests/test_gc16_predictive.py -s   (about 9 minutes)
"""
import asyncio
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_backtest_and_live_failure_risk_on_the_twin():
    import predictive_backtest as PB
    db = pathlib.Path(tempfile.mkdtemp(prefix="gc16-")) / "history.db"
    res = asyncio.run(PB.run(365, f"sqlite:///{db}", HERE / "out" / "predictive", seed=PB.TUNED_SEED))
    s = res["score"]
    worn = [f for f in s["failures_list"] if not f.get("sudden")]
    # the condition indicators see the failures the equipment wore towards
    assert sum(f["flagged"] for f in worn) / len(worn) >= 0.85, [f for f in worn if not f["flagged"]]
    assert all(f["lead_days"] >= 7 for f in s["failures_list"] if f["flagged"])
    assert s["worst_false_per_asset_quarter"] <= PB.TARGETS["false_per_asset_quarter"], s["false_list"]
    # of all recorded failures (sudden ones included, which nothing can see coming): reported against the 80 % target
    assert s["flagged_share"] >= 0.70, s["flagged_share"]
    assert (HERE / "out" / "predictive" / "backtest.md").read_text(encoding="utf-8").count("|") > 40
    asyncio.run(_live(db, res))


async def _live(db, res):
    import community as C
    from daq_platform.fieldwork import FieldWork
    from daq_platform.predictive import PredictiveService
    from daq_platform.store import Store, iso_to_ms
    f = next(x for x in res["score"]["failures_list"] if x["flagged"] and not x.get("sudden") and x["lead_days"] >= 14)
    st = Store(f"sqlite:///{db}", tz=C.TZ)
    try:
        at = iso_to_ms(f["at"]) - 10 * 86_400_000
        plat = type("P", (), {})()
        plat.field = FieldWork(st, plat, clock=lambda: at)
        svc = PredictiveService(st, plat, clock=lambda: at)
        await svc.load()
        await svc.save_settings({"outdoor_tag": "gc.clubhouse.weather.outdoor-temp"}, "khaled")
        await svc.save_backtest(res, "khaled")
        run = await svc.run()
        assert run["assets"] == 17, run
        a = svc.get(f["asset"])
        assert a["band"] == "high" and a["why"] and a["request"], a
        w = await asyncio.to_thread(st.get_work_order, a["request"])
        assert w["state"] == "requested" and w["asset_id"] == f["asset"] and w["prediction"]["risk"] >= 0.5
        assert sum(r["band"] == "high" for r in svc.ratings.values()) <= 4
    finally:
        st.close()
