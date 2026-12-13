"""Pilot monitoring (roadmap Gate 2): uptime and daily use, measured by the platform itself.

A 30-day pilot is written minute by minute with a known clock: good minutes, the platform down, no data, sources
disconnected; people using it (or not) each day. The verdict, the days and the outages must come out as counted by
hand. Through the API: use is counted for people signed in (not machine tokens); settings need an admin; the "pilot"
report section; the Gate 2 page in Arabic. Run from the repository root:  python -m pytest platform/tests/test_pilot_monitor.py -q
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from test_alarms import Stack  # noqa: F401  (puts platform/ on sys.path)
from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.pilot_monitor import PilotMonitor  # noqa: E402
from daq_platform.store import Store  # noqa: E402

MIN = 60_000


def fill(st, start, minutes, bad=None):
    """Write minutes from start: good (10 sources, 10 up, values) unless bad gives (kind) for that minute index."""
    bad = bad or {}
    for i in range(minutes):
        k = bad.get(i)
        if k == "down":
            continue
        tot, up, n = (10, 10, 500) if k is None else (10, 10, 0) if k == "no_data" else (10, 6, 400)
        st._x("INSERT INTO uptime_minutes (minute_ms, sources_total, sources_up, values_n) VALUES (?, ?, ?, ?)", (start + i * MIN, tot, up, n), commit=False)
    st._conn.commit()


def midnight(st, d):
    return int(datetime(d.year, d.month, d.day, tzinfo=st.tz).timestamp() * 1000)


def test_a_30_day_pilot_passes_and_one_that_does_not():
    st = Store("sqlite://:memory:")
    d0 = datetime(2026, 11, 1).date()
    start = midnight(st, d0)
    days = 30
    # 100 minutes down on day 3, 30 minutes without data on day 10, 20 minutes with sources disconnected on day 20, one bad minute on day 25
    bad = {}
    for i in range(100):
        bad[2 * 1440 + 600 + i] = "down"
    for i in range(30):
        bad[9 * 1440 + 100 + i] = "no_data"
    for i in range(20):
        bad[19 * 1440 + 900 + i] = "sources"
    bad[24 * 1440 + 5] = "no_data"
    fill(st, start, days * 1440, bad)
    for i in range(days):                        # somebody used it every day; on day 7 only looked (no change)
        day = (d0 + timedelta(days=i)).isoformat()
        st.add_usage([(day, "omar", 12, 0 if i == 6 else 3, start + i * 86400_000 + 3600_000, start + i * 86400_000 + 7200_000)])
    clock = [start + days * 86400_000 + 5 * MIN]
    mon = PilotMonitor(st, clock=lambda: clock[0])

    async def run():
        await mon.save_settings({"start": d0.isoformat(), "days": 30, "target": 99.5}, "khaled")
        r = await mon.report()
        v = r["verdict"]
        assert v["downtime_minutes"] == 100 + 30 + 20 + 1 and v["allowed_downtime_minutes"] == 216
        assert v["uptime"] == pytest.approx(100 * (43200 - 151) / 43200, abs=1e-3) and v["uptime_ok"]
        assert v["platform_up"] == pytest.approx(100 * (43200 - 100) / 43200, abs=1e-3)
        assert v["days_used"] == 30 and v["used_daily"] and v["complete"] and v["passed"]
        assert [(o["kind"], o["minutes"]) for o in r["outages"]] == [("down", 100), ("no_data", 30), ("sources", 20)]       # one bad minute is not an outage
        assert r["outages"][0]["local"] == "2026-11-03 10:00"
        d3 = r["days"][2]
        assert d3["good_minutes"] == 1340 and d3["uptime"] == pytest.approx(100 * 1340 / 1440, abs=1e-3) and d3["people"] == ["omar"]
        assert r["days"][6]["used"] and r["days"][6]["acted"] == []
        # halfway: on track, not passed yet
        clock[0] = start + 10 * 86400_000 + 30 * MIN
        r = await mon.report()
        assert not r["verdict"]["complete"] and r["verdict"]["on_track"] and not r["verdict"]["passed"] and r["verdict"]["days_measured"] == 11
        assert r["days"][10]["minutes"] == 30 and not r["days"][10]["complete"] and r["days"][11]["future"]
        # a day nobody opened it, and too much downtime: not passed
        st._x("DELETE FROM usage_daily WHERE day = ?", ((d0 + timedelta(days=14)).isoformat(),))
        st._x("DELETE FROM uptime_minutes WHERE minute_ms >= ? AND minute_ms < ?", (start + 15 * 86400_000, start + 15 * 86400_000 + 300 * MIN))
        clock[0] = start + days * 86400_000 + 5 * MIN
        r = await mon.report()
        assert not r["verdict"]["used_daily"] and r["verdict"]["days_used"] == 29 and not r["verdict"]["uptime_ok"] and not r["verdict"]["passed"]
        assert not r["days"][14]["used"]
        # the window of a report section: any period
        w = await mon.window(start + 2 * 86400_000, start + 3 * 86400_000)
        assert w["minutes"] == 1440 and w["downtime_minutes"] == 100 and w["outages"][0]["kind"] == "down" and w["people"] == ["omar"] and w["days_used"] == 1
        with pytest.raises(Exception):
            await mon.save_settings({"target": 120}, "k")
    asyncio.run(run())


def test_the_platform_records_its_minutes_and_who_used_it():
    async def run():
        async with Stack() as s:
            await Accounts(s.store).create_user("t", {"username": "nadia", "name": "Nadia", "role": "operator", "password": "Pilot-Use-2026", "must_change_password": False})
            await s.send([("s1.a", 1.0, 192)] if hasattr(s, "send") else [])
            mon = s.platform.pilot
            await mon.sample()
            # a person signed in: counted; a machine token: not
            st, me = await s.call("POST", "/api/login", token=None, body={"username": "nadia", "password": "Pilot-Use-2026"})
            assert st == 200
            for _ in range(3):
                assert (await s.call("GET", "/api/alarms", token=me["token"]))[0] == 200
            await s.call("GET", "/api/alarms", token="t-view")
            st, r = await s.call("GET", "/api/pilot", token="t-view")
            assert st == 200 and r["started"]
            today = r["days"][0]
            assert today["people"] == ["nadia"] and today["requests"] >= 3
            assert (await s.call("PUT", "/api/pilot", token="t-eng", body={"days": 30}))[0] == 403
            st, r = await s.call("PUT", "/api/pilot", token="t-admin", body={"start": datetime.now(s.store.tz).date().isoformat(), "days": 30, "target": 99.5})
            assert st == 200 and r["settings"]["start"] and len(r["days"]) == 30
            st, bad = await s.call("PUT", "/api/pilot", token="t-admin", body={"start": "13/12/2026"})
            assert st == 400
            # the report section
            await s.call("POST", "/api/reports", body={"report_id": "weekly-pilot", "name": "Pilot", "period": "day", "sections": [{"type": "pilot", "title": "Pilot"}]})
            st, rep = await s.call("GET", f"/api/reports/weekly-pilot/view?day={datetime.now(s.store.tz).date().isoformat()}", token="t-view")
            sec = rep["sections"][0]
            assert st == 200 and sec["people"] == ["nadia"] and sec["days_used"] == 1 and sec["target"] == 99.5
            for lang in ("ar", "en"):
                f = await s.platform.reports.file(rep, "pdf", lang)
                assert f[:5] == b"%PDF-"
    asyncio.run(run())


def test_gate_page_in_arabic():
    from test_screens import ALLOWED, COLLECT, browser_or_skip
    pw = browser_or_skip()

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            st_ = s.store
            d0 = (datetime.now(st_.tz) - timedelta(days=3)).date()
            start = midnight(st_, d0)
            now_min = int(datetime.now(st_.tz).timestamp() * 1000) // MIN * MIN
            await st_.run(fill, st_, start, (now_min - start) // MIN, {i: "down" for i in range(1500, 1520)})
            await st_.run(st_.add_usage, [(d0.isoformat(), "omar", 4, 1, start + 3600_000, start + 3700_000)])
            await s.call("PUT", "/api/pilot", token="t-admin", body={"start": d0.isoformat(), "days": 30})
            b = await p.chromium.launch()
            pg = await b.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-admin&lang=ar#pilot-gate")
            await pg.wait_for_selector("#gate-days tbody tr")
            assert await pg.inner_text("#gate-status") == "متأخرة"           # days without use so far
            assert "[data-outage='down']" and await pg.locator("#outages [data-outage='down']").count() == 1
            left = {t for t in await pg.evaluate(COLLECT) if not ALLOWED.match(t)}
            assert left == set(), f"English left on the Gate 2 page: {left}"
            await pg.screenshot(path="/tmp/gate-ar.png", full_page=True)
            await b.close()
            assert errors == [], errors
    asyncio.run(run())
