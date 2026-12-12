"""GC.5 — alarms on the Gated Community (roadmap step 2.1). Every incident in the twin raises the right alarm at the right
priority, on the right asset, through the real protocols; operators acknowledge, comment and shelve through the API; a
power cut to a whole zone (50 villas) is a flood that the engine handles; the journal and the figures record it all.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

TOKENS = {"gc-op": {"user": "guard.omar", "role": "operator"}, "gc-view": {"user": "resident.view", "role": "viewer"},
          "gc-eng": {"user": "eng.mona", "role": "engineer"}}


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(tokens=TOKENS).start())
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def call(p, path, token="gc-op", method="GET", body=None):
    req = urllib.request.Request(p.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


async def acall(p, *a, **kw):
    return await asyncio.to_thread(call, p, *a, **kw)


async def until(p, check, what, seconds=30):
    """Poll GET /api/alarms until check(alarms) returns something truthy."""
    deadline = time.time() + seconds
    while True:
        _, data = await acall(p, "/api/alarms?limit=10000&shelved=1")
        got = check(data["alarms"])
        if got:
            return got
        if time.time() > deadline:
            raise AssertionError(f"{what}: not raised within {seconds} s; active: {[a['alarm_id'] for a in data['alarms']][:12]}")
        await asyncio.sleep(0.5)


def find(rule, tag=None):
    return lambda alarms: next((a for a in alarms if a["rule_id"] == rule and (tag is None or a["tag_id"] == tag) and a["active"]), None)


def test_rules_load_and_cover_the_community(gc):
    p, loop = gc
    status, data = run_in(loop, acall(p, "/api/alarm-rules", "gc-view"))
    assert status == 200
    rules = {r["rule_id"]: r for r in data["rules"]}
    assert len(rules) == 20
    covered = {k: rules[k]["tags"] for k in ("villa-leak", "villa-power-off", "bin-full", "pump-trip", "tank-low", "gate-forced", "fire", "intruder")}
    assert covered["villa-leak"] == covered["villa-power-off"] == 300      # one rule, every villa
    assert covered["pump-trip"] >= 3 and covered["tank-low"] == 2 and covered["gate-forced"] == 2
    assert covered["fire"] == 1 and covered["intruder"] == 8 and covered["bin-full"] == 30
    print(f"\n  20 rules watching {sum(r['tags'] for r in rules.values())} tags; " + ", ".join(f"{k} {v}" for k, v in covered.items()) + " tags")


def test_each_incident_raises_the_right_alarm(gc):
    p, loop = gc
    m = p.twin.model

    async def scenario():
        results = []
        running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
        cases = [  # (incident, kwargs, rule, tag, priority, protocol)
            ("pump_trip", {"pump": running}, "pump-trip", f"gc.ps1.p{running + 1}.fault", "high", "OPC UA"),
            ("fire_alarm", {}, "fire", "gc.clubhouse.fire-panel.alarm", "critical", "BACnet"),
            ("intruder", {"zone": 2}, "intruder", "gc.perimeter.zone-3.alarm", "critical", "MQTT"),
            ("gate_forced", {"gate": "gate-2"}, "gate-forced", "gc.gate-2.barrier", "high", "REST"),
            ("bin_fire", {"bin": 6}, "bin-fire", "gc.waste.bin-07.temp", "high", "LoRaWAN"),
            ("chiller_trip", {}, "chiller-alarm", None, "medium", "BACnet"),
            ("tank_low", {}, "tank-very-low", "gc.ps1.tank-1.level", "critical", "OPC UA"),
        ]
        vl = p.twin.community.villas[42]
        cases.append(("villa_leak", {"villa": vl.id}, "villa-leak", f"gc.zone-{vl.zone}.{vl.id}.water-leak", "medium", "Sparkplug B"))
        period = {"LoRaWAN": p.twin.lora_period, "Sparkplug B": p.twin.amr_period, "MQTT (AMI)": p.twin.ami_period}
        for inc, kw, rule, tag, prio, proto in cases:
            t0 = time.time()
            m.incident(inc, **kw)
            a = await until(p, find(rule, tag), f"{inc} -> {rule}", 30 + period.get(proto, 0))   # a reporting cycle + margin
            assert a["priority"] == prio and a["state"] == "unack_active", (inc, a)
            assert a["asset_id"] and a["message"], a
            results.append(f"{inc} -> {a['priority']} '{a['message']}' via {proto} in {time.time() - t0:.1f} s")
        tank_low = await until(p, find("tank-low", "gc.ps1.tank-1.level"), "tank low (high) as well")
        assert tank_low["priority"] == "high"

        # the list puts the critical alarms first
        _, data = await acall(p, "/api/alarms?limit=50")
        ranks = [a["priority_rank"] for a in data["alarms"]]
        assert ranks == sorted(ranks) and data["alarms"][0]["priority"] == "critical"
        assert data["summary"]["by_priority"]["critical"]["unacked"] >= 3

        # acknowledge: a viewer cannot, a guard can; the fire alarm stays until the panel resets
        fire = (await until(p, find("fire"), "fire"))["alarm_id"]
        assert (await acall(p, "/api/alarms-ack", "gc-view", "POST", {"ids": [fire]}))[0] == 403
        s, r = await acall(p, "/api/alarms-ack", "gc-op", "POST", {"ids": [fire], "comment": "Civil defence called; clubhouse evacuated"})
        assert s == 200 and r["acknowledged"] == 1
        a = await until(p, lambda al: next((x for x in al if x["alarm_id"] == fire and x["acked"]), None), "fire acknowledged")
        assert a["state"] == "ack_active" and a["acked_by"] == "guard.omar"

        # shelve the forced gate (a known fault, guard posted); critical alarms cannot be shelved for more than 8 h
        gate = (await until(p, find("gate-forced"), "gate"))["alarm_id"]
        s, r = await acall(p, f"/api/alarms/{gate}/shelve", "gc-op", "POST", {"minutes": 240, "reason": "Barrier motor broken; guard posted at gate 2"})
        assert s == 200, r
        assert (await acall(p, f"/api/alarms/{fire}/shelve", "gc-op", "POST", {"minutes": 1440, "reason": "test"}))[0] == 422
        _, data = await acall(p, "/api/alarms?limit=10000")
        assert gate not in {x["alarm_id"] for x in data["alarms"]}                    # hidden from the main list
        assert (await acall(p, f"/api/alarms/{fire}/comment", "gc-op", "POST", {"text": "Fire brigade on site 14:05"}))[0] == 200

        # incidents over: alarms clear; the acknowledged ones leave the list, the others wait for acknowledgement
        m.clear()
        await until(p, lambda al: not any(x["alarm_id"] == fire for x in al), "fire alarm gone after reset", 40)
        trip = await until(p, lambda al: next((x for x in al if x["rule_id"] == "pump-trip" and x["state"] == "unack_rtn"), None), "pump trip cleared, unacknowledged", 40)
        s, r = await acall(p, "/api/alarms-ack", "gc-op", "POST", {"ids": [trip["alarm_id"]]})
        assert r["acknowledged"] == 1
        await until(p, lambda al: not any(x["alarm_id"] == trip["alarm_id"] for x in al), "pump trip gone after ack")
        assert (await acall(p, f"/api/alarms/{gate}/unshelve", "gc-op", "POST", {}))[0] == 200
        return results
    print("\n  " + "\n  ".join(run_in(loop, scenario())))


def test_power_cut_is_a_flood_the_engine_handles(gc):
    p, loop = gc
    m = p.twin.model
    zone_c = p.twin.community.zone("c")

    async def scenario():
        t0 = time.time()
        m.incident("power_cut", zone="c")
        # the 10-second on-delay: nothing for a few seconds, then every villa in the zone
        await asyncio.sleep(4)
        _, data = await acall(p, "/api/alarms?rule=villa-power-off&limit=1000")
        early = data["total"]
        alarms = await until(p, lambda al: (lambda x: x if len(x) >= len(zone_c) else None)([a for a in al if a["rule_id"] == "villa-power-off"]),
                             "a villa-power-off alarm for every villa in zone C", 60)
        took = time.time() - t0
        assert early == 0, f"{early} alarms before the 10 s on-delay ran out"
        assert {a["asset_id"] for a in alarms} >= {f"gc.zone-c.{v.id}" for v in zone_c} or len({a["asset_id"] for a in alarms}) == len(zone_c)
        assert all(a["priority"] == "low" for a in alarms)
        t = time.time()
        s, summary = await acall(p, "/api/alarms-summary")
        listed = await acall(p, "/api/alarms?limit=10000")
        api_ms = (time.time() - t) * 1000
        assert summary["flood"] is True and summary["rate_10min"] >= len(zone_c)
        assert listed[1]["alarms"][0]["priority"] in ("critical", "high", "medium", "low")
        assert api_ms < 2000
        # acknowledge the whole zone in one go, by filter
        s, r = await acall(p, "/api/alarms-ack", "gc-op", "POST", {"all": True, "rule": "villa-power-off", "comment": "EEDC cable fault, zone C"})
        assert s == 200 and r["acknowledged"] == len(alarms)
        m.clear()
        await until(p, lambda al: not any(a["rule_id"] == "villa-power-off" for a in al), "power-off alarms clear when power returns", 60)
        return f"{len(alarms)} villas lost power: all alarmed in {took:.0f} s (on-delay 10 s); summary + list {api_ms:.0f} ms; one ack for the zone"
    print("\n  " + run_in(loop, scenario()))


def test_journal_and_figures_record_it(gc):
    p, loop = gc
    s, hist = run_in(loop, acall(p, "/api/alarm-history?hours=1&limit=5000", "gc-view"))
    assert s == 200
    events = {e["event"] for e in hist}
    assert {"active", "cleared", "ack", "shelved", "unshelved", "comment"} <= events
    fire = [e for e in hist if e["rule_id"] == "fire"]
    assert any(e["event"] == "ack" and e["user"] == "guard.omar" and "evacuated" in (e["comment"] or "") for e in fire)
    s, k = run_in(loop, acall(p, "/api/alarm-kpis?hours=1", "gc-view"))
    assert s == 200 and k["activations"] >= 55 and k["flood_pct"] > 0
    assert k["top_rules"][0]["name"] == "Villa without power"
    # engineers change rules; operators cannot
    rule = {"rule_id": "pool-temp-high", "name": "Pool too warm", "target": {"tag": "gc.clubhouse.pool.water-temp"},
            "condition": {"type": "high", "limit": 33, "deadband": 0.5}, "priority": "low"}
    assert run_in(loop, acall(p, "/api/alarm-rules", "gc-op", "POST", rule))[0] == 403
    s, r = run_in(loop, acall(p, "/api/alarm-rules", "gc-eng", "POST", rule))
    assert s in (200, 201) and r["tags"] == 1
    assert run_in(loop, acall(p, "/api/alarm-rules/pool-temp-high", "gc-eng", "DELETE"))[0] in (200, 204)
    print(f"\n  journal {len(hist)} entries; {k['activations']} activations in the hour, flood {k['flood_pct']} % of 10-min periods")


def run_in(loop, coro):
    return loop.run_until_complete(coro)
