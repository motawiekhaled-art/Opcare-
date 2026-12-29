"""Measured benefit and Gate 6: the water A/B rule (the bill finds a leak, the model finds it after two nights), the
assistant's time model, the live month (a leak the model found and a plumber fixed), the Gate 6 record and its
sign-offs, the monthly PDF, the API and the page."""
import asyncio
import pathlib
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from daq_platform import benefit as B  # noqa: E402
from daq_platform.store import ms_to_iso  # noqa: E402

TZ = ZoneInfo("Africa/Cairo")
ms = lambda *a: int(datetime(*a, tzinfo=TZ).timestamp() * 1000)          # noqa: E731


def test_the_old_way_and_the_model():
    assert B.old_way_found(ms(2026, 3, 10, 14), TZ, B.CFG) == ms(2026, 4, 6)          # read on 1 April, the bill 5 days later
    assert B.old_way_found(ms(2026, 12, 20), TZ, B.CFG) == ms(2027, 1, 6)
    leaks = [{"target": "a001", "start_ms": ms(2026, 3, 10, 14), "end_ms": ms(2026, 6, 1), "rate_lph": 60},       # runs until fixed
             {"target": "b002", "start_ms": ms(2026, 3, 20, 9), "end_ms": ms(2026, 3, 25, 9), "rate_lph": 720},      # would stop by itself after 5 days
             {"target": "c003", "start_ms": ms(2026, 3, 21), "end_ms": ms(2026, 3, 29), "rate_lph": 720}]            # not found by the model
    found = {("a001", leaks[0]["start_ms"]): ms(2026, 3, 12, 5), ("b002", leaks[1]["start_ms"]): ms(2026, 3, 22, 5)}
    r = B.water_ab(leaks, found, TZ)
    a, b, c = r["rows"]
    assert a["found_hours"] == 39.0 and a["lost_new_m3"] == round(60 * (39 + 48) / 1000, 2) and a["lost_old_m3"] == round(60 * (ms(2026, 4, 8) - leaks[0]["start_ms"]) / 3.6e6 / 1000, 2)
    assert b["lost_old_m3"] == round(720 * 120 / 1000, 2) and b["lost_new_m3"] == round(720 * (44 + 48) / 1000, 2)   # found, fixed a day before it would have stopped
    assert c["found_hours"] is None and c["lost_new_m3"] == c["lost_old_m3"]
    assert r["found_within_48h"] == round(2 / 3, 3) and 0 < r["reduction"] < 1 and r["saved_m3"] == round(r["lost_old_m3"] - r["lost_new_m3"], 1)
    assert not r["passed"]                                                                                   # 67 % found within 48 h


def test_time_models():
    assert B.screen_seconds("history") > B.screen_seconds("live") > 10
    assert round(B.TYPE_QUESTION("x" * 50), 2) == 15.35
    manual, drafted = B.handover_manual_seconds(12, 900), B.handover_assisted_seconds(2.0, 150, 900)
    assert manual > 300 and drafted < manual / 2


def test_live_month_gate_and_report():
    asyncio.run(_live())


