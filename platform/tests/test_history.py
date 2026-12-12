"""Calculated tags and history (roadmap step 1.3). The step's test: results equal a hand calculation — calculated
values, chains and quality; hourly, local-day, weekly and monthly aggregates worked out independently here — plus
duplicates, retention, the query API's limits, and the scale gate (1 year × 50,000 tags under 2 s) on PostgreSQL.

Run from the repository root:  python -m pytest platform/tests/test_history.py -q
"""
import asyncio
import json
import math
import os
import pathlib
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.calcs import Expression, ExprError  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

CAIRO = ZoneInfo("Africa/Cairo")
TOKENS = {"t-view": {"user": "viewer", "role": "viewer"}, "t-eng": {"user": "eng", "role": "engineer"}, "t-admin": {"user": "boss", "role": "admin"}}
TAGS = [("ps.p1.flow", "float", "m3/h"), ("ps.p1.head", "float", "m"), ("ps.p1.power", "float", "kW"), ("ps.p1.running", "bool", None),
        ("ps.p1.energy", "float", "kWh"), ("ps.p1.temp", "float", "°C")]


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


class Stack:
    def __init__(self, db: str = "sqlite://:memory:"):
        self.db = db
        self.seq = 0

    async def __aenter__(self):
        self.bus, self.store = InMemoryBus(), Store(self.db, tz="Africa/Cairo")
        await self.store.run(self.store._x, "INSERT INTO sites (site_id, name) VALUES ('ps', 'ps') ON CONFLICT (site_id) DO NOTHING")
        for t, dt, unit in TAGS:
            await self.store.run(self.store._x, """INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, ?)
                                                    ON CONFLICT (tag_id) DO NOTHING""", (t, dt, unit))
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set())
        await self.platform.start()
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS), host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        await self.platform.stop()
        self.store.close()

    async def call(self, method, path, token="t-eng", body=None):
        return await asyncio.to_thread(http, method, self.base + path, token, body)

    async def send(self, values, seq=None):
        """Publish a value batch as a connector would; wait until it is stored."""
        self.seq = seq or self.seq + 1
        before = self.platform.stats["batches"]
        self.bus.publish("opcare/v1/ps/data/plc", json.dumps({"spec": "1.0", "src": "plc", "boot": "b1", "seq": self.seq, "values": [
            {"t": t, "v": v, "q": q, "ts": iso(ts), "rx": iso(ts)} for t, v, q, ts in values]}))
        for _ in range(200):
            if self.platform.stats["batches"] > before and self.platform._queue.empty():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

    async def latest(self, tag):
        st, d = await self.call("GET", f"/api/calcs/{tag}", token="t-view")
        assert st == 200, d
        return d


# ===================================================================== expressions
def test_expressions_are_checked_before_they_run():
    e = Expression("{a.b} * 2 + max({c.d}, 1) if {a.b} > 0 else -1")
    assert e.inputs == ["a.b", "c.d"] and e.evaluate([3, 0.5]) == 7.0 and e.evaluate([-1, 9]) == -1.0
    assert Expression("{x.y} and not {z.w}").evaluate([True, False]) == 1.0
    assert Expression("clamp({x.y}, 0, 10) + avg(1, 2, 3)").evaluate([42]) == 12.0
    for bad, why in (("__import__('os').system('id')", "unknown function"), ("{a.b}.real", "not allowed"), ("open('x')", "unknown function"),
                     ("{a.b} +", "not a valid expression"), ("lambda: 1", "not allowed"), ("[1, 2]", "not allowed"), ("'text'", "only numbers"),
                     ("{A.B}", "not a tag id"), ("{a.b", "not closed"), ("x + 1", "unknown"), ("max", "is a function"), ("", "empty")):
        with pytest.raises(ExprError) as exc:
            Expression(bad)
        assert why in str(exc.value), (bad, str(exc.value))
    with pytest.raises(OverflowError):
        Expression("{a.b} ** 1000").evaluate([10])          # floats only: overflows at once, never a huge integer


