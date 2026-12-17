"""Production (roadmap step 4.2): OEE, downtime with reasons, and the shift logbook.

One shift worked out by hand (06:00-14:00, 100 units a minute against a nameplate of 120):
- a 20-minute breakdown;
- a 30-minute break;
- a one-minute minor stop (a speed loss, not downtime);
- 30 minutes stopped at the end, never coded;
- 1 % rejects.

Before the break is coded it counts as downtime. Once coded "break" it comes off the planned time. Every figure is
checked against the hand calculation.

Also checked:
- the logbook: an entry, an issue carried to the next shift and closed there, the handover signed once, the shift's
  summary;
- roles and checks.

Run from the repository root:  python -m pytest platform/tests/test_production.py -q
"""
import asyncio
from datetime import datetime, timedelta

from test_alarms import Stack, iso  # noqa: F401  (puts platform/ on sys.path)

LINE = {"line_id": "line-1", "name": "Bottling line 1", "name_ar": "خط التعبئة 1", "unit": "bottles", "ideal_rate": 120, "micro_stop_s": 120,
        "running_tag": "l1.running", "total_tag": "l1.count", "reject_tag": "l1.rejects",
        "shifts": [{"name": "Morning", "name_ar": "الصباحية", "from": "06:00", "to": "14:00"}, {"name": "Evening", "name_ar": "المسائية", "from": "14:00", "to": "22:00"}]}
STOPS = [("08:00", "08:20", "breakdown-mechanical"), ("10:00", "10:30", "break"), ("11:00", "11:01", None), ("13:30", "14:00", None)]


def at(day, hhmm, tz):
    h, m = map(int, hhmm.split(":"))
    return int(datetime(day.year, day.month, day.day, h, m, tzinfo=tz).timestamp() * 1000)


async def shift(s):
    for t, dt in (("l1.running", "bool"), ("l1.count", "float"), ("l1.rejects", "float")):
        await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, NULL) ON CONFLICT (tag_id) DO NOTHING", (t, dt))
    tz = s.store.tz
    day = (datetime.now(tz) - timedelta(days=1)).date()
    f, t = at(day, "06:00", tz), at(day, "14:00", tz)
    stops = [(at(day, a, tz), at(day, b, tz)) for a, b, _ in STOPS]
    rows = [{"t": "l1.running", "v": False, "q": 192, "ts": iso(f - 3_600_000), "rx": iso(f - 3_600_000)},
            {"t": "l1.count", "v": 5000.0, "q": 192, "ts": iso(f - 3_600_000), "rx": iso(f - 3_600_000)},
            {"t": "l1.rejects", "v": 40.0, "q": 192, "ts": iso(f - 3_600_000), "rx": iso(f - 3_600_000)}]
    count, rej, running = 5000.0, 40.0, None
    for ms in range(f, t + 1, 60_000):              # minute by minute
        on = ms < t and not any(a <= ms < b for a, b in stops)
        if on != running:
            rows.append({"t": "l1.running", "v": on, "q": 192, "ts": iso(ms), "rx": iso(ms)})
            running = on
        rows += [{"t": "l1.count", "v": count, "q": 192, "ts": iso(ms), "rx": iso(ms)}, {"t": "l1.rejects", "v": rej, "q": 192, "ts": iso(ms), "rx": iso(ms)}]
        if on:
            count += 100
            rej += 1
    await s.store.run(s.store.write_values, rows)
    await s.store.run(s.store.flush_rollups)
    return day, stops


