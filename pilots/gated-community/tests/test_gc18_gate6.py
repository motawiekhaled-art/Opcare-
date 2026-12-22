"""GC.18 – Gate 6 on the twin: one model in live use with a measured benefit.

gate6_ab.py measures A/B on the twin (the same events without and with the model): the 6.1 leak model on half a
year of the compound's leaks (target ≥ 50 % less water lost, ≥ 90 % of new leaks found within 48 hours) and the 6.3
assistant on the 50 questions and a shift handover (answers ≥ 3 × faster and ≥ 90 % right — needs a real model —
handover time halved). Then live on the same history: the leak model finds a villa leak, the plumber's work order
closes it, and the month's benefit counts the water not lost; the Gate 6 record takes the A/B and a sign-off.

Files: pilots/gated-community/out/gate6/ (ab.md, ab.json, benefit.pdf).
Run from the repository root:  python -m pytest pilots/gated-community/tests/test_gc18_gate6.py -s   (about 10 minutes)
"""
import asyncio
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def test_gate6_on_the_twin():
    import gate6_ab as G
    res = asyncio.run(G.run(HERE / "out" / "gate6"))
    w, a = res["water"], res["assistant"]
    assert w["passed"], (w["reduction"], w["found_within_48h"])
    assert a["handover_ratio"] <= 0.5, a["handover"]
    if a["real_model"]:
        assert a["speedup"] >= 3 and a["right_share"] >= 0.9, a
    assert res["passed"]
    asyncio.run(_live(res))


async def _live(res):
    import community as C
    from daq_platform.analytics.service import AnalyticsService
    from daq_platform.benefit import BenefitService
    from daq_platform.fieldwork import FieldWork
    from daq_platform.store import Store, iso_to_ms
    import analytics_backtest as AB
    row = next(r for r in reversed(res["water"]["rows"]) if not r["known_before"] and r["found_hours"] is not None)
    start = iso_to_ms(row["start"])
    found = start + int(row["found_hours"] * 3_600_000)
    st = Store(f"sqlite:///{res['db']}", tz=C.TZ)
    try:
        clock = [found + 2 * 3_600_000]
        plat = type("P", (), {"hub": type("H", (), {"publish": lambda *_: None})()})()
        plat.analytics = AnalyticsService(st, plat, clock=lambda: clock[0])
        plat.field = FieldWork(st, plat, clock=lambda: clock[0])
        plat.benefit = BenefitService(st, plat, clock=lambda: clock[0])
        await plat.analytics.load()
        await plat.benefit.load()
        await plat.analytics.save_settings({"site": AB.site_config()}, "khaled")
        await plat.analytics.run("schedule")
        ins = next(i for i in plat.analytics.insights.values() if i["kind"] == "leak" and i["target"] == row["target"] and i["state"] == "open")
        assert abs(ins["extra"]["found_ms"] - found) <= 3_600_000 and ins["extra"]["lph"] > 600
        clock[0] = found + 24 * 3_600_000
        w = await plat.field.create({"title": f"Villa {row['target']}: water running at night, find the leak", "priority": "medium"}, "op.sara")
        await plat.field.update(w["wo_id"], {"state": "done", "result": "flush valve replaced"}, "tech.ali")
        clock[0] = found + 2 * 86_400_000
        await plat.benefit.save_settings({"water_price": 15.0}, "khaled")
        from datetime import datetime
        m = await plat.benefit.month(datetime.fromtimestamp(found / 1000, st.tz).strftime("%Y-%m"))
        mine = next(x for x in m["water"]["leaks"] if x["villa"] == row["target"])
        assert mine["work_order"] == w["wo_id"] and mine["saved_m3"] > 0 and m["water"]["saved_money"] >= round(mine["saved_m3"] * 15) - 1
        g = await plat.benefit.save_ab(res, "khaled")
        assert g["water_passed"] and g["passed"]
        g = await plat.benefit.sign({"name": "Khaled Motawie", "title": "CEO", "comment": "twin A/B reviewed; site before/after to follow"}, "khaled", "admin")
        assert g["signatures"][0]["passed"]
        (HERE / "out" / "gate6" / "benefit.pdf").write_bytes(await plat.benefit.pdf(None))
    finally:
        st.close()
