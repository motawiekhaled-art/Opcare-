"""Alarms (roadmap step 2.1, ISA-18.2): conditions with deadband and delays, the alarm states, template rules that
cover every asset of a template, acknowledge / shelve / comment with roles, the journal, chattering and the alarm
figures, and the step's flood test: 1,000 alarms in a minute, none lost, the list and the API still quick.

Run from the repository root:  python -m pytest platform/tests/test_alarms.py -q
"""
import asyncio
import json
import os
import pathlib
import sys
import time
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.alarms import Rule, isa_state  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.assets import AssetService  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

TOKENS = {"t-view": {"user": "viewer", "role": "viewer"}, "t-op": {"user": "op.sara", "role": "operator"},
          "t-eng": {"user": "eng", "role": "engineer"}, "t-admin": {"user": "boss", "role": "admin"}}
TAGS = [("ps.tank.level", "float", "%"), ("ps.p1.fault", "bool", None), ("ps.p2.fault", "bool", None), ("ps.p1.running", "bool", None),
        ("ps.p2.running", "bool", None), ("ps.p1.flow", "float", "m3/h"), ("ps.p2.flow", "float", "m3/h"), ("ps.p1.discharge-pressure", "float", "bar"),
        ("ps.p2.discharge-pressure", "float", "bar"), ("gate.barrier", "string", None), ("ps.chlorine", "float", "mg/l")]


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_conditions_deadband_and_states():
    hi = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "high", "limit": 80, "deadband": 5}})
    assert hi.condition(81, 192, False) is True and hi.condition(80, 192, False) is False
    assert hi.condition(76, 192, True) is True and hi.condition(74.9, 192, True) is False         # clears below 80 - 5
    assert hi.condition(90, 0, False) is None and hi.condition("x", 192, False) is None and hi.condition(True, 192, False) is None
    lo = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "low_low", "limit": 20, "deadband": 2}})
    assert lo.condition(19.9, 192, False) and lo.condition(21.9, 192, True) and not lo.condition(22.1, 192, True)
    eq = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "equals", "value": "forced"}})
    assert eq.condition("forced", 192, False) and not eq.condition("closed", 192, True)
    on = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "equals", "value": True}})
    assert on.condition(True, 192, False) and on.condition(1, 192, False) and not on.condition(False, 192, False)
    off = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "not_equals", "value": True}})
    assert off.condition(False, 192, False) and not off.condition(True, 192, False)
    bq = Rule({"rule_id": "x", "target": {"tag": "a"}, "condition": {"type": "bad_quality"}})
    assert bq.condition(None, 0, False) and bq.condition(3, 24, False) and not bq.condition(3, 192, True) and not bq.condition(3, 64, False)
    assert hi.text("Tank 1", "ps.tank.level", 83.25, "%") == "Tank 1: x"
    msg = Rule({"rule_id": "x", "name": "High level", "target": {"tag": "a"}, "condition": {"type": "high", "limit": 80}, "message": "{asset} level {value} {unit} above {limit}"})
    assert msg.text("Tank 1", "t", 83.25, "%") == "Tank 1 level 83.25 % above 80"
    assert [isa_state({"active": a, "acked": k}) for a, k in ((True, False), (True, True), (False, False), (False, True))] == \
        ["unack_active", "ack_active", "unack_rtn", "normal"]


class Stack:
    def __init__(self, db: str = "sqlite://:memory:"):
        self.db, self.seq = db, 0

    async def __aenter__(self):
        self.bus, self.store = InMemoryBus(), Store(self.db)
        await self.store.run(self.store._x, "INSERT INTO sites (site_id, name) VALUES ('ps', 'ps') ON CONFLICT (site_id) DO NOTHING")
        for t, dt, unit in TAGS:
            await self.store.run(self.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, ?) ON CONFLICT (tag_id) DO NOTHING",
                                 (t, dt, unit))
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

    async def send(self, values):
        self.seq += 1
        now = int(time.time() * 1000)
        before = self.platform.stats["batches"]
        self.bus.publish("opcare/v1/ps/data/plc", json.dumps({"spec": "1.0", "src": "plc", "boot": "b1", "seq": self.seq, "values": [
            {"t": t, "v": v, "q": q, "ts": iso(now), "rx": iso(now)} for t, v, q in values]}))
        for _ in range(300):
            if self.platform.stats["batches"] > before and self.platform._queue.empty():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

    async def alarms(self, token="t-view", **q):
        st, r = await self.call("GET", "/api/alarms?" + "&".join(f"{k}={v}" for k, v in q.items()), token=token)
        assert st == 200, r
        return {a["alarm_id"]: a for a in r["alarms"]}, r