# ===================================================================== step 1.3 test, part 1: calculated tags
def test_calculated_tags_equal_hand_calculation():
    async def run():
        async with Stack() as s:
            t0 = ms(datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))
            await s.send([("ps.p1.flow", 180.0, 192, t0), ("ps.p1.head", 40.0, 192, t0), ("ps.p1.power", 25.0, 192, t0), ("ps.p1.running", True, 192, t0)])
            hyd = {"tag_id": "ps.p1.hydraulic-power", "name": "Hydraulic power", "unit": "kW",
                   "expression": "{ps.p1.flow} / 3600 * {ps.p1.head} * 1000 * 9.81 / 1000"}
            st, r = await s.call("POST", "/api/calcs", token="t-view", body=hyd)
            assert st == 403
            st, r = await s.call("POST", "/api/calcs", body=hyd)
            assert st == 201, r
            assert r["inputs"] == ["ps.p1.flow", "ps.p1.head"] and r["site"] == "ps" and r["q"] == 192
            assert math.isclose(r["v"], 180 * 40 * 9.81 / 3600)                                   # 19.62 kW, worked out at once
            st, r = await s.call("POST", "/api/calcs", body={"tag_id": "ps.p1.efficiency", "unit": "%",
                                                             "expression": "{ps.p1.hydraulic-power} / {ps.p1.power} * 100"})
            assert st == 201 and math.isclose(r["v"], 19.62 / 25 * 100)                          # a calc of a calc: 78.48 %
            st, r = await s.call("POST", "/api/calcs", body={"tag_id": "ps.p1.low-flow", "data_type": "bool",
                                                             "expression": "{ps.p1.running} and {ps.p1.flow} < 50"})
            assert st == 201 and r["v"] is False

            # new inputs: every result follows, in dependency order
            await s.send([("ps.p1.flow", 36.0, 192, t0 + 1000)])
            assert math.isclose((await s.latest("ps.p1.hydraulic-power"))["v"], 36 * 40 * 9.81 / 3600)       # 3.924
            assert math.isclose((await s.latest("ps.p1.efficiency"))["v"], 3.924 / 25 * 100)                # 15.696
            assert (await s.latest("ps.p1.low-flow"))["v"] is True
            await s.send([("ps.p1.power", 0.0, 192, t0 + 2000)])                                   # division by zero -> Bad
            eff = await s.latest("ps.p1.efficiency")
            assert eff["v"] is None and eff["q"] == 0 and eff["error"] == "division by zero"
            await s.send([("ps.p1.power", 20.0, 192, t0 + 3000), ("ps.p1.head", 41.0, 64, t0 + 3000)])  # Uncertain input
            hp = await s.latest("ps.p1.hydraulic-power")
            assert hp["q"] == 64 and math.isclose(hp["v"], 36 * 41 * 9.81 / 3600) and (await s.latest("ps.p1.efficiency"))["q"] == 64
            await s.send([("ps.p1.head", None, 0, t0 + 4000)])                                      # Bad input -> Bad result
            assert (await s.latest("ps.p1.hydraulic-power"))["q"] == 0 and (await s.latest("ps.p1.efficiency"))["q"] == 0
            await s.send([("ps.p1.head", 40.0, 192, t0 + 5000)])
            assert (await s.latest("ps.p1.efficiency"))["q"] == 192

            # every result is in history, like any tag
            st, h = await s.call("GET", f"/api/history?tags=ps.p1.efficiency&interval=raw&from={iso(t0 - 1)}&to={iso(t0 + 6000)}", token="t-view")
            got = [(p["v"], p["q"]) for p in h["series"][0]["points"]]
            assert [round(v, 4) if v is not None else None for v, _ in got] == [78.48, 15.696, None, round(36 * 41 * 9.81 / 3600 / 20 * 100, 4), None, round(3.924 / 20 * 100, 4)]
            assert [q for _, q in got] == [192, 192, 0, 64, 0, 192]
            st, tags = await s.call("GET", "/api/tags?q=ps.p1.eff", token="t-view")
            assert tags[0]["source_id"] == "calc" and tags[0]["unit"] == "%"

            # preview, refused definitions
            st, r = await s.call("POST", "/api/calcs-check", body={"expression": "{ps.p1.flow} * 2"})
            assert r["ok"] and r["v"] == 72.0 and r["inputs"][0]["tag_id"] == "ps.p1.flow"
            for body, code, part in (({"tag_id": "ps.p1.x", "expression": "{ps.p1.nope} + 1"}, 422, "not configured"),
                                     ({"tag_id": "ps.p1.x", "expression": "{ps.p1.x} + 1"}, 422, "itself"),
                                     ({"tag_id": "ps.p1.x", "expression": "{ps.p1.flow} +"}, 422, "not a valid expression"),
                                     ({"tag_id": "ps.p1.x", "expression": "2 + 2"}, 422, "at least one tag"),
                                     ({"tag_id": "ps.p1.flow", "expression": "{ps.p1.head}"}, 409, "tag of source plc"),
                                     ({"tag_id": "ps.p1.efficiency", "expression": "{ps.p1.head}"}, 409, "already exists"),
                                     ({"tag_id": "PS.X", "expression": "{ps.p1.head}"}, 422, "tag_id")):
                st, r = await s.call("POST", "/api/calcs", body=body)
                assert st == code and part in r["error"]["message"], (body, st, r)
            st, r = await s.call("PUT", "/api/calcs/ps.p1.hydraulic-power", body={"expression": "{ps.p1.efficiency} + 1"})
            assert st == 422 and "loop" in r["error"]["message"]
            st, r = await s.call("DELETE", "/api/calcs/ps.p1.hydraulic-power", token="t-admin")
            assert st == 409 and "ps.p1.efficiency" in r["error"]["message"]
            st, _ = await s.call("DELETE", "/api/calcs/ps.p1.low-flow", token="t-eng")
            assert st == 403
            st, _ = await s.call("DELETE", "/api/calcs/ps.p1.low-flow", token="t-admin")
            assert st == 200
            # a change of definition is worked out at once
            st, r = await s.call("PUT", "/api/calcs/ps.p1.efficiency", body={"expression": "{ps.p1.hydraulic-power} / {ps.p1.power}", "unit": ""})
            assert st == 200 and math.isclose(r["v"], 3.924 / 20) and r["unit"] is None

            # backfill: a calculation added later is worked out over the stored history of its inputs
            st, r = await s.call("POST", "/api/calcs", body={"tag_id": "ps.p1.flow-ls", "unit": "l/s", "expression": "{ps.p1.flow} / 3.6",
                                                             "backfill_days": 3650})
            assert st == 201 and r["backfilled"] == 2
            st, h = await s.call("GET", f"/api/history?tags=ps.p1.flow-ls&interval=raw&from={iso(t0 - 1)}&to={iso(t0 + 9000)}", token="t-view")
            assert [round(p["v"], 6) for p in h["series"][0]["points"]] == [50.0, 10.0]
            st, audit = await s.call("GET", "/api/audit", token="t-admin")
            assert {"calcs.create", "calcs.update", "calcs.delete"} <= {a["action"] for a in audit}
            # calculations come back after a restart
            await s.platform.stop()
            await s.platform.start()
            await s.send([("ps.p1.flow", 72.0, 192, t0 + 10000)])
            assert math.isclose((await s.latest("ps.p1.flow-ls"))["v"], 20.0)
    asyncio.run(run())