async def scenario_setup(s):
    """The shift above, the line defined, the breakdown and the break coded, a security area, a note and an open issue."""
    day, stops = await shift(s)
    await s.call("PUT", "/api/production/lines/line-1", body=LINE)
    for (a, _b), (_, _, code) in zip(stops, STOPS):
        if code:
            await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": a, "code": code})
    await s.call("PUT", "/api/production/settings", body={"areas": [{"area_id": "security", "name": "Security", "name_ar": "الأمن",
                                                                     "shifts": [{"name": "Day", "name_ar": "النهارية", "from": "07:00", "to": "19:00"},
                                                                                {"name": "Night", "name_ar": "الليلية", "from": "19:00", "to": "07:00"}]}]})
    await s.call("POST", "/api/logbook-entries", token="t-op", body={"area": "line-1", "date": str(day), "shift": "Morning", "text": "تسريب بسيط عند فوهة التعبئة 4", "issue": True})
    return day, stops


def test_oee_of_a_shift_by_hand_and_the_reasons():
    async def scenario():
        async with Stack() as s:
            day, stops = await shift(s)
            assert (await s.call("PUT", "/api/production/lines/line-1", token="t-op", body=LINE))[0] == 403
            st, ln = await s.call("PUT", "/api/production/lines/line-1", body=LINE)
            assert st == 200, ln
            st, st_ = await s.call("GET", f"/api/production/lines/line-1/stops?from={day}&to={day + timedelta(days=1)}", token="t-view")
            # the whole day: stood from 05:00 until the shift started, and from 13:30 to midnight
            assert [x["seconds"] for x in st_["stops"]] == [3600, 1200, 1800, 37800] and all(x["code"] == "uncoded" for x in st_["stops"])
            st, allst = await s.call("GET", f"/api/production/lines/line-1/stops?from={day}&to={day + timedelta(days=1)}&all=1", token="t-view")
            assert [x["micro"] for x in allst["stops"]] == [False, False, False, True, False]
            # nothing coded: the break is downtime. run = 480 - 20 - 30 - 1 - 30 = 399 min of making at 100/min
            st, o = await s.call("GET", f"/api/production/lines/line-1/oee?from={day}&to={day + timedelta(days=1)}", token="t-view")
            m = next(x for x in o["shifts"] if x["name"] == "Morning")
            assert m["total"] == 39900 and m["reject"] == 399 and m["good"] == 39501
            assert m["planned_s"] == 480 * 60 and m["downtime_s"] == 80 * 60 and m["run_s"] == 400 * 60
            assert abs(m["availability"] - 400 / 480) < 1e-6 and abs(m["performance"] - 0.5 * 39900 / 24000) < 1e-6 and abs(m["quality"] - 0.99) < 1e-6
            assert m["stops"] == 3 and m["micro_stops"] == 1 and m["uncoded"] == 3
            # the operator codes the stops: the break is planned
            for (a, b), (_, _, code) in zip(stops, STOPS):
                if code:
                    st, c = await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": a, "code": code, "note": "from the tally sheet"})
                    assert st == 200, c
            assert (await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-view", body={"start_ms": stops[0][0], "code": "break"}))[0] == 403
            assert (await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": stops[0][0] + 5000, "code": "break"}))[0] == 404
            assert (await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": stops[0][0], "code": "nope"}))[0] == 400
            st, o = await s.call("GET", f"/api/production/lines/line-1/oee?from={day}&to={day + timedelta(days=1)}", token="t-view")
            m = next(x for x in o["shifts"] if x["name"] == "Morning")
            a, p, q = 400 / 450, 0.5 * 39900 / 24000, 0.99
            assert m["planned_s"] == 450 * 60 and m["downtime_s"] == 50 * 60 and abs(m["availability"] - a) < 1e-6
            assert abs(m["oee"] - a * p * q) < 1e-6 and abs(m["oee"] - 39501 * 0.5 / (450 * 60)) < 1e-6        # = good × ideal cycle / planned time
            ev = next(x for x in o["shifts"] if x["name"] == "Evening")
            assert ev["total"] == 0 and ev["availability"] == 0                        # the line stood all evening, uncoded
            L = {x["code"]: x for x in o["losses"]}
            assert L["break"]["planned"] and L["breakdown-mechanical"]["seconds"] == 1200 and L["micro"]["count"] == 1 and L["uncoded"]["count"] >= 2
            assert o["days"][0]["total"] == 39900
            for bad in ({**LINE, "running_tag": None}, {**LINE, "ideal_rate": 0}, {**LINE, "shifts": []}, {**LINE, "good_tag": "x"},
                        {**LINE, "shifts": [{"name": "A", "from": "25:00", "to": "06:00"}]}):
                assert (await s.call("PUT", "/api/production/lines/x", body=bad))[0] == 400, bad
    asyncio.run(scenario())


def test_the_shift_logbook_issue_carried_over_and_the_handover():
    async def scenario():
        async with Stack() as s:
            day, stops = await shift(s)
            await s.call("PUT", "/api/production/lines/line-1", body=LINE)
            assert (await s.call("PUT", "/api/production/settings", body={"areas": [{"area_id": "security", "name": "Security", "name_ar": "الأمن",
                                                                                      "shifts": [{"name": "Day", "from": "07:00", "to": "19:00"}, {"name": "Night", "from": "19:00", "to": "07:00"}]}]}))[0] == 200
            st, e = await s.call("POST", "/api/logbook-entries", token="t-op", body={"area": "line-1", "date": str(day), "shift": "Morning",
                                                                                      "text": "Filler nozzle 4 dripping; changed the gasket, watch it.", "issue": True})
            assert st == 201, e
            await s.call("POST", "/api/logbook-entries", token="t-op", body={"area": "line-1", "date": str(day), "shift": "Morning", "text": "Label roll changed at 12:10."})
            assert (await s.call("POST", "/api/logbook-entries", token="t-view", body={"area": "line-1", "text": "x"}))[0] == 403
            assert (await s.call("POST", "/api/logbook-entries", token="t-op", body={"area": "nowhere", "text": "x"}))[0] == 404
            st, v = await s.call("GET", f"/api/logbook/line-1?date={day}&shift=Morning", token="t-view")
            assert st == 200 and len(v["entries"]) == 2 and v["summary"]["production"]["total"] == 39900 and len(v["summary"]["stops"]) == 3
            assert v["next"] == {"date": str(day), "name": "Evening"} and v["signoff"] is None
            # the evening shift sees the open issue, signs the handover, closes the issue
            st, ev = await s.call("GET", f"/api/logbook/line-1?date={day}&shift=Evening", token="t-view")
            assert [x["entry_id"] for x in ev["carried"]] == [e["entry_id"]]
            st, sg = await s.call("POST", "/api/logbook/line-1/sign", token="t-op", body={"date": str(day), "shift": "Morning"})
            assert st == 200 and sg["signed_by"] == "op.sara"
            assert (await s.call("POST", "/api/logbook/line-1/sign", token="t-op", body={"date": str(day), "shift": "Morning"}))[0] == 409
            assert (await s.call("POST", f"/api/logbook-entries/{e['entry_id']}/close", token="t-op", body={"note": "No drip since 16:00."}))[0] == 200
            assert (await s.call("POST", f"/api/logbook-entries/{e['entry_id']}/close", token="t-op", body={}))[0] == 409
            st, ev = await s.call("GET", f"/api/logbook/line-1?date={day}&shift=Evening", token="t-view")
            assert ev["carried"][0]["closed"]["by"] == "op.sara"          # it was open all that evening; the record shows who closed it
            st, nxt = await s.call("GET", f"/api/logbook/line-1?date={day + timedelta(days=2)}&shift=Morning", token="t-view")
            assert nxt["carried"] == []
            st, sec = await s.call("GET", "/api/logbook/security", token="t-view")
            assert st == 200 and sec["area"]["name_ar"] == "الأمن" and "production" not in sec["summary"]
            await s.platform.production.load()
            assert len(s.platform.production.entries) == 2 and len(s.platform.production.signoffs) == 1
    asyncio.run(scenario())