def test_alarm_lifecycle_rules_roles_and_journal():
    async def run():
        async with Stack() as s:
            svc = AssetService(s.store)
            await svc.import_({"assets": [{"asset_id": "ps", "kind": "site", "name": "Pump station"}, {"asset_id": "booster", "kind": "area", "name": "Booster hall", "parent_id": "ps"}]}, "t")
            await svc.instantiate("centrifugal-pump", {"parent_id": "booster", "items": [{"name": "Pump P-1", "asset_id": "p1", "prefix": "ps.p1."},
                                                                                          {"name": "Pump P-2", "asset_id": "p2", "prefix": "ps.p2."}]}, "t")
            await s.send([("ps.tank.level", 40.0, 192), ("ps.p1.fault", False, 192), ("ps.p2.fault", False, 192), ("gate.barrier", "closed", 192)])
            rules = [
                {"rule_id": "tank-lo", "name": "Tank level low", "target": {"tag": "ps.tank.level"}, "condition": {"type": "low", "limit": 25, "deadband": 2},
                 "priority": "high", "message": "Tank level {value} {unit} below {limit} %"},
                {"rule_id": "tank-lolo", "name": "Tank level very low", "target": {"tag": "ps.tank.level"}, "condition": {"type": "low_low", "limit": 20}, "priority": "critical"},
                {"rule_id": "pump-trip", "name": "Pump tripped", "target": {"template": "centrifugal-pump", "role": "fault"}, "condition": {"type": "equals", "value": True},
                 "priority": "high"},
                {"rule_id": "gate-forced", "name": "Gate forced open", "target": {"tag": "gate.barrier"}, "condition": {"type": "equals", "value": "forced"},
                 "priority": "high", "on_delay_s": 2},
            ]
            st, _ = await s.call("POST", "/api/alarm-rules", token="t-op", body=rules[0])
            assert st == 403
            for r in rules:
                st, out = await s.call("POST", "/api/alarm-rules", body=r)
                assert st == 201, out
            assert out["tags"] == 1
            st, lst = await s.call("GET", "/api/alarm-rules", token="t-view")
            assert {r["rule_id"]: r["tags"] for r in lst["rules"]} == {"gate-forced": 1, "pump-trip": 2, "tank-lo": 1, "tank-lolo": 1}
            assert {r["rule_id"]: r["tags"] for r in lst["rules"]}["pump-trip"] == 2              # one template rule, both pumps
            for body, part in (({"rule_id": "x1", "target": {"tag": "nope"}, "condition": {"type": "high", "limit": 1}}, "not configured"),
                               ({"rule_id": "x1", "target": {"template": "centrifugal-pump", "role": "colour"}, "condition": {"type": "equals", "value": True}}, "no role"),
                               ({"rule_id": "x1", "target": {"tag": "ps.tank.level"}, "condition": {"type": "high"}}, "limit"),
                               ({"rule_id": "x1", "target": {"tag": "ps.tank.level"}, "condition": {"type": "spike", "limit": 1}}, "condition/type"),
                               ({"rule_id": "x1", "target": {"tag": "ps.tank.level"}, "condition": {"type": "high", "limit": 1}, "priority": "urgent"}, "priority")):
                st, r = await s.call("POST", "/api/alarm-rules", body=body)
                assert st == 422 and part in r["error"]["message"], (body, r)

            # low level: active, deadband, return to normal unacknowledged, acknowledged -> gone
            await s.send([("ps.tank.level", 24.0, 192)])
            al, res = await s.alarms()
            a = al["tank-lo|ps.tank.level"]
            assert a["state"] == "unack_active" and a["priority"] == "high" and a["message"] == "Tank level 24 % below 25 %" and a["unit"] == "%"
            assert res["summary"]["by_priority"]["high"] == {"active": 1, "unacked": 1}
            await s.send([("ps.tank.level", 26.5, 192)])                                    # inside the deadband: still active
            assert (await s.alarms())[0]["tank-lo|ps.tank.level"]["active"]
            await s.send([("ps.tank.level", 19.0, 192)])
            al, _ = await s.alarms()
            assert al["tank-lolo|ps.tank.level"]["priority"] == "critical" and list(al)[0] == "tank-lolo|ps.tank.level"   # critical first
            await s.send([("ps.tank.level", 30.0, 192)])
            al, _ = await s.alarms()
            assert al["tank-lo|ps.tank.level"]["state"] == "unack_rtn" and al["tank-lolo|ps.tank.level"]["state"] == "unack_rtn"
            st, _ = await s.call("POST", "/api/alarms-ack", token="t-view", body={"ids": ["tank-lo|ps.tank.level"]})
            assert st == 403
            st, r = await s.call("POST", "/api/alarms-ack", token="t-op", body={"ids": ["tank-lo|ps.tank.level"], "comment": "tanker on the way"})
            assert st == 200 and r == {"acknowledged": 1}
            al, _ = await s.alarms()
            assert "tank-lo|ps.tank.level" not in al and "tank-lolo|ps.tank.level" in al

            # template rule on both pumps; acknowledge while active -> ack_active, then clear -> normal
            await s.send([("ps.p1.fault", True, 192), ("ps.p2.fault", True, 192)])
            al, _ = await s.alarms()
            assert al["pump-trip|ps.p1.fault"]["asset_name"] == "Pump P-1" and al["pump-trip|ps.p1.fault"]["area"] == "Booster hall"
            assert al["pump-trip|ps.p2.fault"]["message"] == "Pump P-2: Pump tripped"
            st, r = await s.call("POST", "/api/alarms-ack", token="t-op", body={"all": True, "priority": "high"})
            assert r["acknowledged"] == 2
            assert (await s.alarms())[0]["pump-trip|ps.p1.fault"]["state"] == "ack_active"
            await s.send([("ps.p1.fault", False, 192)])
            al, _ = await s.alarms(asset="p2")
            assert list(al) == ["pump-trip|ps.p2.fault"]

            # an on-delay: the condition must hold for 2 s
            await s.send([("gate.barrier", "forced", 192)])
            assert "gate-forced|gate.barrier" not in (await s.alarms())[0]
            await s.send([("gate.barrier", "closed", 192)])                               # gone before the delay: nothing
            await asyncio.sleep(2.5)
            assert "gate-forced|gate.barrier" not in (await s.alarms())[0]
            await s.send([("gate.barrier", "forced", 192)])
            await asyncio.sleep(3.2)
            assert (await s.alarms())[0]["gate-forced|gate.barrier"]["state"] == "unack_active"

            # shelving: a reason, a limit, hidden from the list, back when unshelved
            aid = "gate-forced|gate.barrier"
            st, r = await s.call("POST", f"/api/alarms/{aid.replace('|', '%7C')}/shelve", token="t-op", body={"minutes": 30})
            assert st == 422 and "reason" in r["error"]["message"]
            st, r = await s.call("POST", "/api/alarms/tank-lolo%7Cps.tank.level/shelve", token="t-op", body={"minutes": 600, "reason": "sensor work"})
            assert st == 422 and "8 hours" in r["error"]["message"]
            st, r = await s.call("POST", f"/api/alarms/{aid.replace('|', '%7C')}/shelve", token="t-op", body={"minutes": 30, "reason": "barrier repair, guard posted"})
            assert st == 200 and r["shelved"] and r["shelved_by"] == "op.sara"
            al, res = await s.alarms()
            assert aid not in al and res["summary"]["shelved"] == 1
            assert aid in (await s.alarms(shelved="only"))[0]
            st, _ = await s.call("POST", f"/api/alarms/{aid.replace('|', '%7C')}/comment", token="t-op", body={"text": "contractor called"})
            assert st == 200
            st, r = await s.call("POST", f"/api/alarms/{aid.replace('|', '%7C')}/unshelve", token="t-op")
            assert st == 200 and not r["shelved"] and aid in (await s.alarms())[0]

            # the journal: every change, with who and why
            st, hist = await s.call("GET", "/api/alarm-history?alarm=" + aid.replace("|", "%7C"), token="t-view")
            assert [h["event"] for h in reversed(hist)] == ["active", "shelved", "comment", "unshelved"]
            assert hist[1]["comment"] == "contractor called" and hist[2]["comment"] == "30 min: barrier repair, guard posted"
            st, hist = await s.call("GET", "/api/alarm-history?alarm=tank-lo%7Cps.tank.level", token="t-view")
            assert [(h["event"], h["user"]) for h in reversed(hist)] == [("active", None), ("cleared", None), ("ack", "op.sara")]
            assert hist[0]["comment"] == "tanker on the way" and hist[-1]["value"] == 24.0

            # chattering and the figures
            for v in (True, False, True, False, True):
                await s.send([("ps.p1.fault", v, 192)])
            al, _ = await s.alarms()
            assert al["pump-trip|ps.p1.fault"]["chattering"] and al["pump-trip|ps.p1.fault"]["count"] == 3   # since it was last normal
            st, k = await s.call("GET", "/api/alarm-kpis?hours=1", token="t-view")
            assert k["activations"] == 8 and "pump-trip|ps.p1.fault" in k["chattering"] and k["top"][0]["alarm_id"] == "pump-trip|ps.p1.fault"
            assert k["top_rules"][0]["rule_id"] == "pump-trip" and set(k["priority_mix_pct"]) == {"critical", "high", "medium", "low"}

            # a disabled rule is out of service; a deleted rule takes its alarms with it; alarms survive a restart
            st, _ = await s.call("PUT", "/api/alarm-rules/tank-lolo", body={**rules[1], "enabled": False})
            assert st == 200 and "tank-lolo|ps.tank.level" not in (await s.alarms())[0]
            await s.platform.stop()
            await s.platform.start()
            assert "pump-trip|ps.p2.fault" in (await s.alarms())[0]
            st, _ = await s.call("DELETE", "/api/alarm-rules/pump-trip", token="t-eng")
            assert st == 200 and not any(a.startswith("pump-trip|") for a in (await s.alarms())[0])
            st, audit = await s.call("GET", "/api/audit", token="t-admin")
            assert {"alarm_rules.create", "alarm_rules.update", "alarm_rules.delete"} <= {a["action"] for a in audit}
    asyncio.run(run())