# ===================================================================== step 1.3 test, part 2: aggregates
def hand(raw, key):
    """Expected aggregates, worked out from the raw list: {bucket: (count, sum, min, max, first, last)}."""
    g = defaultdict(list)
    for ts, v, q in raw:
        if q >= 192:
            g[key(ts)].append((ts, v))
    out = {}
    for b, vals in g.items():
        vals.sort()
        vs = [v for _, v in vals]
        out[b] = (len(vs), sum(vs), min(vs), max(vs), vs[0], vs[-1])
    return out


def test_aggregates_equal_hand_calculation():
    async def run():
        async with Stack() as s:
            # two days every 10 min across a Cairo midnight (22:00 UTC), with a Bad value and a gap
            start = ms(datetime(2026, 11, 2, 20, 0, tzinfo=timezone.utc))
            raw = []
            for i in range(2 * 144):
                ts = start + i * 600000
                if 30 <= i < 36:
                    continue                                                      # an hour without values
                raw.append((ts, round(20 + 5 * math.sin(i / 7) + (i % 5) * 0.37, 3), 0 if i == 50 else 192))
            for i in range(0, len(raw), 40):
                await s.send([("ps.p1.temp", v, q, ts) for ts, v, q in raw[i:i + 40]])
            # a replayed batch and an integrity snapshot: stored once, counted once
            await s.send([("ps.p1.temp", v, q, ts) for ts, v, q in raw[:40]], seq=1)
            await s.send([("ps.p1.temp", raw[-1][1], 192, raw[-1][0])])
            # a value that arrives late (store-and-forward), older than the newest: counted
            late = (start + 30 * 600000 + 1000, 99.5, 192)
            await s.send([("ps.p1.temp", late[1], late[2], late[0])])
            raw.append(late)

            def check(res, expected, aggs=("count", "sum", "min", "max", "first", "last")):
                pts = {p["t"]: p for p in res["series"][0]["points"]}
                assert set(pts) == {iso(b) for b in expected}, (sorted(pts), sorted(iso(b) for b in expected))
                for b, (n, sm, mn, mx, fv, lv) in expected.items():
                    p = pts[iso(b)]
                    for k, want in zip(("count", "sum", "min", "max", "first", "last"), (n, sm, mn, mx, fv, lv)):
                        if k in aggs:
                            assert math.isclose(p[k], want, rel_tol=1e-9, abs_tol=1e-9), (iso(b), k, p[k], want)
                    if "avg" in p:
                        assert math.isclose(p["avg"], sm / n)

            q = f"tags=ps.p1.temp&from={iso(start)}&to={iso(start + 2 * 86400000)}&agg=avg,count,sum,min,max,first,last"
            st, res = await s.call("GET", f"/api/history?{q}&interval=1h", token="t-view")
            assert st == 200 and res["source"] == "rollup_1h" and res["timezone"] == "Africa/Cairo"
            check(res, hand(raw, lambda ts: ts - ts % 3600000))
            st, res = await s.call("GET", f"/api/history?{q}&interval=3h", token="t-view")      # from local midnight
            def three_hours(ts):
                local = datetime.fromtimestamp(ts / 1000, CAIRO)
                mid = datetime(local.year, local.month, local.day, tzinfo=CAIRO)
                return ms(mid) + (ts - ms(mid)) // 10800000 * 10800000
            check(res, hand(raw, three_hours))
            st, res = await s.call("GET", f"/api/history?{q}&interval=1d", token="t-view")
            assert res["source"] == "rollup_1d"
            def local_day(ts):
                local = datetime.fromtimestamp(ts / 1000, CAIRO)
                return ms(datetime(local.year, local.month, local.day, tzinfo=CAIRO))
            check(res, hand(raw, local_day))
            assert res["series"][0]["points"][0]["t"] == "2026-11-01T22:00:00.000Z"          # Cairo midnight of 2 Nov, UTC+2
            st, res = await s.call("GET", f"/api/history?{q}&interval=30m", token="t-view")
            assert res["source"] == "raw"
            check(res, hand(raw, lambda ts: ts - ts % 1800000))
            st, res = await s.call("GET", f"/api/history?tags=ps.p1.temp&from={iso(start)}&to={iso(start + 2 * 86400000)}&max_points=60", token="t-view")
            assert res["interval"] == "1h" and res["aggregates"] == ["avg", "min", "max"]

            # a counter: delta per local day is the increase, including across the day boundary
            e0 = ms(datetime(2026, 11, 1, 0, 0, tzinfo=CAIRO))
            energy, total = [], 1000.0
            for i in range(45 * 4):                                                 # every 6 h for 45 days
                total += 10 + (i % 7)
                energy.append((e0 + i * 21600000 + 60000, total, 192))
            await s.store.run(s.store.write_values, [{"t": "ps.p1.energy", "v": v, "q": q, "ts": iso(ts), "rx": iso(ts)} for ts, v, q in energy])
            qe = f"tags=ps.p1.energy&from={iso(e0)}&to={iso(e0 + 45 * 86400000)}&agg=delta,last,count"
            for interval, key in (("1d", local_day),
                                  ("1w", lambda ts: ms(datetime.combine(datetime.fromtimestamp(ts / 1000, CAIRO).date()
                                                                       - timedelta(days=datetime.fromtimestamp(ts / 1000, CAIRO).weekday()),
                                                                       datetime.min.time(), tzinfo=CAIRO))),
                                  ("1mo", lambda ts: ms(datetime.fromtimestamp(ts / 1000, CAIRO).replace(day=1, hour=0, minute=0, second=0, microsecond=0))),
                                  ("7d", lambda ts: ms(datetime.combine(datetime(2026, 11, 1).date() + timedelta(days=(datetime.fromtimestamp(ts / 1000, CAIRO).date()
                                                                       - datetime(2026, 11, 1).date()).days // 7 * 7), datetime.min.time(), tzinfo=CAIRO)))):
                st, res = await s.call("GET", f"/api/history?{qe}&interval={interval}", token="t-view")
                exp = hand(energy, key)
                pts = res["series"][0]["points"]
                assert [p["t"] for p in pts] == [iso(b) for b in sorted(exp)], interval
                prev = None
                for p, b in zip(pts, sorted(exp)):
                    n, _, _, _, fv, lv = exp[b]
                    assert p["count"] == n and p["last"] == lv
                    assert math.isclose(p["delta"], lv - (prev if prev is not None else fv)), (interval, p)
                    prev = lv
            st, res = await s.call("GET", f"/api/history?{qe}&interval=1mo", token="t-view")
            assert [p["t"] for p in res["series"][0]["points"]] == ["2026-10-31T22:00:00.000Z", "2026-11-30T22:00:00.000Z"]

            # CSV and the limits of the API
            import urllib.request
            req = urllib.request.Request(f"{s.base}/api/history?{qe}&interval=1mo&format=csv", headers={"Authorization": "Bearer t-view"})
            text = (await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())).decode()
            assert text.splitlines()[0] == "tag_id,time,delta,last,count,unit" and text.splitlines()[1].startswith("ps.p1.energy,2026-10-31T22:00:00.000Z,")
            for path, code in ((f"/api/history?tags=ps.p1.temp&from={iso(start)}&to={iso(start + 60 * 86400000)}&interval=5m", 422),
                               (f"/api/history?tags=ps.p1.temp&interval=7x", 400), (f"/api/history?tags=ps.p1.temp&agg=median", 400),
                               ("/api/history?tags=", 400), (f"/api/history?tags=ps.p1.temp&interval=90m", 400),
                               (f"/api/history?tags=ps.p1.temp&from={iso(start)}&to={iso(start - 1)}", 400)):
                st, r = await s.call("GET", path, token="t-view")
                assert st == code, (path, st, r)
    asyncio.run(run())


def test_daily_retention_is_exact_at_any_time_of_day(monkeypatch):
    """A local day goes as soon as all of it is older than the limit: just after midnight, and on 23- and 25-hour days."""
    import daq_platform.store as store_mod
    for tz, clock in (("Africa/Cairo", datetime(2026, 12, 13, 0, 30)), ("Africa/Cairo", datetime(2026, 12, 13, 23, 59)),
                      ("Africa/Cairo", datetime(2026, 7, 10, 0, 10)), ("Europe/Berlin", datetime(2026, 4, 2, 0, 5)),
                      ("Europe/Berlin", datetime(2026, 11, 2, 12, 0))):
        zone = ZoneInfo(tz)
        st = Store("sqlite://:memory:", tz=tz)
        now = clock.replace(tzinfo=zone)
        days = [now.date() - timedelta(days=k) for k in range(12)]
        starts = [int(datetime.combine(d, datetime.min.time(), tzinfo=zone).timestamp() * 1000) for d in days]
        for b in starts:
            st._x("INSERT INTO rollup_1d (tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v) VALUES ('a', ?, 1, 1, 1, 1, ?, 1, ?, 1)", (b, b, b))
        monkeypatch.setattr(store_mod, "now_ms", lambda: int(now.timestamp() * 1000))
        st.retention(0, 0, 5, False)
        kept = {r[0] for r in st._q("SELECT bucket_ms FROM rollup_1d")}
        limit = datetime.fromtimestamp(now.timestamp() - 5 * 86400, zone)            # retention days are 24-hour days
        for d, b in zip(days, starts):
            end = datetime.combine(d + timedelta(days=1), datetime.min.time(), tzinfo=zone)
            assert (b in kept) == (end > limit), (tz, clock, d)        # kept exactly while part of the day is inside the limit
        st.close()


def test_retention_settings():
    async def run():
        async with Stack() as s:
            now = int(time.time() * 1000)
            vals = [{"t": "ps.p1.temp", "v": float(d), "q": 192, "ts": iso(now - d * 86400000 + 60000), "rx": iso(now)} for d in range(6, -1, -1)]
            await s.store.run(s.store.write_values, vals)
            st, cur = await s.call("GET", "/api/history-settings", token="t-view")
            assert cur == {"raw_days": 730, "hourly_days": 1825, "daily_days": 0, "timezone": "Africa/Cairo", "timescale": False}
            st, _ = await s.call("PUT", "/api/history-settings", token="t-eng", body={"raw_days": 1})
            assert st == 403
            st, r = await s.call("PUT", "/api/history-settings", token="t-admin", body={"raw_days": 5, "hourly_days": 2})
            assert st == 422 and "hourly_days" in r["error"]["message"]
            st, r = await s.call("PUT", "/api/history-settings", token="t-admin", body={"raw_days": -1})
            assert st == 422
            st, r = await s.call("PUT", "/api/history-settings", token="t-admin", body={"raw_days": 2, "hourly_days": 4, "daily_days": 5})
            assert st == 200 and r["raw_days"] == 2 and r["deleted"] == {"readings": 4, "rollup_1h": 2, "rollup_1d": 1}, r
            frm = iso(now - 30 * 86400000)
            st, res = await s.call("GET", f"/api/history?tags=ps.p1.temp&interval=raw&from={frm}&to={iso(now + 120000)}", token="t-view")
            assert [p["v"] for p in res["series"][0]["points"]] == [2.0, 1.0, 0.0]
            st, res = await s.call("GET", f"/api/history?tags=ps.p1.temp&interval=1h&agg=last&from={frm}&to={iso(now + 120000)}", token="t-view")
            assert [p["last"] for p in res["series"][0]["points"]] == [4.0, 3.0, 2.0, 1.0, 0.0]
            st, res = await s.call("GET", f"/api/history?tags=ps.p1.temp&interval=1d&agg=last&from={frm}&to={iso(now + 120000)}", token="t-view")
            assert len(res["series"][0]["points"]) in (5, 6)                         # 5 days kept (local days)
            assert (await s.call("GET", "/api/history-settings", token="t-view"))[1]["raw_days"] == 2
    asyncio.run(run())


# ===================================================================== step 1.3 test, part 3: the scale gate
def test_one_year_of_fifty_thousand_tags_under_two_seconds():
    """A store holding a year of history for 50,000 tags (local-day rollups for all of them, hours for 1,000, raw values
    for 10): year-long queries answer in under 2 s. Runs on PostgreSQL (CI: TimescaleDB), where the data is generated
    in the database."""
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn or not os.environ.get("OPCARE_TEST_SCALE"):
        pytest.skip("set OPCARE_TEST_PG_DSN and OPCARE_TEST_SCALE=1 (CI runs this against PostgreSQL + TimescaleDB)")
    pytest.importorskip("psycopg")

    async def run():
        store = Store(dsn, tz="Africa/Cairo")
        try:
            end = ms(datetime.now(CAIRO).replace(hour=0, minute=0, second=0, microsecond=0))
            day0 = end - 365 * 86400000
            t = time.perf_counter()
            for sql in ("DELETE FROM rollup_1d WHERE tag_id LIKE 'scale.%%'", "DELETE FROM rollup_1h WHERE tag_id LIKE 'scale.%%'",
                        "DELETE FROM readings WHERE tag_id LIKE 'scale.%%'", "DELETE FROM tags WHERE tag_id LIKE 'scale.%%'",
                        "INSERT INTO sites (site_id, name) VALUES ('scale', 'scale') ON CONFLICT (site_id) DO NOTHING",
                        """INSERT INTO tags (tag_id, source_id, site_id, data_type, unit)
                           SELECT 'scale.m' || lpad(g::text, 5, '0') || '.kw', 'scale', 'scale', 'float', 'kW' FROM generate_series(1, 50000) g""",
                        f"""INSERT INTO rollup_1d (tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v)
                            SELECT 'scale.m' || lpad(g::text, 5, '0') || '.kw', {day0}::bigint + d::bigint * 86400000, 1440, 1440 * (50 + mod(g, 50) + mod(d, 7)),
                                   40 + mod(g, 50), 60 + mod(g, 50) + mod(d, 7), {day0}::bigint + d::bigint * 86400000, 50, {day0}::bigint + d::bigint * 86400000 + 86340000, 55
                            FROM generate_series(1, 50000) g, generate_series(0, 364) d""",
                        f"""INSERT INTO rollup_1h (tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v)
                            SELECT 'scale.m' || lpad(g::text, 5, '0') || '.kw', {day0}::bigint + h::bigint * 3600000, 60, 60 * (50 + mod(h, 24)),
                                   40, 70, {day0}::bigint + h::bigint * 3600000, 50, {day0}::bigint + h::bigint * 3600000 + 3540000, 55
                            FROM generate_series(1, 1000) g, generate_series(0, 8759) h""",
                        f"""INSERT INTO readings (tag_id, ts_ms, v_num, q)
                            SELECT 'scale.m' || lpad(g::text, 5, '0') || '.kw', {end}::bigint - 31::bigint * 86400000 + s::bigint * 10000, 50 + (mod(s, 360)) / 36.0, 192
                            FROM generate_series(1, 10) g, generate_series(0, 31 * 8640 - 1) s""",
                        "ANALYZE rollup_1d", "ANALYZE rollup_1h", "ANALYZE readings"):
                await store.run(store._x, sql)
            print(f"\n  generated 50,000 tags × 365 days (+ 8.76 M hours, 2.7 M raw values) in {time.perf_counter() - t:.0f} s")
            from daq_platform.history import HistoryService
            hs = HistoryService(store)
            tag = lambda i: f"scale.m{i:05d}.kw"                                    # noqa: E731
            year = {"from": iso(day0), "to": iso(end)}
            cases = [("1 tag, 1 year, daily", {"tags": tag(1), "interval": "1d"}, 1, 365),
                     ("1 tag, 1 year, auto (1000 points)", {"tags": tag(2)}, 1, None),
                     ("1 tag, 1 year, hourly (8,760 points)", {"tags": tag(3), "interval": "1h", "max_points": 10000}, 1, 8760),
                     ("100 tags, 1 year, daily avg / max", {"tags": ",".join(tag(i) for i in range(1, 101)), "interval": "1d"}, 100, 365),
                     ("1,000 tags, 1 year, monthly energy", {"tags": ",".join(tag(i) for i in range(49001, 50001)), "interval": "1mo", "agg": "sum,delta"}, 1000, None),
                     ("10 tags, 31 days of raw values, 1-hour buckets", {"tags": ",".join(tag(i) for i in range(1, 11)), "interval": "1h",
                                                                         "from": iso(end - 31 * 86400000), "to": iso(end)}, 10, None)]
            for name, qp, n_tags, n_points in cases:
                q = {**year, **qp}
                t = time.perf_counter()
                res = await hs.query(q)
                took = time.perf_counter() - t
                print(f"  {name}: {took * 1000:.0f} ms ({res['source']}, {sum(len(s['points']) for s in res['series']):,} values)")
                assert len(res["series"]) == n_tags and all(s["points"] for s in res["series"]), name
                if n_points:
                    assert len(res["series"][0]["points"]) == n_points, (name, len(res["series"][0]["points"]))
                assert took < 2.0, f"{name} took {took:.2f} s"
        finally:
            for sql in ("DELETE FROM rollup_1d WHERE tag_id LIKE 'scale.%%'", "DELETE FROM rollup_1h WHERE tag_id LIKE 'scale.%%'",
                        "DELETE FROM readings WHERE tag_id LIKE 'scale.%%'", "DELETE FROM tags WHERE tag_id LIKE 'scale.%%'"):
                await store.run(store._x, sql)
            store.close()
    asyncio.run(run())


def test_history_on_postgres():
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set OPCARE_TEST_PG_DSN (CI runs this against PostgreSQL + TimescaleDB)")
    pytest.importorskip("psycopg")

    async def run():
        store = Store(dsn, tz="Africa/Cairo")
        try:
            for sql in ("DELETE FROM rollup_1d WHERE tag_id = 'pg.h.v'", "DELETE FROM rollup_1h WHERE tag_id = 'pg.h.v'", "DELETE FROM readings WHERE tag_id = 'pg.h.v'",
                        "DELETE FROM latest WHERE tag_id = 'pg.h.v'"):
                await store.run(store._x, sql)
            t0 = ms(datetime(2026, 11, 2, 21, 0, tzinfo=timezone.utc))
            vals = [{"t": "pg.h.v", "v": float(i), "q": 192, "ts": iso(t0 + i * 900000), "rx": iso(t0)} for i in range(16)]
            await store.run(store.write_values, vals)
            await store.run(store.write_values, vals[:5])                         # a replay: counted once
            from daq_platform.history import HistoryService
            res = await HistoryService(store).query({"tags": "pg.h.v", "from": iso(t0), "to": iso(t0 + 4 * 3600000), "interval": "1h", "agg": "count,sum,first,last"})
            assert [(p["count"], p["sum"], p["first"], p["last"]) for p in res["series"][0]["points"]] == [(4, 6.0, 0.0, 3.0), (4, 22.0, 4.0, 7.0), (4, 38.0, 8.0, 11.0), (4, 54.0, 12.0, 15.0)]
            res = await HistoryService(store).query({"tags": "pg.h.v", "from": iso(t0), "to": iso(t0 + 4 * 3600000), "interval": "1d", "agg": "count,sum"})
            assert [(p["t"], p["count"]) for p in res["series"][0]["points"]] == [("2026-11-01T22:00:00.000Z", 4), ("2026-11-02T22:00:00.000Z", 12)]
            res = await HistoryService(store).query({"tags": "pg.h.v", "from": iso(t0), "to": iso(t0 + 4 * 3600000), "interval": "30m", "agg": "count,first,last"})
            assert [(p["count"], p["first"], p["last"]) for p in res["series"][0]["points"]][:2] == [(2, 0.0, 1.0), (2, 2.0, 3.0)]
        finally:
            store.close()
    asyncio.run(run())


def test_screens_calculations_trends_and_retention_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            now = int(time.time() * 1000)
            # a day of hourly history for the trend, then current values
            await s.store.run(s.store.write_values, [{"t": "ps.p1.temp", "v": 20.0 + (h % 6), "q": 192, "ts": iso(now - h * 3600000 - 60000), "rx": iso(now)} for h in range(23, 0, -1)])
            await s.send([("ps.p1.flow", 180.0, 192, now), ("ps.p1.head", 40.0, 192, now), ("ps.p1.power", 25.0, 192, now), ("ps.p1.temp", 21.0, 192, now)])
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-admin")
            await pg.wait_for_selector("#tag-rows tr")

            # the trend of a tag over 24 hours: hourly averages with their min-max band
            await pg.click("#tag-rows tr:has-text('ps.p1.temp')")
            await pg.select_option("#d-range", "1440")
            await pg.wait_for_selector("#chart svg polygon")
            assert "5m averages" in (await pg.get_attribute("#chart", "aria-label"))      # 24 h within 400 points

            # a calculation: insert tags from the search, try it, save it
            await pg.goto(f"{s.base}/#calcs")
            await pg.wait_for_selector("#calc-new")
            await pg.click("#calc-new")
            await pg.fill("#calc-tag", "ps.p1.hydraulic-power")
            await pg.fill("#calc-name-in", "Hydraulic power")
            await pg.fill("#calc-unit", "kW")
            await pg.fill("#calc-tag-search", "p1.fl")
            await pg.click("[data-tag='ps.p1.flow']")
            assert await pg.input_value("#calc-expr") == "{ps.p1.flow}"
            await pg.fill("#calc-expr", "{ps.p1.flow} / 3600 * {ps.p1.head} * 9.81 +")
            await pg.click("#calc-preview")
            await pg.wait_for_selector("#calc-preview-out.error")
            await pg.fill("#calc-expr", "{ps.p1.flow} / 3600 * {ps.p1.head} * 9.81")
            await pg.click("#calc-preview")
            await pg.wait_for_selector("#calc-preview-out.ok-box")
            assert "= 19.62 kW" in await pg.inner_text("#calc-preview-out")
            await pg.click("#calc-save")
            await pg.wait_for_selector("#calc-name:has-text('Hydraulic power')")
            assert await pg.inner_text("#calc-value") == "19.62 kW"
            assert await pg.locator("[data-calc='ps.p1.hydraulic-power']").count() == 1
            # a chained one, refused first for a loop
            await pg.click("#calc-new")
            await pg.fill("#calc-tag", "ps.p1.efficiency")
            await pg.fill("#calc-unit", "%")
            await pg.fill("#calc-expr", "{ps.p1.efficiency} * 2")
            await pg.click("#calc-save")
            await pg.wait_for_selector("#calc-form-error")
            assert "itself" in await pg.inner_text("#calc-form-error")
            await pg.fill("#calc-expr", "{ps.p1.hydraulic-power} / {ps.p1.power} * 100")
            await pg.click("#calc-save")
            await pg.wait_for_selector("#calc-name:has-text('ps.p1.efficiency')")
            assert await pg.inner_text("#calc-value") == "78.48 %"
            # it follows its inputs
            await s.send([("ps.p1.power", 0.0, 192, now + 1000)])
            await pg.wait_for_selector("#calc-error", timeout=10000)
            assert "Division by zero" in await pg.inner_text("#calc-error")

            # history retention on the Admin page
            await pg.click("#tab-admin")
            await pg.wait_for_selector("#history-form")
            await pg.fill("#hs-raw_days", "400")
            await pg.click("#save-history")
            await pg.wait_for_selector("#toast:has-text('History retention saved')")
            await pg.fill("#hs-hourly_days", "100")
            await pg.click("#save-history")
            await pg.wait_for_selector("#history-error")
            assert (await s.call("GET", "/api/history-settings", token="t-view"))[1]["raw_days"] == 400
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())


def test_hosted_demo_calculations_and_trends(tmp_path):
    """The hosted demo (tools/demo/web/mock-backend.js, no server) offers the same calculations and history queries."""
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-assets")
            await pg.click("#view-calcs")
            await pg.wait_for_selector("#calc-new")
            await pg.click("#calc-new")
            await pg.fill("#calc-tag", "ss-giza.mcc01.incomer.apparent-power")
            await pg.fill("#calc-unit", "kVA")
            await pg.fill("#calc-expr", "sqrt({ss-giza.mcc01.incomer.p-total} ** 2 + {ss-giza.mcc01.incomer.q-total} ** 2)")
            await pg.click("#calc-preview")
            await pg.wait_for_selector("#calc-preview-out.ok-box", timeout=15000)
            await pg.click("#calc-save")
            await pg.wait_for_selector("#calc-name:has-text('apparent-power')")
            v = await pg.inner_text("#calc-value")
            assert v.endswith("kVA") and float(v.split()[0]) > 0, v
            r = await pg.evaluate("""async () => { const t = sessionStorage.getItem('opcare-token');
                const res = await fetch('/api/history?tags=ss-giza.mcc01.incomer.p-total&minutes=60&interval=1m&agg=avg,count', {headers: {Authorization: 'Bearer ' + t}});
                return [res.status, (await res.json()).series[0].points.length]; }""")
            assert r[0] == 200 and r[1] >= 1, r
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