async def _live():
    import test_config_screens as TC
    from test_config_screens import Stack
    TC.TOKENS.setdefault("t-op", {"user": "op.sara", "role": "operator"})
    async with Stack() as s:
        c, pl = s.call, s.platform
        now = pl.benefit.clock()
        start, found = now - 3 * B.D, now - 2 * B.D
        pl.analytics.insights["lk1"] = {"id": "lk1", "use_case": "water", "kind": "leak", "target": "a017", "first_ms": start, "first": ms_to_iso(start),
                                        "last_ms": now, "state": "ended", "verdict": "confirmed", "notes": [], "extra": {"found_ms": found, "lph": 120.0}}
        pl.analytics.insights["lk2"] = {"id": "lk2", "use_case": "water", "kind": "leak", "target": "b003", "first_ms": start, "first": ms_to_iso(start),
                                        "last_ms": now, "state": "open", "verdict": "dismissed", "notes": [], "extra": {"found_ms": found, "lph": 900.0}}
        w = await pl.field.create({"title": "Villa a017: leaking toilet cistern", "priority": "medium"}, "op.sara")
        await pl.field.update(w["wo_id"], {"state": "done", "result": "cistern valve replaced"}, "tech.ali")
        st, m = await c("GET", f"{s.base}/api/benefit", "t-view")
        assert st == 200 and m["water"]["leaks_found"] == 1 and m["water"]["fixed"] == 1, m["water"]          # the dismissed one does not count
        lk = m["water"]["leaks"][0]
        assert lk["villa"] == "a017" and lk["work_order"] == w["wo_id"] and lk["found_hours"] == 24.0 and lk["saved_m3"] > 0
        assert m["assistant"]["questions"] == 0 and m["assistant"]["screen_seconds_per_question"] > 10
        assert (await c("PUT", f"{s.base}/api/benefit/settings", "t-admin", {"water_price": 12.5}))[0] == 200
        m = (await c("GET", f"{s.base}/api/benefit", "t-view"))[1]
        assert m["water"]["saved_money"] == round(m["water"]["saved_m3"] * 12.5) and m["water"]["currency"] == "EGP"
        assert (await c("PUT", f"{s.base}/api/benefit/settings", "t-admin", {"bill_day": 40}))[0] == 400
        assert (await c("GET", f"{s.base}/api/benefit?month=2026-13", "t-view"))[0] == 400
        # the Gate 6 record: nothing measured, nothing to sign
        st, g = await c("GET", f"{s.base}/api/gate6", "t-view")
        assert st == 200 and not g["passed"] and all(x["passed"] is None for x in g["checks"])
        assert (await c("POST", f"{s.base}/api/gate6/sign", "t-eng", {"name": "Mona Adel", "title": "Engineer"}))[0] == 409
        ab = {"water": {"reduction": 0.81, "found_within_48h": 0.95, "leaks": 23, "rows": [1, 2]},
              "assistant": {"real_model": False, "speedup": None, "right_share": None, "handover_ratio": 0.21}}
        assert (await c("POST", f"{s.base}/api/gate6/ab", "t-eng", ab))[0] == 403
        st, g = await c("POST", f"{s.base}/api/gate6/ab", "t-admin", ab)
        assert st == 200 and g["water_passed"] and g["passed"] and not g["assistant_passed"] and "rows" not in g["ab"]["water"]
        assert [x["passed"] for x in g["checks"]] == [True, True, None, None, True]
        assert (await c("POST", f"{s.base}/api/gate6/sign", "t-op", {"name": "Sara", "title": "Operator"}))[0] == 403
        assert (await c("POST", f"{s.base}/api/gate6/sign", "t-eng", {"name": "M", "title": ""}))[0] == 400
        st, g = await c("POST", f"{s.base}/api/gate6/sign", "t-eng", {"name": "Mona Adel", "title": "Operations engineer", "comment": "twin A/B reviewed"})
        assert st == 200 and g["signatures"][0]["name"] == "Mona Adel" and g["signatures"][0]["passed"]
        # the monthly report
        import urllib.request
        req = urllib.request.Request(f"{s.base}/api/benefit/report.pdf", headers={"Authorization": "Bearer t-view"})
        data = await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())
        assert data[:5] == b"%PDF-" and len(data) > 2000
        # new evidence: signed again
        st, g = await c("POST", f"{s.base}/api/gate6/ab", "t-admin", ab)
        assert g["signatures"] == []
        assert (await c("GET", f"{s.base}/api/benefit", None))[0] == 401


def test_benefit_page_gui():
    import pytest
    pytest.importorskip("playwright")
    asyncio.run(_gui())


async def _gui():
    from playwright.async_api import async_playwright
    from test_config_screens import Stack
    async with Stack() as s, async_playwright() as pw:
        await s.platform.benefit.save_ab({"water": {"reduction": 0.81, "found_within_48h": 0.95}, "assistant": {"handover_ratio": 0.2}}, "khaled")
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1400, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"{s.base}/?token=t-admin#insights-benefit")
        await pg.wait_for_selector("#bn-gate tr[data-check=W1]")
        assert "81 % less" in await pg.inner_text("#bn-gate tr[data-check=W1]") and "Passed on the twin" in await pg.inner_text("#bn-gate")
        await pg.fill("#bn-sign [name=name]", "Khaled Motawie")
        await pg.fill("#bn-sign [name=title]", "CEO")
        await pg.click("#bn-sign-btn")
        await pg.wait_for_selector("#bn-signatures")
        assert "Khaled Motawie (CEO)" in await pg.inner_text("#bn-signatures")
        async with pg.expect_download() as dl:
            await pg.click("#bn-export")   # the file is in the Export menu
            await pg.click("#bn-pdf")
        assert (await dl.value).suggested_filename.startswith("benefit-")
        await b.close()
        assert errors == [], errors