def test_flood_of_a_thousand_alarms_a_minute():
    """The step's test: 1,000 alarms in one minute (a site-wide event). Every activation is journaled, every alarm is
    in the list, the flood is detected, and the list API stays quick."""
    async def run():
        async with Stack() as s:
            n = 1000
            await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES " +
                              ", ".join(f"('ps.bin-{i:04d}.fill', 'plc', 'ps', 'float', '%')" for i in range(n)))
            svc = AssetService(s.store)
            await svc.import_({"assets": [{"asset_id": "ps", "kind": "site", "name": "Site"}, {"asset_id": "waste", "kind": "area", "name": "Waste", "parent_id": "ps"}] +
                               [{"asset_id": f"bin-{i:04d}", "kind": "equipment", "name": f"Bin {i}", "parent_id": "waste", "template": "waste-bin",
                                 "tags": [{"role": "fill_level", "tag_id": f"ps.bin-{i:04d}.fill"}]} for i in range(n)]}, "t")
            await s.send([(f"ps.bin-{i:04d}.fill", 40.0, 192) for i in range(n)])
            st, r = await s.call("POST", "/api/alarm-rules", body={"rule_id": "bin-full", "name": "Bin full", "priority": "low",
                                                                    "target": {"template": "waste-bin", "role": "fill_level"}, "condition": {"type": "high", "limit": 90, "deadband": 5}})
            assert st == 201 and r["tags"] == n
            t0 = time.time()
            per_tick = n // 60 + 1
            lag = []
            for k in range(0, n, per_tick):                           # ~17 alarms a second for a minute
                sent = time.time()
                await s.send([(f"ps.bin-{i:04d}.fill", 95.0, 192) for i in range(k, min(n, k + per_tick))])
                lag.append(time.time() - sent)
                await asyncio.sleep(max(0.0, t0 + (k // per_tick + 1) * 60 / (n / per_tick) - time.time()))
            took = time.time() - t0
            assert 50 < took < 75, took
            t1 = time.perf_counter()
            al, res = await s.alarms(limit=5000)
            api_s = time.perf_counter() - t1
            assert len(al) == n and res["summary"]["active"] == n and res["summary"]["flood"] and res["summary"]["rate_10min"] >= n
            assert api_s < 1.0, api_s
            st, hist = await s.call("GET", "/api/alarm-history?event=active&limit=5000", token="t-view")
            assert len(hist) == n and len({h["alarm_id"] for h in hist}) == n                # none lost, none doubled
            st, k = await s.call("GET", "/api/alarm-kpis?hours=1", token="t-view")
            assert k["activations"] >= n and k["per_10min_max"] >= n // 2 and k["flood_pct"] > 0   # the minute may straddle two 10-min periods
            assert max(lag) < 2.0, max(lag)                                                    # every batch handled within 2 s
            one = next(iter(al.values()))["tag_id"]                                                           # "all" honours every filter
            st, r = await s.call("POST", "/api/alarms-ack", token="t-op", body={"all": True, "tag": one})
            assert r["acknowledged"] == 1
            st, r = await s.call("POST", "/api/alarms-ack", token="t-op", body={"all": True, "rule": "no-such-rule"})
            assert r["acknowledged"] == 0
            st, r = await s.call("POST", "/api/alarms-ack", token="t-op", body={"all": True})
            assert r["acknowledged"] == n - 1
            print(f"\n  {n} alarms in {took:.0f} s; list API {api_s * 1000:.0f} ms; slowest batch {max(lag) * 1000:.0f} ms")
    asyncio.run(run())


def test_alarms_on_postgres():
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set OPCARE_TEST_PG_DSN (CI runs this against PostgreSQL + TimescaleDB)")
    pytest.importorskip("psycopg")

    async def run():
        async with Stack(dsn) as s:
            await s.store.run(s.store._x, "DELETE FROM alarm_rules")
            await s.store.run(s.store._x, "DELETE FROM alarm_state")
            await s.store.run(s.store._x, "DELETE FROM alarm_events WHERE rule_id = 'pg-cl-lo'")       # a re-used database
            await s.platform.alarms.rebuild()
            s.platform.alarms.alarms.clear()
            await s.send([("ps.chlorine", 0.8, 192)])
            st, r = await s.call("POST", "/api/alarm-rules", body={"rule_id": "pg-cl-lo", "target": {"tag": "ps.chlorine"}, "condition": {"type": "low", "limit": 0.5}, "priority": "medium"})
            assert st == 201
            await s.send([("ps.chlorine", 0.3, 192)])
            al, _ = await s.alarms()
            assert al["pg-cl-lo|ps.chlorine"]["state"] == "unack_active"
            st, _ = await s.call("POST", "/api/alarms-ack", token="t-op", body={"ids": ["pg-cl-lo|ps.chlorine"]})
            await s.send([("ps.chlorine", 0.9, 192)])
            assert "pg-cl-lo|ps.chlorine" not in (await s.alarms())[0]
            st, hist = await s.call("GET", "/api/alarm-history?alarm=pg-cl-lo%7Cps.chlorine", token="t-view")
            assert [h["event"] for h in reversed(hist)] == ["active", "ack", "cleared"]
            await s.call("DELETE", "/api/alarm-rules/pg-cl-lo")
    asyncio.run(run())
